"""Rules for when a visit may be held or moved: the buyer must have chosen the time."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.common.timeutil import IST
from frontdesk.db.models import Slot
from frontdesk.engine.state import AgentState
from frontdesk.tools._common import failure

# A buyer who names a time or a day ("2 pm", "tomorrow", "shaam", "Monday") has chosen one.
TIME_WORDS = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|baje|bje)\b|\b\d{1,2}:\d{2}\b|"
    r"\b(?:morning|afternoon|evening|noon|subah|dopahar|shaam|sham|tomorrow|today|kal|parso|aaj|"
    r"mon|tue|wed|thu|fri|sat|sun)[a-z]*\b|"
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b",
    re.I,
)


CLOCK = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje|bje)\b|\b(\d{1,2}):(\d{2})\b", re.I)


def clock_times(text: str) -> set[tuple[int, int]]:
    """Clock times a buyer wrote, as (hour, minute) in 24-hour form. '2 baje' could be either half."""
    found: set[tuple[int, int]] = set()
    for m in CLOCK.finditer(text):
        if m.group(3):
            hour, minute, word = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower()
            if hour > 12 or minute > 59:
                continue
            if word == "am":
                found.add((hour % 12, minute))
            elif word == "pm":
                found.add((hour % 12 + 12, minute))
            else:
                found.update({(hour % 12, minute), (hour % 12 + 12, minute)})
        else:
            hour, minute = int(m.group(4)), int(m.group(5))
            if hour < 24 and minute < 60:
                found.add((hour, minute))
    return found


def slot_not_chosen(state: AgentState, decision: dict, db: Session):
    """Holding or moving a visit needs the buyer's choice, and it must be the time they chose:
    a time they were shown earlier or one they name now, and if they name a clock time, that
    exact time. The model may propose; it may not pick or change the time for them."""
    if decision.get("tool") not in ("hold_visit", "reschedule_visit"):
        return None
    slot = (decision.get("args") or {}).get("slot_id")
    said = state.get("user_text", "")
    if slot not in state.get("offered_before", []) and not TIME_WORDS.search(said):
        return (
            failure(
                "not_chosen",
                "The buyer has not chosen a time yet. Offer the open times and let them pick one.",
            ),
            [],
        )
    wanted = clock_times(said)
    if wanted and isinstance(slot, int):
        starts = db.scalar(
            select(Slot.starts_at).where(Slot.tenant_id == state["tenant_id"], Slot.id == slot)
        )
        if starts is not None:
            local = starts.astimezone(IST)
            if (local.hour, local.minute) not in wanted:
                return (
                    failure(
                        "time_mismatch",
                        "That slot is not the time the buyer named. Say which times are open "
                        "and let them choose; never book a different time for them.",
                    ),
                    [],
                )
    return None
