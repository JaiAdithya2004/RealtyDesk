"""The visit calendar as staff see it.

GET  /v1/staff/visits                 upcoming booked visits
POST /v1/staff/visits/{id}/cancel     free the time and tell the buyer in their chat
"""

from fastapi import Depends, FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, StaffCtx
from frontdesk.db.enums import LeadStatus, SlotStatus, VisitStatus
from frontdesk.db.models import Lead, Project, Slot, Visit
from frontdesk.engine import templates
from frontdesk.engine.store import add_message
from frontdesk.scoring import refresh_score


def booked_visits(s: Session, tenant_id: str, *where, order, limit: int) -> list[dict]:
    rows = s.execute(
        select(Visit, Lead.name, Lead.phone, Slot.starts_at, Project.name)
        .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
        .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
        .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
        .where(Visit.tenant_id == tenant_id, Visit.status == VisitStatus.CONFIRMED.value, *where)
        .order_by(order, Visit.id.desc())
        .limit(limit)
    ).all()
    return [
        {
            "visit_id": v.id,
            "lead_id": v.lead_id,
            "lead_name": name,
            "lead_phone": phone,
            "project": project,
            "starts_at": starts.isoformat(),
            "booked_at": v.decided_at.isoformat() if v.decided_at else None,
        }
        for v, name, phone, starts, project in rows
    ]


def register_visit_routes(app: FastAPI, engine, staff, db) -> None:
    @app.get("/v1/staff/visits")
    def visits(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        upcoming = Slot.starts_at >= engine.deps.clock()
        return {
            "visits": booked_visits(s, ctx.tenant_id, upcoming, order=Slot.starts_at, limit=200)
        }

    @app.post("/v1/staff/visits/{visit_id}/cancel")
    def cancel(visit_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        v = s.scalars(
            select(Visit)
            .where(Visit.tenant_id == ctx.tenant_id, Visit.id == visit_id)
            .with_for_update()
        ).first()
        if v is None:
            raise ApiError(404, "not_found", "Visit not found.")
        if v.status != VisitStatus.CONFIRMED.value:
            raise ApiError(409, "not_booked", "Only a booked visit can be cancelled.")
        slot = s.scalars(
            select(Slot).where(Slot.tenant_id == ctx.tenant_id, Slot.id == v.slot_id)
        ).one()
        lead = s.scalars(
            select(Lead).where(Lead.tenant_id == ctx.tenant_id, Lead.id == v.lead_id)
        ).one()
        v.status = VisitStatus.CANCELLED.value
        v.note = f"cancelled by {ctx.staff_id}"
        slot.status = SlotStatus.FREE.value
        if lead.status == LeadStatus.VISIT_BOOKED.value:
            lead.status = LeadStatus.QUALIFIED.value
        text = templates.render("cancelled", lead.lang, when=templates.when(slot.starts_at))
        add_message(s, ctx.tenant_id, lead.thread_id, "staff", text, lead.lang)
        s.flush()
        refresh_score(s, ctx.tenant_id, lead.thread_id)
        s.commit()
        return {"visit_id": v.id, "status": v.status, "buyer_told": text}
