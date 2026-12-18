"""Staff endpoints: leads, handoffs, approvals and guard events."""

from datetime import datetime

from fastapi import BackgroundTasks, Depends, FastAPI, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, StaffCtx
from frontdesk.api.context import ApiContext
from frontdesk.common.timeutil import iso
from frontdesk.db.models import (
    DeletionRequest,
    GuardEvent,
    Handoff,
    Lead,
    Message,
    Project,
    Slot,
    Visit,
)
from frontdesk.engine.brief import build_brief, latest_brief
from frontdesk.scoring import band


class DecisionIn(BaseModel):
    approved: bool
    note: str | None = Field(None, max_length=500)


def register_staff_routes(app: FastAPI, api: ApiContext) -> None:
    engine, tracer = api.engine, api.tracer
    db, staff, sync_calendar = api.db, api.staff, api.sync_calendar

    # ----------------------------------------------------------------- staff
    @app.get("/v1/staff/me")
    def me(ctx: StaffCtx = Depends(staff)):
        return {
            "tenant_id": ctx.tenant_id,
            "staff_id": ctx.staff_id,
            "name": ctx.name,
            "role": ctx.role,
        }

    def lead_row(ld: Lead, deletion_due: datetime | None = None) -> dict:
        return {
            "deletion_due": iso(deletion_due),
            "id": ld.id,
            "name": ld.name,
            "phone": ld.phone,
            "email": ld.email,
            "lang": ld.lang,
            "bhk": ld.bhk,
            "budget_min_inr": ld.budget_min_inr,
            "budget_max_inr": ld.budget_max_inr,
            "locality_pref": ld.locality_pref,
            "timeline": ld.timeline,
            "status": ld.status,
            "score": ld.score,
            "band": band(ld.score),
            "score_reasons": ld.score_reasons or [],
            "outcome": ld.outcome,
            "outcome_note": ld.outcome_note,
            "outcome_at": iso(ld.outcome_at),
            "outcome_suggestion": ld.outcome_suggestion,
            "thread_id": ld.thread_id,
            "updated_at": iso(ld.updated_at),
        }

    def pending_deletions(s: Session, tenant_id: str) -> dict[str, datetime]:
        """thread -> the day its deletion is due, for leads whose buyer asked to be deleted."""
        return dict(
            s.execute(
                select(DeletionRequest.thread_id, DeletionRequest.due_at).where(
                    DeletionRequest.tenant_id == tenant_id,
                    DeletionRequest.status == "pending",
                    DeletionRequest.thread_id.is_not(None),
                )
            ).all()
        )

    def get_lead(s: Session, ctx: StaffCtx, lead_id: int) -> Lead:
        lead = s.scalars(
            select(Lead).where(Lead.tenant_id == ctx.tenant_id, Lead.id == lead_id)
        ).first()
        if lead is None:  # same answer for "missing" and "other tenant's": no existence leak
            raise ApiError(404, "not_found", "Lead not found.")
        return lead

    @app.get("/v1/staff/leads")
    def leads(
        status: str | None = Query(None, max_length=32),
        limit: int = Query(50, ge=1, le=200),
        sort: str = Query("recent", pattern="^(recent|score)$"),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        q = select(Lead).where(Lead.tenant_id == ctx.tenant_id)
        if status:
            q = q.where(Lead.status == status)
        order = [Lead.updated_at.desc(), Lead.id.desc()]
        if sort == "score":
            order = [Lead.score.desc().nulls_last(), *order]
        rows = s.scalars(q.order_by(*order).limit(limit)).all()
        due = pending_deletions(s, ctx.tenant_id)
        return {"leads": [lead_row(r, due.get(r.thread_id)) for r in rows]}

    @app.get("/v1/staff/leads/{lead_id}")
    def lead_detail(lead_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        lead = get_lead(s, ctx, lead_id)
        visits = s.execute(
            select(Visit, Slot.starts_at, Project.name)
            .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
            .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
            .where(Visit.tenant_id == ctx.tenant_id, Visit.lead_id == lead_id)
            .order_by(Visit.id)
        ).all()
        handoffs = s.scalars(
            select(Handoff)
            .where(Handoff.tenant_id == ctx.tenant_id, Handoff.lead_id == lead_id)
            .order_by(Handoff.id)
        ).all()
        b = latest_brief(s, ctx.tenant_id, lead_id)
        return {
            "lead": lead_row(lead, pending_deletions(s, ctx.tenant_id).get(lead.thread_id)),
            "visits": [
                {
                    "id": v.id,
                    "status": v.status,
                    "project": pname,
                    "starts_at": iso(starts),
                    "approved_by": v.approved_by,
                    "note": v.note,
                }
                for v, starts, pname in visits
            ],
            "handoffs": [
                {
                    "id": h.id,
                    "reason": h.reason,
                    "status": h.status,
                    "created_at": iso(h.created_at),
                }
                for h in handoffs
            ],
            "brief": _brief_json(b),
        }

    def _brief_json(b) -> dict | None:
        if b is None:
            return None
        return {
            "body": b.body,
            "verified": b.verified,
            "checks": b.numbers_checked,
            "created_at": iso(b.created_at),
        }

    @app.post("/v1/staff/leads/{lead_id}/brief")
    def make_brief(lead_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        get_lead(s, ctx, lead_id)
        with tracer.span("brief.build", input={"lead_id": lead_id}):
            brief, created = build_brief(s, engine.deps.llm, ctx.tenant_id, lead_id)
        s.commit()
        return {"created": created, "brief": _brief_json(brief)}

    @app.get("/v1/staff/leads/{lead_id}/messages")
    def lead_messages(
        lead_id: int,
        limit: int = Query(200, ge=1, le=500),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        lead = get_lead(s, ctx, lead_id)
        rows = s.scalars(
            select(Message)
            .where(Message.tenant_id == ctx.tenant_id, Message.thread_id == lead.thread_id)
            .order_by(Message.id)
            .limit(limit)
        ).all()
        return {
            "messages": [
                {"id": m.id, "role": m.role, "content": m.content, "at": iso(m.created_at)}
                for m in rows
            ]
        }

    @app.get("/v1/staff/handoffs")
    def handoffs(
        status: str = Query("open", max_length=16),
        limit: int = Query(50, ge=1, le=200),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        rows = s.scalars(
            select(Handoff)
            .where(Handoff.tenant_id == ctx.tenant_id, Handoff.status == status)
            .order_by(Handoff.created_at.desc(), Handoff.id.desc())
            .limit(limit)
        ).all()
        return {
            "handoffs": [
                {
                    "id": h.id,
                    "lead_id": h.lead_id,
                    "reason": h.reason,
                    "summary": h.summary,
                    "status": h.status,
                    "created_at": iso(h.created_at),
                    "resolved_by": h.resolved_by,
                }
                for h in rows
            ]
        }

    @app.post("/v1/staff/handoffs/{handoff_id}/resolve")
    def resolve_handoff(handoff_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        h = s.scalars(
            select(Handoff)
            .where(Handoff.tenant_id == ctx.tenant_id, Handoff.id == handoff_id)
            .with_for_update()
        ).first()
        if h is None:
            raise ApiError(404, "not_found", "Handoff not found.")
        if h.status != "open":
            raise ApiError(409, "already_resolved", "This handoff is already resolved.")
        h.status, h.resolved_by, h.resolved_at = "resolved", ctx.staff_id, engine.deps.clock()
        s.commit()
        return {"id": h.id, "status": h.status, "resolved_by": h.resolved_by}

    @app.get("/v1/staff/approvals")
    def approvals(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        rows = s.execute(
            select(Visit, Lead.name, Lead.phone, Slot.starts_at, Project.name)
            .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
            .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
            .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
            .where(Visit.tenant_id == ctx.tenant_id, Visit.status == "pending_approval")
            .order_by(Visit.created_at, Visit.id)
        ).all()
        return {
            "approvals": [
                {
                    "visit_id": v.id,
                    "lead_id": v.lead_id,
                    "lead_name": name,
                    "lead_phone": phone,
                    "project": pname,
                    "starts_at": iso(starts),
                    "decide_by": iso(v.hold_expires_at),
                }
                for v, name, phone, starts, pname in rows
            ]
        }

    @app.post("/v1/staff/approvals/{visit_id}")
    def decide(
        visit_id: int,
        body: DecisionIn,
        tasks: BackgroundTasks,
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        row = s.execute(
            select(Visit.status, Lead.thread_id)
            .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
            .where(Visit.tenant_id == ctx.tenant_id, Visit.id == visit_id)
        ).first()
        if row is None:
            raise ApiError(404, "not_found", "Visit not found.")
        if row.status != "pending_approval":
            raise ApiError(
                409, "not_pending", f"This visit is '{row.status}', not awaiting approval."
            )
        s.rollback()  # release the read transaction before the engine takes over
        try:
            # staff_id comes from the authenticated token, never from the request body.
            r = engine.resume_approval(
                ctx.tenant_id,
                row.thread_id,
                approved=body.approved,
                staff_id=ctx.staff_id,
                note=body.note,
            )
        except PermissionError:
            raise ApiError(403, "forbidden", "Not allowed for this tenant.") from None
        except LookupError as e:
            raise ApiError(409, "not_pending", str(e)) from None
        s.expire_all()
        final = s.scalar(
            select(Visit.status).where(Visit.tenant_id == ctx.tenant_id, Visit.id == visit_id)
        )
        tasks.add_task(sync_calendar, ctx.tenant_id)
        return {"visit_id": visit_id, "visit_status": final, "buyer_notified_with": r.reply}

    @app.get("/v1/staff/guard-events")
    def guard_events(
        limit: int = Query(50, ge=1, le=200),
        guard: str | None = Query(None, max_length=48),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        q = select(GuardEvent).where(GuardEvent.tenant_id == ctx.tenant_id)
        if guard:
            q = q.where(GuardEvent.guard == guard)
        rows = s.scalars(q.order_by(GuardEvent.id.desc()).limit(limit)).all()
        return {
            "events": [
                {
                    "id": g.id,
                    "thread_id": g.thread_id,
                    "guard": g.guard,
                    "stage": g.stage,
                    "action": g.action,
                    "detail": g.detail,
                    "at": iso(g.created_at),
                }
                for g in rows
            ]
        }
