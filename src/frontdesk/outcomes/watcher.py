"""The assistant reads chats for signs of what became of a lead, and SUGGESTS an outcome.

It is a suggestion, never an answer. The model proposes bought / lost / deciding with the
buyer's own words; code then checks the quote really is something the buyer wrote, and the
suggestion waits for staff to accept or dismiss it. Only an accepted suggestion (or an
outcome staff set themselves) becomes a recorded outcome.

Cost is bounded: it only looks at leads whose buyer wrote something new since the last look,
`outcome_max_per_cycle` at a time, newest first, within `outcome_lookback_days`.
"""

import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, func, or_, select

from frontdesk.config import Settings
from frontdesk.db.models import DeletionRequest, Lead, Message, Slot, Visit
from frontdesk.engine import prompts
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import LLMError, Msg

log = logging.getLogger("frontdesk.outcomes")
MAX_CHAT_MESSAGES = 40
MAX_MESSAGE_CHARS = 500
MIN_QUOTE_CHARS = 8


class OutcomeGuess(BaseModel):
    outcome: Literal["bought", "lost", "deciding", "unclear"]
    quote: str = Field("", max_length=400)
    reason: str = Field("", max_length=400)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip(" .,!?\"'")


def grounded(quote: str, buyer_texts: list[str]) -> bool:
    """Is this something the buyer actually wrote? The model may not invent evidence."""
    q = _norm(quote)
    return len(q) >= MIN_QUOTE_CHARS and any(q in _norm(t) for t in buyer_texts)


# ------------------------------------------------------------------ who to look at
def candidates(db, now: datetime, cfg: Settings, limit: int) -> list[int]:
    last_buyer = (
        select(
            Message.tenant_id,
            Message.thread_id,
            func.max(Message.created_at).label("at"),
        )
        .where(Message.role == "buyer")
        .group_by(Message.tenant_id, Message.thread_id)
        .subquery()
    )
    asked_to_delete = exists().where(
        DeletionRequest.tenant_id == Lead.tenant_id,
        DeletionRequest.thread_id == Lead.thread_id,
        DeletionRequest.status == "pending",
    )
    return list(
        db.scalars(
            select(Lead.id)
            .join(
                last_buyer,
                and_(
                    last_buyer.c.tenant_id == Lead.tenant_id,
                    last_buyer.c.thread_id == Lead.thread_id,
                ),
            )
            .where(
                or_(Lead.outcome.is_(None), Lead.outcome == "deciding"),
                last_buyer.c.at > now - timedelta(days=cfg.outcome_lookback_days),
                or_(Lead.outcome_checked_at.is_(None), last_buyer.c.at > Lead.outcome_checked_at),
                ~asked_to_delete,
            )
            .order_by(last_buyer.c.at.desc(), Lead.id)
            .limit(limit)
        )
    )


# --------------------------------------------------------------------- one lead
def _context(db, lead: Lead) -> tuple[str, list[str]]:
    msgs = db.execute(
        select(Message.role, Message.content)
        .where(Message.tenant_id == lead.tenant_id, Message.thread_id == lead.thread_id)
        .where(Message.role.in_(("buyer", "agent", "staff")))
        .order_by(Message.id.desc())
        .limit(MAX_CHAT_MESSAGES)
    ).all()[::-1]
    visits = db.execute(
        select(Visit.status, Slot.starts_at)
        .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
        .where(Visit.tenant_id == lead.tenant_id, Visit.lead_id == lead.id)
        .order_by(Slot.starts_at)
    ).all()
    ctx = {
        "chat": [{"who": r, "text": t[:MAX_MESSAGE_CHARS]} for r, t in msgs],
        "visits": [{"status": s, "when": w.date().isoformat()} for s, w in visits],
        "current_outcome": lead.outcome or "not recorded",
    }
    return json.dumps(ctx, ensure_ascii=False, separators=(",", ":")), [
        t for r, t in msgs if r == "buyer"
    ]


def check_lead(deps: Deps, lead_id: int, now: datetime) -> str:
    """Look at one lead. Returns 'suggested' or 'nothing'. Raises LLMError if the model is down."""
    with deps.session_factory() as s:
        lead = s.get(Lead, lead_id)
        if lead is None:
            return "nothing"
        body, buyer_texts = _context(s, lead)
        current = lead.outcome
    guess = deps.llm.structured(
        OutcomeGuess, prompts.outcome(), [Msg(role="user", content="CONTEXT " + body)]
    )
    suggestion = None
    if (
        guess.outcome != "unclear"
        and guess.outcome != current
        and grounded(guess.quote, buyer_texts)
    ):
        suggestion = {
            "outcome": guess.outcome,
            "quote": guess.quote.strip(),
            "reason": guess.reason.strip(),
            "suggested_at": now.isoformat(),
        }
    with deps.session_factory() as s, s.begin():
        lead = s.get(Lead, lead_id)
        if lead is not None:
            lead.outcome_checked_at = now  # not looked at again until the buyer writes more
            if suggestion and lead.outcome in (
                None,
                "deciding",
            ):  # staff may have decided meanwhile
                lead.outcome_suggestion = suggestion
    return "suggested" if suggestion else "nothing"


def run_cycle(deps: Deps, cfg: Settings, now: datetime) -> Counter:
    stats: Counter = Counter()
    with deps.session_factory() as s:
        todo = candidates(s, now, cfg, cfg.outcome_max_per_cycle)
    for lead_id in todo:
        try:
            stats[check_lead(deps, lead_id, now)] += 1
        except LLMError as e:  # the model is down: try again next time, do not mark as looked at
            log.warning("outcome check paused, model unavailable: %s", e)
            stats["model_unavailable"] += 1
            break
        except Exception:
            log.warning("outcome check failed for lead %s", lead_id, exc_info=True)
            stats["error"] += 1
    return stats
