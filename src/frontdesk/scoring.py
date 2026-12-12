"""Lead score: plain points for what we know about a buyer, so staff can see who to call first.

The points, their wording and the hot/warm bands live in prompts/lead_score.json, so
they can be tuned without code. The score is a sum of what is true of the lead, kept
between 0 and 100, and every point has a reason staff can read. It is a rule of thumb,
not a prediction: once real visits and sales are recorded it can be tested against them.
"""

import json
import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.db.models import Handoff, Lead, Message, UnitEvent, Visit
from frontdesk.prompt_files import read
from frontdesk.tools.my_visits import ACCOUNT_KEY


@dataclass(frozen=True)
class Score:
    score: int
    reasons: list[dict]  # [{"label": ..., "points": ...}]


def rules() -> dict:
    return json.loads(read("lead_score.json"))


def band(score: int | None) -> str | None:
    if score is None:
        return None
    b = rules()["bands"]
    return "hot" if score >= b["hot"] else "warm" if score >= b["warm"] else "cold"


def _soon(timeline: str | None, words: list[str]) -> bool:
    text = (timeline or "").lower()
    return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words)


def score_lead(db: Session, lead: Lead) -> Score:
    cfg = rules()
    r = cfg["rules"]
    t, th = lead.tenant_id, lead.thread_id

    asked = db.scalar(
        select(func.count(func.distinct(UnitEvent.unit_id))).where(
            UnitEvent.tenant_id == t, UnitEvent.thread_id == th, UnitEvent.kind == "asked"
        )
    )
    said = db.scalar(
        select(func.count()).where(
            Message.tenant_id == t, Message.thread_id == th, Message.role == "buyer"
        )
    )
    statuses = set(
        db.scalars(select(Visit.status).where(Visit.tenant_id == t, Visit.lead_id == lead.id))
    )
    asked_person = db.scalar(
        select(func.count()).where(Handoff.tenant_id == t, Handoff.thread_id == th)
    )

    true = {
        "phone": bool(lead.phone),
        "email": bool(lead.email),
        "name": bool(lead.name),
        "budget": lead.budget_max_inr is not None or lead.budget_min_inr is not None,
        "bhk": lead.bhk is not None,
        "locality": bool(lead.locality_pref),
        "timeline": bool(lead.timeline),
        "timeline_soon": _soon(lead.timeline, cfg["soon_words"]),
        "asked_about_home": asked >= 1,
        "asked_about_many": asked >= cfg["asked_about_many_at"],
        "engaged_chat": said >= cfg["engaged_after_messages"],
        "returning_buyer": bool((lead.facts or {}).get(ACCOUNT_KEY)),
        "wants_person": asked_person > 0,
        "visit_waiting": "pending_approval" in statuses and "confirmed" not in statuses,
        "visit_booked": "confirmed" in statuses,
        # Only counts against them when no visit is still alive.
        "visit_cancelled": "cancelled" in statuses
        and not statuses & {"confirmed", "pending_approval", "held"},
    }
    reasons = [
        {"label": r[k]["label"], "points": r[k]["points"]}
        for k, on in true.items()
        if on and k in r
    ]
    total = sum(x["points"] for x in reasons)
    return Score(max(0, min(100, total)), reasons)


def refresh_score(db: Session, tenant_id: str, thread_id: str) -> None:
    """Recompute and store the score for one conversation's lead (no commit)."""
    lead = db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.thread_id == thread_id))
    if lead is None:
        return
    result = score_lead(db, lead)
    lead.score, lead.score_reasons = result.score, result.reasons
