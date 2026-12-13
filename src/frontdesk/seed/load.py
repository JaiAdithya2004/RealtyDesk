"""Load the synthetic dataset. Idempotent: replaces the seeded tenants' rows."""

from datetime import UTC, datetime

from sqlalchemy import Engine, delete, insert, select
from sqlalchemy.orm import Session

from frontdesk.common.passwords import hash_password
from frontdesk.db import models as m
from frontdesk.scoring import refresh_score
from frontdesk.seed.data import DEV_PASSWORD, Dataset, build_dataset

# Children first, so FK constraints never block the wipe.
_WIPE_ORDER = [
    m.KbChunk,
    m.KbDocument,
    m.Message,
    m.GuardEvent,
    m.UnitEvent,
    m.Handoff,
    m.LeadBrief,
    m.Visit,
    m.Lead,
    m.Slot,
    m.Unit,
    m.Project,
    m.StaffUser,
    m.Tenant,
]


def load(engine: Engine, ds: Dataset) -> dict[str, int]:
    tenant_ids = [t["tenant_id"] for t in ds.tenants]
    with Session(engine) as s, s.begin():
        for model in _WIPE_ORDER:
            s.execute(delete(model).where(model.tenant_id.in_(tenant_ids)))

        s.execute(insert(m.Tenant), ds.tenants)
        # One hash for all demo staff (hashing is slow on purpose, and the demo password is public).
        demo = hash_password(DEV_PASSWORD)
        s.execute(insert(m.StaffUser), [{**u, "password_hash": demo} for u in ds.staff])
        s.execute(
            insert(m.Project),
            [{k: v for k, v in p.items()} for p in ds.projects],
        )
        proj_id = {
            (r.tenant_id, r.name): r.id
            for r in s.execute(select(m.Project.tenant_id, m.Project.name, m.Project.id))
            if r.tenant_id in tenant_ids
        }

        def with_pid(row: dict) -> dict:
            row = dict(row)
            row["project_id"] = proj_id[(row["tenant_id"], row.pop("project_name"))]
            return row

        s.execute(insert(m.Unit), [with_pid(u) for u in ds.units])
        s.execute(insert(m.Slot), [with_pid(x) for x in ds.slots])
        s.execute(insert(m.Lead), ds.leads)

        lead_id = {
            (r.tenant_id, r.thread_id): r.id
            for r in s.execute(select(m.Lead.tenant_id, m.Lead.thread_id, m.Lead.id))
            if r.tenant_id in tenant_ids
        }
        slot_id = {
            (r.tenant_id, r.project_id, r.starts_at): r.id
            for r in s.execute(
                select(m.Slot.tenant_id, m.Slot.project_id, m.Slot.starts_at, m.Slot.id)
            )
            if r.tenant_id in tenant_ids
        }

        visits = []
        for v in ds.visits:
            v = dict(v)
            t = v["tenant_id"]
            pid = proj_id[(t, v.pop("project_name"))]
            v["lead_id"] = lead_id[(t, v.pop("lead_thread"))]
            v["slot_id"] = slot_id[(t, pid, v.pop("slot_starts_at"))]
            visits.append(v)
        if visits:
            s.execute(insert(m.Visit), visits)

        handoffs = []
        for h in ds.handoffs:
            h = dict(h)
            thread = h.pop("lead_thread")
            handoffs.append(dict(h, thread_id=thread, lead_id=lead_id[(h["tenant_id"], thread)]))
        if handoffs:
            s.execute(insert(m.Handoff), handoffs)

        for tenant, thread in lead_id:
            refresh_score(s, tenant, thread)

    return {
        "tenants": len(ds.tenants),
        "projects": len(ds.projects),
        "units": len(ds.units),
        "slots": len(ds.slots),
        "leads": len(ds.leads),
        "visits": len(ds.visits),
        "handoffs": len(ds.handoffs),
    }


def run(engine: Engine, now: datetime | None = None) -> dict[str, int]:
    return load(engine, build_dataset(now or datetime.now(UTC)))
