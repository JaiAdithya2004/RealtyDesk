"""What became of each lead, as staff recorded it, and how many answers we have so far.

Only a person sets an outcome. The assistant may suggest one (see watcher.py), but a
suggestion is never an answer: a model trained on the assistant's own guesses would only
learn to copy the assistant. NULL means "not known yet" and is never counted as a loss.
"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db.enums import LeadOutcome
from frontdesk.db.models import FollowUp, Lead

CLOSED = (LeadOutcome.BOUGHT.value, LeadOutcome.LOST.value)
MAX_NOTE = 300


def set_outcome(
    db: Session, lead: Lead, outcome: str | None, by: str, note: str | None, now: datetime
) -> None:
    """Record (or clear, with None) the outcome. A bought or lost lead gets no more follow-ups."""
    lead.outcome = outcome
    lead.outcome_by = by if outcome else None
    lead.outcome_at = now if outcome else None
    lead.outcome_note = (note or "").strip()[:MAX_NOTE] or None if outcome else None
    lead.outcome_suggestion = None
    lead.outcome_checked_at = now
    if outcome in CLOSED:
        for f in db.scalars(
            select(FollowUp).where(
                FollowUp.tenant_id == lead.tenant_id,
                FollowUp.lead_id == lead.id,
                FollowUp.status.in_(("pending_approval", "flagged")),
            )
        ):
            f.status, f.reason = "dismissed", f"the lead is {outcome}"
    db.flush()


def summary(db: Session, tenant_id: str, cfg: Settings) -> dict:
    label = func.coalesce(Lead.outcome, "unknown")
    rows = dict(
        db.execute(
            select(label, func.count()).where(Lead.tenant_id == tenant_id).group_by(label)
        ).all()
    )
    bought, lost = rows.get("bought", 0), rows.get("lost", 0)
    waiting = db.scalar(
        select(func.count()).where(
            Lead.tenant_id == tenant_id, Lead.outcome_suggestion.is_not(None)
        )
    )
    labelled = bought + lost
    return {
        "bought": bought,
        "lost": lost,
        "deciding": rows.get("deciding", 0),
        "unknown": rows.get("unknown", 0),
        "labelled": labelled,
        "needed": cfg.outcome_labels_needed,
        "min_each": cfg.outcome_min_each,
        "ready_to_learn": labelled >= cfg.outcome_labels_needed
        and min(bought, lost) >= cfg.outcome_min_each,
        "suggestions_waiting": waiting or 0,
    }
