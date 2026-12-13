"""Follow-ups as staff see them.

GET  /v1/staff/followups?view=open|history   drafts waiting for you, and what the agent flagged
POST /v1/staff/followups/{id}/approve        send it (optionally with your edited text)
POST /v1/staff/followups/{id}/reject         do not send this draft
POST /v1/staff/followups/{id}/dismiss        close a flag you have handled
"""

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, StaffCtx
from frontdesk.config import Settings
from frontdesk.db.models import FollowUp, Lead
from frontdesk.followups.runner import FollowupError, approve, settle_decision
from frontdesk.notifications.notify import Notifier
from frontdesk.scoring import band


class ApproveIn(BaseModel):
    body: str | None = Field(None, max_length=2000)  # staff's own wording, if they changed it


def _iso(dt):
    return dt.isoformat() if dt else None


def register_followup_routes(
    app: FastAPI, engine, staff, db, notifier: Notifier, cfg: Settings
) -> None:
    def row(f: FollowUp, lead: Lead) -> dict:
        return {
            "id": f.id,
            "lead": {
                "id": lead.id,
                "name": lead.name,
                "score": lead.score,
                "band": band(lead.score),
                "has_email": bool(lead.email),
            },
            "trigger": f.trigger,
            "status": f.status,
            "body": f.body,
            "reason": f.reason,
            "looked_at": [x["tool"] for x in f.steps or []],
            "emailed": f.emailed,
            "created_at": _iso(f.created_at),
            "sent_at": _iso(f.sent_at),
            "decided_by": f.decided_by,
        }

    @app.get("/v1/staff/followups")
    def followups(
        view: str = Query("open", pattern="^(open|history)$"),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        statuses = (
            ("pending_approval", "flagged")
            if view == "open"
            else ("sent", "rejected", "dismissed", "waited")
        )
        rows = s.execute(
            select(FollowUp, Lead)
            .join(Lead, (Lead.tenant_id == FollowUp.tenant_id) & (Lead.id == FollowUp.lead_id))
            .where(FollowUp.tenant_id == ctx.tenant_id, FollowUp.status.in_(statuses))
            .order_by(FollowUp.created_at.desc(), FollowUp.id.desc())
            .limit(100)
        ).all()
        return {"followups": [row(f, ld) for f, ld in rows]}

    def run(fn, *args):
        try:
            return fn(*args)
        except FollowupError as e:
            raise ApiError(e.status, e.code, str(e)) from e

    @app.post("/v1/staff/followups/{followup_id}/approve")
    def approve_one(followup_id: int, body: ApproveIn, ctx: StaffCtx = Depends(staff)):
        now = engine.deps.clock()
        f = run(
            approve, engine.deps, notifier, cfg, ctx.tenant_id, followup_id, ctx.staff_id,
            body.body, now,
        )  # fmt: skip
        return {"id": f.id, "status": f.status, "emailed": f.emailed}

    @app.post("/v1/staff/followups/{followup_id}/reject")
    def reject_one(followup_id: int, ctx: StaffCtx = Depends(staff)):
        run(
            settle_decision, engine.deps, ctx.tenant_id, followup_id, "rejected", ctx.staff_id,
            engine.deps.clock(),
        )  # fmt: skip
        return {"id": followup_id, "status": "rejected"}

    @app.post("/v1/staff/followups/{followup_id}/dismiss")
    def dismiss_one(followup_id: int, ctx: StaffCtx = Depends(staff)):
        run(
            settle_decision, engine.deps, ctx.tenant_id, followup_id, "dismissed", ctx.staff_id,
            engine.deps.clock(),
        )  # fmt: skip
        return {"id": followup_id, "status": "dismissed"}
