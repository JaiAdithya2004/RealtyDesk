"""What the model is shown besides the chat history, and the hints it is given."""

import json
from datetime import UTC, datetime

from frontdesk.engine import templates
from frontdesk.engine.llm import Msg
from frontdesk.engine.state import AgentState


def history(state: AgentState, limit: int) -> list[Msg]:
    return [Msg(role=m["role"], content=m["content"]) for m in state.get("messages", [])][-limit:]


RAW_PRICE = {
    "price_inr": "price_display",
    "price_from_inr": "price_from_display",
    "price_to_inr": "price_to_display",
}


def ist(iso: str) -> str | None:
    """'2026-12-14T08:30:00+00:00' -> 'Sun 14 Dec, 2:00 PM IST', or None if it is not a time."""
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return templates.when(dt if dt.tzinfo else dt.replace(tzinfo=UTC))


def slim(value, nested: bool = False):
    """Drop what the model does not need: nulls, "stale": false, a raw number that
    already has a display string, and per-row timestamps on fresh data."""
    if isinstance(value, list):
        return [slim(v, True) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if v is None or (k == "stale" and v is False):
            continue
        if k in RAW_PRICE and value.get(RAW_PRICE[k]):
            continue
        if k == "starts_at" and isinstance(v, str) and (shown := ist(v)):
            out["starts"] = shown  # already in IST: neither the writer nor the checker converts
            continue
        if k == "as_of" and nested and not value.get("stale"):
            continue
        out[k] = slim(v, nested or k == "data")
    return out


def account(state: AgentState) -> str | None:
    """The signed-in buyer's email, from their session. Never from chat text."""
    return (state.get("contact") or {}).get("email")


def slots_hint(state: AgentState) -> str | None:
    """A nudge, not a command: once the buyer has named a project and no visit
    times have been looked up yet, remind the model it can offer some now."""
    if not (state.get("slots") or {}).get("project_name"):
        return None
    if state.get("offered_slots") or state.get("visit_id") or state.get("approval"):
        return None
    if any(r.get("tool") == "find_slots" for r in state.get("tool_results", [])):
        return None
    if state.get("intent") in ("handoff_request", "smalltalk"):
        return None
    return (
        "The buyer has named a project but you have not looked up visit times yet. "
        "If it fits what they just said, call find_slots and offer a few times."
    )


def context(state: AgentState, **extra) -> Msg:
    """What the model is shown besides the chat history. Tool results are
    included verbatim; the model may not state numbers that are not in here."""
    ctx = {
        "intent": state.get("intent"),
        "lang": state.get("lang"),
        "slots": state.get("slots", {}),
        "tool_results": state.get("tool_results", []),
        "approval": state.get("approval"),
        "not_shared": state.get("hidden_fields") or [],
        "returning_buyer": state.get("memory") or None,
        **extra,
    }
    ctx = {k: slim(v) for k, v in ctx.items() if v not in (None, [], {}, "")}
    body = json.dumps(ctx, default=str, ensure_ascii=False, separators=(",", ":"))
    return Msg(role="user", content="CONTEXT " + body)
