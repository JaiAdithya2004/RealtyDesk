"""Sale outcomes, set by staff.

POST /v1/staff/leads/{id}/outcome              {outcome: bought|lost|deciding|null, note?}
POST /v1/staff/leads/{id}/outcome/suggestion   {action: accept|dismiss}
GET  /v1/staff/outcomes                        how many answers we have, and how many are needed

The assistant may leave a suggestion on a lead (with the buyer's own words). It only counts
once staff accept it here. Another company's lead answers 404.
"""

from typing import Literal

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, StaffCtx
from frontdesk.config import Settings
from frontdesk.db.models import Lead
from frontdesk.outcomes.records import MAX_NOTE, set_outcome, summary


class OutcomeIn(BaseModel):
    outcome: Literal["bought", "lost", "deciding"] | None
    note: str | None = Field(None, max_length=MAX_NOTE)


class SuggestionIn(BaseModel):
    action: Literal["accept", "dismiss"]


def _view(lead: Lead) -> dict:
    return {
        "outcome": lead.outcome,
        "outcome_note": lead.outcome_note,
        "outcome_at": lead.outcome_at.isoformat() if lead.outcome_at else None,
        "outcome_by": lead.outcome_by,
        "outcome_suggestion": lead.outcome_suggestion,
    }


def register_outcome_routes(app: FastAPI, engine, staff, db, cfg: Settings) -> None:
    clock = engine.deps.clock

    def mine(s: Session, ctx: StaffCtx, lead_id: int) -> Lead:
        lead = s.scalar(select(Lead).where(Lead.tenant_id == ctx.tenant_id, Lead.id == lead_id))
        if lead is None:
            raise ApiError(404, "not_found", "Lead not found.")
        return lead

    @app.post("/v1/staff/leads/{lead_id}/outcome")
    def record(
        lead_id: int, body: OutcomeIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)
    ):
        lead = mine(s, ctx, lead_id)
        set_outcome(s, lead, body.outcome, ctx.staff_id, body.note, clock())
        s.commit()
        return _view(lead)

    @app.post("/v1/staff/leads/{lead_id}/outcome/suggestion")
    def answer(
        lead_id: int, body: SuggestionIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)
    ):
        lead = mine(s, ctx, lead_id)
        sug = lead.outcome_suggestion
        if not sug:
            raise ApiError(409, "no_suggestion", "There is no suggestion to answer.")
        now = clock()
        if body.action == "accept":
            note = f"Suggested from the chat: {sug.get('reason') or sug.get('quote')}"
            set_outcome(s, lead, sug["outcome"], ctx.staff_id, note, now)
        else:
            lead.outcome_suggestion, lead.outcome_checked_at = None, now
        s.commit()
        return _view(lead)

    @app.get("/v1/staff/outcomes")
    def counts(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        return summary(s, ctx.tenant_id, cfg)
