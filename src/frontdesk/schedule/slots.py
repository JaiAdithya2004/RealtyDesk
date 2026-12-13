"""Make the slots table match a company's schedule.

Rules that keep buyers safe:
  * a slot someone holds or has booked is never changed or removed;
  * a free slot that is no longer wanted (closed day, busy in the company's calendar, time
    removed from the schedule) is marked blocked, not deleted, so history stays intact;
  * a blocked slot that becomes wanted again is opened again.

`top_up` only adds what is missing (cheap, runs when a buyer asks for times). `reconcile`
also closes what is no longer wanted (runs when the company saves its schedule, when its
calendar is read, and on a timer so the window keeps moving forward).
"""

from collections import Counter
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.common.timeutil import IST
from frontdesk.db import models as m
from frontdesk.db.enums import SlotStatus
from frontdesk.schedule.config import Schedule, load

Interval = tuple[datetime, datetime]


def wanted_starts(sched: Schedule, now: datetime) -> list[datetime]:
    """Every start time the schedule offers from now, earliest first (IST)."""
    today = now.astimezone(IST).date()
    earliest = now + timedelta(hours=sched.min_notice_hours) if sched.same_day else None
    out: list[datetime] = []
    for d in range(0 if sched.same_day else 1, sched.horizon_days + 1):
        day = today + timedelta(days=d)
        for t in sched.times_on(day):
            start = datetime.combine(day, time(int(t[:2]), int(t[3:])), tzinfo=IST)
            if earliest is None or start >= earliest:
                out.append(start)
    return out


def busy_intervals(db: Session, tenant_id: str, now: datetime) -> list[Interval]:
    rows = db.execute(
        select(m.CalendarBusy.starts_at, m.CalendarBusy.ends_at).where(
            m.CalendarBusy.tenant_id == tenant_id, m.CalendarBusy.ends_at > now
        )
    ).all()
    return [(a, b) for a, b in rows]


def _clashes(start: datetime, end: datetime, busy: list[Interval]) -> bool:
    return any(start < b_end and end > b_start for b_start, b_end in busy)


def sync_project(
    db: Session,
    tenant_id: str,
    project_id: int,
    sched: Schedule,
    busy: list[Interval],
    now: datetime,
    *,
    reconcile: bool,
) -> Counter:
    length = timedelta(minutes=sched.slot_minutes)
    wanted = {s: s + length for s in wanted_starts(sched, now)}
    existing = {
        s.starts_at: s
        for s in db.scalars(
            select(m.Slot).where(
                m.Slot.tenant_id == tenant_id,
                m.Slot.project_id == project_id,
                m.Slot.starts_at >= now - timedelta(days=1),
            )
        )
    }
    done: Counter = Counter()
    for start, end in wanted.items():
        slot = existing.get(start)
        closed = _clashes(start, end, busy)
        if slot is None:
            if not closed:
                db.add(
                    m.Slot(
                        tenant_id=tenant_id,
                        project_id=project_id,
                        starts_at=start,
                        ends_at=end,
                        status=SlotStatus.FREE.value,
                        as_of=now,
                    )
                )
                done["opened"] += 1
            continue
        if not reconcile or slot.status not in (SlotStatus.FREE.value, SlotStatus.BLOCKED.value):
            continue
        if closed and slot.status == SlotStatus.FREE.value:
            slot.status, slot.as_of = SlotStatus.BLOCKED.value, now
            done["closed"] += 1
        elif not closed:
            changed = slot.ends_at != end
            if slot.status == SlotStatus.BLOCKED.value:
                slot.status, done["reopened"] = SlotStatus.FREE.value, done["reopened"] + 1
                changed = True
            if changed:
                slot.ends_at, slot.as_of = end, now
    if reconcile:
        for start, slot in existing.items():
            if start > now and start not in wanted and slot.status == SlotStatus.FREE.value:
                slot.status, slot.as_of = SlotStatus.BLOCKED.value, now
                done["closed"] += 1
    return done


def sync_tenant(db: Session, tenant_id: str, now: datetime, *, reconcile: bool = True) -> Counter:
    tenant = db.get(m.Tenant, tenant_id)
    if tenant is None:
        return Counter()
    sched = load(tenant.calendar)
    busy = busy_intervals(db, tenant_id, now)
    total: Counter = Counter()
    for pid in db.scalars(select(m.Project.id).where(m.Project.tenant_id == tenant_id)).all():
        total.update(sync_project(db, tenant_id, pid, sched, busy, now, reconcile=reconcile))
    db.flush()
    return total


def open_new_slots(db: Session, tenant_id: str, project_id: int, now: datetime) -> int:
    """Add the visit times a project is missing. Nothing existing is changed."""
    tenant = db.get(m.Tenant, tenant_id)
    sched = load(tenant.calendar if tenant else None)
    return sync_project(
        db, tenant_id, project_id, sched, busy_intervals(db, tenant_id, now), now, reconcile=False
    )["opened"]
