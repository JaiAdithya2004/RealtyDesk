"""The LangGraph brain.

START -> pre_guards -> understand -> capture_lead -> router
router -> tool_think <-> tool_act   (step-capped loop)   | handoff | post_guards
tool_think decides for every message whether a tool is needed, then goes to compose, or:
  -> submit_approval (if a visit was held or moved) -> compose
                      with auto_confirm_visits: book it -> post_guards (fixed reply)
  -> confirm_cancel (if a visit was cancelled) -> post_guards (fixed reply)
compose -> reflect -> (retry compose once | handoff) -> post_guards -> send
send -> await_approval (interrupt) -> finalize_visit -> post_guards -> send -> END

Every model failure (outage, refusal, invalid structure) fails CLOSED: the buyer
gets a fixed handoff message and a human is notified; an unreviewed draft is
never sent. Fixed templates are marked `draft_trusted` and skip post checks.

The interrupt sits BEFORE confirm_visit. Side effects happen in earlier nodes
(submit_approval) because a node that calls interrupt() re-runs from its top
on resume.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.common.timeutil import IST
from frontdesk.common.visibility import hide
from frontdesk.db.models import Lead, Project, Slot, Tenant, Visit
from frontdesk.engine import guards, prompts, templates
from frontdesk.engine.llm import LLM, LLMError, Msg
from frontdesk.engine.memory import recall
from frontdesk.engine.progress import STAGES, Progress
from frontdesk.engine.schemas import Critique, ToolDecision, Understanding
from frontdesk.engine.state import AgentState
from frontdesk.engine.store import add_message, record_guard_event
from frontdesk.importer.inventory import top_up_visit_slots
from frontdesk.observability import NoopTracer, Tracer
from frontdesk.recommend.events import record_tool_use
from frontdesk.schedule.busy import refresh_before_booking
from frontdesk.tools import (
    call_tool,
    confirm_visit,
    raise_handoff,
    reject_visit,
    submit_for_approval,
)
from frontdesk.tools._common import failure
from frontdesk.tools.my_visits import ACCOUNT_KEY, release_visit

MOVED_NOTE = "moved by buyer"
AUTO_APPROVER = "auto"
MAX_UPCOMING_VISITS = 3  # per buyer, so one chat cannot fill a company's calendar
LEAD_SLOTS = ("name", "phone", "email", "budget_min_inr", "budget_max_inr", "bhk", "timeline")

# Which violation maps to which handoff reason and fixed reply.
_BLOCK_REPLY = {
    "payment_solicitation": ("payment", "payment_refusal"),
    "protected_steering": ("community_steering", "community_refusal"),
}


@dataclass
class Deps:
    session_factory: Callable[[], Session]
    llm: LLM
    clock: Callable[[], datetime]
    max_steps: int = 4
    max_reflect_retries: int = 1
    tracer: Tracer = field(default_factory=NoopTracer)
    embedder: Any = None  # None -> knowledge search runs keyword-only
    reranker: Any = None
    # True: a free time on the calendar is booked at once. False: staff approve first.
    auto_confirm_visits: bool = False
    history_messages: int = 8  # how much of the chat the model is shown
    max_upcoming_visits: int = MAX_UPCOMING_VISITS
    # "always": every drafted reply gets a second model call to check it.
    # "smart": skip it for replies with no looked-up facts or numbers (greetings, thanks).
    review: str = "always"
    progress: Progress = field(default_factory=Progress)  # what step each chat is on


# Only these keys of a node's output are copied into a trace: no free text, no PII.
_TRACE_KEYS = ("intent", "lang", "guard_action", "guard_flags", "status", "approval", "llm_failed")


def _traced(tracer: Tracer, name: str, fn, progress: Progress | None = None):
    def run(state):
        if progress is not None and name in STAGES:
            progress.set(state.get("thread_id"), STAGES[name])
        with tracer.span(f"node.{name}") as h:
            try:
                out = fn(state)
            except GraphInterrupt:
                h.update(note="interrupted: waiting for staff")
                raise
            if isinstance(out, dict):
                h.update(output={k: out[k] for k in _TRACE_KEYS if k in out})
            return out

    return run


def _history(state: AgentState, limit: int) -> list[Msg]:
    return [Msg(role=m["role"], content=m["content"]) for m in state.get("messages", [])][-limit:]


_RAW_PRICE = {
    "price_inr": "price_display",
    "price_from_inr": "price_from_display",
    "price_to_inr": "price_to_display",
}


def _ist(iso: str) -> str | None:
    """'2026-12-14T08:30:00+00:00' -> 'Sun 14 Dec, 2:00 PM IST', or None if it is not a time."""
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return templates.when(dt if dt.tzinfo else dt.replace(tzinfo=UTC))


def _slim(value, nested: bool = False):
    """Drop what the model does not need: nulls, "stale": false, a raw number that
    already has a display string, and per-row timestamps on fresh data."""
    if isinstance(value, list):
        return [_slim(v, True) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if v is None or (k == "stale" and v is False):
            continue
        if k in _RAW_PRICE and value.get(_RAW_PRICE[k]):
            continue
        if k == "starts_at" and isinstance(v, str) and (shown := _ist(v)):
            out["starts"] = shown  # already in IST: neither the writer nor the checker converts
            continue
        if k == "as_of" and nested and not value.get("stale"):
            continue
        out[k] = _slim(v, nested or k == "data")
    return out


# A buyer who names a time or a day ("2 pm", "tomorrow", "shaam", "Monday") has chosen one.
_TIME_WORDS = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|baje|bje)\b|\b\d{1,2}:\d{2}\b|"
    r"\b(?:morning|afternoon|evening|noon|subah|dopahar|shaam|sham|tomorrow|today|kal|parso|aaj|"
    r"mon|tue|wed|thu|fri|sat|sun)[a-z]*\b|"
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b",
    re.I,
)


_CLOCK = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje|bje)\b|\b(\d{1,2}):(\d{2})\b", re.I)


def _clock_times(text: str) -> set[tuple[int, int]]:
    """Clock times a buyer wrote, as (hour, minute) in 24-hour form. '2 baje' could be either half."""
    found: set[tuple[int, int]] = set()
    for m in _CLOCK.finditer(text):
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


def _slot_not_chosen(state: AgentState, decision: dict, db: Session):
    """Holding or moving a visit needs the buyer's choice, and it must be the time they chose:
    a time they were shown earlier or one they name now, and if they name a clock time, that
    exact time. The model may propose; it may not pick or change the time for them."""
    if decision.get("tool") not in ("hold_visit", "reschedule_visit"):
        return None
    slot = (decision.get("args") or {}).get("slot_id")
    said = state.get("user_text", "")
    if slot not in state.get("offered_before", []) and not _TIME_WORDS.search(said):
        return (
            failure(
                "not_chosen",
                "The buyer has not chosen a time yet. Offer the open times and let them pick one.",
            ),
            [],
        )
    wanted = _clock_times(said)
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


def _account(state: AgentState) -> str | None:
    """The signed-in buyer's email, from their session. Never from chat text."""
    return (state.get("contact") or {}).get("email")


def _slots_hint(state: AgentState) -> str | None:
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


def _context(state: AgentState, **extra) -> Msg:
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
    ctx = {k: _slim(v) for k, v in ctx.items() if v not in (None, [], {}, "")}
    body = json.dumps(ctx, default=str, ensure_ascii=False, separators=(",", ":"))
    return Msg(role="user", content="CONTEXT " + body)


def build_graph(deps: Deps, checkpointer: BaseCheckpointSaver):
    def session():
        s = deps.session_factory()
        return s, s.begin()

    def event(state: AgentState, guard: str, stage: str, action: str, detail: dict | None = None):
        s, tx = session()
        with s, tx:
            record_guard_event(
                s, state["tenant_id"], state["thread_id"], guard, stage, action, detail
            )

    def raise_(state: AgentState, reason: str, summary: str) -> None:
        s, tx = session()
        with s, tx:
            raise_handoff(
                s, state["tenant_id"], state["thread_id"], reason, summary,
                lead_id=state.get("lead_id"), now=deps.clock(),
            )  # fmt: skip

    # ---------------------------------------------------------------- nodes
    def pre_guards(state: AgentState) -> dict:
        text = state["user_text"]
        verdict = guards.pre_check(text, state.get("sensitive") or [])
        lang = state.get("lang") or guards.detect_lang_hint(text)
        s, tx = session()
        with s, tx:
            add_message(
                s,
                state["tenant_id"],
                state["thread_id"],
                "buyer",
                text,
                meta={"account": _account(state)} if _account(state) else None,
            )
            banned = (
                s.scalar(select(Tenant.banned_claims).where(Tenant.tenant_id == state["tenant_id"]))
                or []
            )
            hidden = s.scalar(
                select(Tenant.hidden_fields).where(Tenant.tenant_id == state["tenant_id"])
            )
            memory = recall(
                s, state["tenant_id"], state["thread_id"], _account(state), deps.clock()
            )
            for flag in verdict.flags:
                action = "flag"
                if flag.startswith(("payment", "sensitive")):
                    action = "handoff"
                elif flag.startswith("protected"):
                    action = "block"
                record_guard_event(
                    s, state["tenant_id"], state["thread_id"], flag.split(":")[0], "pre", action,
                    {"flag": flag},
                )  # fmt: skip
        return {
            "messages": [{"role": "user", "content": text}],
            "offered_before": state.get("offered_slots", []),
            "lang": lang,
            "intent": "other",
            "guard_action": verdict.action,
            "guard_flags": verdict.flags,
            "handoff_reason": verdict.reason,
            "reply_key": verdict.reply_key,
            "draft_trusted": verdict.reply_key is not None,
            "banned_claims": banned,
            "hidden_fields": hidden or [],
            "llm_failed": False,
            "steps": 0,
            "last_decision": {},
            "tool_results": [],
            "critique": [],
            "retries": 0,
            "draft": templates.render(verdict.reply_key, lang) if verdict.reply_key else "",
            "visit_id": None,
            "replaces_visit_id": None,
            "cancelled": None,
            "memory": memory,
            "approval": None,
            "decision": None,
            "status": "ok",
            "reply": "",
        }

    def understand(state: AgentState) -> dict:
        try:
            u = deps.llm.structured(
                Understanding, prompts.understand(), _history(state, deps.history_messages)
            )
        except LLMError:
            flags = state.get("guard_flags", []) + ["llm_error:understand"]
            return {"llm_failed": True, "guard_flags": flags}
        merged = {**state.get("slots", {}), **u.slots.model_dump(exclude_none=True)}
        out: dict = {"intent": u.intent, "lang": u.lang, "slots": merged}
        if u.steering_request:  # second layer behind the deterministic guard
            event(state, "protected_steering", "pre", "block", {"layer": "llm"})
            out.update(
                guard_action="reply",
                reply_key="community_refusal",
                draft_trusted=True,
                draft=templates.render("community_refusal", u.lang),
                guard_flags=state.get("guard_flags", []) + ["protected_steering"],
            )
        return out

    def capture_lead(state: AgentState) -> dict:
        # A signed-in buyer's details are known already; what they type in chat wins.
        slots = {**(state.get("contact") or {}), **state.get("slots", {})}
        fields = {k: slots[k] for k in LEAD_SLOTS if slots.get(k) is not None}
        if slots.get("locality"):
            fields["locality_pref"] = slots["locality"]
        if not fields:
            return {}
        s, tx = session()
        with s, tx:
            res, _ = call_tool(
                "save_lead",
                {**fields, "lang": state.get("lang")},
                db=s,
                tenant_id=state["tenant_id"],
                now=deps.clock(),
                ctx={"thread_id": state["thread_id"]},
            )
            if res.ok and _account(state):  # lets later chats find this buyer again
                lead = s.get(Lead, res.data.lead_id)
                lead.facts = {**(lead.facts or {}), ACCOUNT_KEY: _account(state)}
        out: dict = {"slots": slots}
        if res.ok:
            out["lead_id"] = res.data.lead_id
        else:
            out["tool_results"] = state.get("tool_results", []) + [
                {"tool": "save_lead", "result": res.model_dump(mode="json")}
            ]
        return out

    def tool_think(state: AgentState) -> dict:
        if state.get("steps", 0) >= deps.max_steps:
            flags = state.get("guard_flags", []) + ["step_cap_hit"]
            return {
                "last_decision": {"action": "finish", "reason": "step cap"},
                "guard_flags": flags,
            }
        now = deps.clock().astimezone(IST).strftime("%A %d %B %Y, %H:%M IST")
        extra = {"now": now}
        hint = _slots_hint(state)
        if hint:
            extra["hint"] = hint
        try:
            d = deps.llm.structured(
                ToolDecision,
                prompts.decide(),
                [*_history(state, deps.history_messages), _context(state, **extra)],
            )
        except LLMError:
            flags = state.get("guard_flags", []) + ["llm_error:tool_think"]
            return {
                "last_decision": {"action": "finish", "reason": "llm error"},
                "guard_flags": flags,
            }
        return {"last_decision": {**d.model_dump(), "args": d.args}}

    def tool_act(state: AgentState) -> dict:
        d = state["last_decision"]
        s, tx = session()
        with s, tx:
            if d.get("tool") == "find_slots":
                top_up_visit_slots(s, state["tenant_id"], deps.clock())
            if d.get("tool") in ("find_slots", "hold_visit", "reschedule_visit"):
                refresh_before_booking(s, state["tenant_id"], deps.clock())
            chosen = _slot_not_chosen(state, d, s)
            res, dropped = chosen or call_tool(
                d.get("tool") or "",
                d.get("args") or {},
                db=s,
                tenant_id=state["tenant_id"],
                now=deps.clock(),
                ctx={
                    "thread_id": state["thread_id"],
                    "lead_id": state.get("lead_id"),
                    "account": _account(state),
                    "embedder": deps.embedder,
                    "reranker": deps.reranker,
                },
            )
            record_tool_use(
                s, state["tenant_id"], state["thread_id"], d.get("tool"), d.get("args") or {}, res
            )
        entry = {
            "tool": d.get("tool"),
            "args": d.get("args") or {},
            "result": hide(res.model_dump(mode="json"), state.get("hidden_fields")),
        }
        out: dict = {
            "steps": state.get("steps", 0) + 1,
            "tool_results": state.get("tool_results", []) + [entry],
        }
        if dropped:
            out["guard_flags"] = state.get("guard_flags", []) + [
                f"injected_arg_dropped:{','.join(dropped)}"
            ]
            event(
                state, "injected_arg", "tool", "flag", {"tool": d.get("tool"), "dropped": dropped}
            )
        if res.ok and d.get("tool") == "find_slots":
            shown = [x.slot_id for x in res.data.slots]
            out["offered_slots"] = shown  # the buyer is about to see these
        if res.ok and d.get("tool") == "save_lead":
            out["lead_id"] = res.data.lead_id
        if res.ok and d.get("tool") in ("hold_visit", "reschedule_visit"):
            out["visit_id"] = res.data.visit_id
            out["approval"] = "to_submit"
        if res.ok and d.get("tool") == "reschedule_visit":
            out["replaces_visit_id"] = res.data.replaces_visit_id
        if res.ok and d.get("tool") == "cancel_visit":
            out["cancelled"] = {"project": res.data.project_name, "when": res.data.when}
        return out

    def after_think(state: AgentState) -> str:
        d = state.get("last_decision", {})
        if d.get("action") == "call":
            return "tool_act"
        if state.get("approval") == "to_submit":
            return "submit_approval"
        return "confirm_cancel" if state.get("cancelled") else "compose"

    def confirm_cancel(state: AgentState) -> dict:
        """Fixed wording, so the model cannot misreport what was cancelled."""
        return {
            "draft": templates.render("cancelled_by_you", state.get("lang"), **state["cancelled"]),
            "draft_trusted": True,
        }

    def book(state: AgentState) -> dict:
        """Confirm the held time straight away. The reply is fixed wording, so the model
        can neither claim a booking that failed nor misstate the time."""
        tenant, visit_id, now = state["tenant_id"], state["visit_id"], deps.clock()
        s, tx = session()
        with s, tx:
            lead_id, starts, project = s.execute(
                select(Visit.lead_id, Slot.starts_at, Project.name)
                .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
                .join(
                    Project,
                    (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id),
                )
                .where(Visit.tenant_id == tenant, Visit.id == visit_id)
            ).one()
            upcoming = s.scalar(
                select(func.count())
                .select_from(Visit)
                .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
                .where(
                    Visit.tenant_id == tenant,
                    Visit.lead_id == lead_id,
                    Visit.status == "confirmed",
                    Slot.starts_at > now,
                )
            )
            res = submit_for_approval(s, tenant, visit_id, now=now)
            moving = state.get("replaces_visit_id")
            full = not moving and upcoming >= deps.max_upcoming_visits
            if res.ok:
                decide = reject_visit if full else confirm_visit
                res = decide(s, tenant, visit_id, AUTO_APPROVER, now=now)
            if res.ok and moving:
                release_visit(s, tenant, moving, MOVED_NOTE)
        if not res.ok:
            entry = {"tool": "book_visit", "args": {}, "result": res.model_dump(mode="json")}
            return {
                "approval": None,
                "visit_id": None,
                "tool_results": state.get("tool_results", []) + [entry],
            }
        key = "too_many_visits" if full else "moved" if moving else "booked"
        return {
            "approval": "decided",
            "status": "ok",
            "draft_trusted": True,
            "draft": templates.render(
                key, state.get("lang"), when=templates.when(starts), project=project
            ),
        }

    def submit_approval(state: AgentState) -> dict:
        if deps.auto_confirm_visits:
            return book(state)
        s, tx = session()
        with s, tx:
            res = submit_for_approval(s, state["tenant_id"], state["visit_id"], now=deps.clock())
        if res.ok:
            return {"approval": "pending", "status": "awaiting_approval"}
        entry = {"tool": "submit_for_approval", "args": {}, "result": res.model_dump(mode="json")}
        return {
            "approval": None,
            "visit_id": None,
            "tool_results": state.get("tool_results", []) + [entry],
        }

    def after_submit(state: AgentState) -> str:
        return "post_guards" if state.get("approval") == "decided" else "compose"

    def compose(state: AgentState) -> dict:
        try:
            draft = deps.llm.text(
                prompts.reply(),
                [
                    *_history(state, deps.history_messages),
                    _context(state, critique=state.get("critique", [])),
                ],
            )
        except LLMError:
            flags = state.get("guard_flags", []) + ["llm_error:compose"]
            return {"llm_failed": True, "guard_flags": flags}
        return {"draft": draft, "draft_trusted": False}

    def after_compose(state: AgentState) -> str:
        if state.get("llm_failed"):
            return "handoff"
        # The code checks in post_guards run on every reply either way.
        small_talk = not (
            state.get("tool_results")
            or state.get("memory")
            or any(c.isdigit() for c in state["draft"])
        )
        return "post_guards" if deps.review == "smart" and small_talk else "reflect"

    def reflect(state: AgentState) -> dict:
        try:
            c = deps.llm.structured(
                Critique, prompts.review(), [_context(state, draft=state["draft"])]
            )
        except LLMError:  # fail closed: an unreviewed draft is never sent
            flags = state.get("guard_flags", []) + ["llm_error:reflect"]
            return {"llm_failed": True, "guard_flags": flags}
        return {
            "critique": [] if c.ok else c.issues,
            "retries": state.get("retries", 0) + (0 if c.ok else 1),
        }

    def after_reflect(state: AgentState) -> str:
        if state.get("llm_failed"):
            return "handoff"
        if not state.get("critique"):
            return "post_guards"
        return "compose" if state["retries"] <= deps.max_reflect_retries else "handoff"

    def handoff(state: AgentState) -> dict:
        if state.get("llm_failed"):
            reason = "guard_failure"
        else:
            reason = state.get("handoff_reason") or (
                "guard_failure" if state.get("critique") else "user_request"
            )
        raise_(state, reason, f"intent={state.get('intent')}; flags={state.get('guard_flags')}")
        key = state.get("reply_key") or "handoff"
        return {
            "draft": templates.render(key, state.get("lang")),
            "draft_trusted": True,
            "status": "handoff",
        }

    def post_guards(state: AgentState) -> dict:
        if state.get("draft_trusted"):
            return {}
        user_texts = [m["content"] for m in state.get("messages", []) if m["role"] == "user"]
        results = state.get("tool_results", [])
        approval = state.get("approval")
        # Saying "your visit is booked" is true if we just looked it up and it is.
        looked_up = any(
            r.get("tool") == "list_my_visits" and (r["result"].get("data") or {}).get("visits")
            for r in results
        )
        if approval is None and (looked_up or (state.get("memory") or {}).get("upcoming_visits")):
            approval = "decided"
        violations = guards.post_check(
            state["draft"],
            results,
            # a budget from an earlier chat is something the buyer said, so it may be repeated
            slots={**(state.get("memory") or {}), **state.get("slots", {})},
            user_texts=user_texts,
            banned_claims=state.get("banned_claims"),
            approval=approval,
        )
        if not violations:
            return {}
        s, tx = session()
        with s, tx:
            for v in violations:
                record_guard_event(
                    s, state["tenant_id"], state["thread_id"], v.name, "post",
                    "block" if v.action == "block" else "rewrite", {"detail": v.detail},
                )  # fmt: skip
        flags = state.get("guard_flags", []) + [v.name for v in violations]
        blocks = [v for v in violations if v.action == "block"]
        if blocks:
            reason, key = _BLOCK_REPLY.get(blocks[0].name, ("guard_failure", "verify_fallback"))
            raise_(state, reason, "blocked: " + ", ".join(v.name for v in blocks))
            return {
                "guard_flags": flags,
                "handoff_reason": reason,
                "draft": templates.render(key, state.get("lang")),
                "draft_trusted": True,
                "status": "handoff",
            }
        note = next(v for v in violations if v.name == "stale_not_hedged")
        hedge = templates.render(
            "stale_note", state.get("lang"), as_of=templates.stale_date(note.detail)
        )
        return {"guard_flags": flags, "draft": f"{state['draft'].rstrip()}\n\n{hedge}"}

    def send(state: AgentState) -> dict:
        reply = state["draft"]
        s, tx = session()
        with s, tx:
            add_message(
                s,
                state["tenant_id"],
                state["thread_id"],
                "agent",
                reply,
                state.get("lang"),
                {
                    "status": state.get("status"),
                    "intent": state.get("intent"),
                    "flags": state.get("guard_flags", []),
                },
            )
        return {"reply": reply, "messages": [{"role": "assistant", "content": reply}]}

    def after_send(state: AgentState) -> str:
        return "await_approval" if state.get("approval") == "pending" else END

    def await_approval(state: AgentState) -> dict:
        decision = interrupt(
            {
                "kind": "visit_approval",
                "tenant_id": state["tenant_id"],
                "thread_id": state["thread_id"],
                "visit_id": state["visit_id"],
                "lead_id": state.get("lead_id"),
            }
        )
        return {"decision": decision if isinstance(decision, dict) else {}}

    def finalize_visit(state: AgentState) -> dict:
        dec = state.get("decision") or {}
        staff_id = (dec.get("staff_id") or "").strip()
        if not staff_id or not isinstance(dec.get("approved"), bool):
            return {"decision": None}  # not a valid staff decision; stay pending
        lang = state.get("lang")
        s, tx = session()
        with s, tx:
            run = confirm_visit if dec["approved"] else reject_visit
            res = run(
                s,
                state["tenant_id"],
                state["visit_id"],
                staff_id,
                note=dec.get("note"),
                now=deps.clock(),
            )
            if res.ok and dec["approved"] and state.get("replaces_visit_id"):
                release_visit(s, state["tenant_id"], state["replaces_visit_id"], MOVED_NOTE)
            slot_start = s.scalar(
                select(Slot.starts_at)
                .join(Visit, (Visit.tenant_id == Slot.tenant_id) & (Visit.slot_id == Slot.id))
                .where(Visit.tenant_id == state["tenant_id"], Visit.id == state["visit_id"])
            )
        if not res.ok and res.error_code == "hold_expired":
            key = "expired"
        elif not res.ok:
            return {"decision": None}
        else:
            key = "confirmed" if dec["approved"] else "rejected"
        return {
            "approval": "decided",
            "status": "ok",
            "draft_trusted": True,
            "draft": templates.render(key, lang, when=templates.when(slot_start)),
        }

    def after_finalize(state: AgentState) -> str:
        return "post_guards" if state.get("approval") == "decided" else "await_approval"

    def after_pre(state: AgentState) -> str:
        return {"handoff": "handoff", "reply": "post_guards"}.get(
            state.get("guard_action", "pass"), "understand"
        )

    def route(state: AgentState) -> str:
        if state.get("llm_failed"):
            return "handoff"
        if state.get("guard_action") == "reply":  # e.g. steering refusal: fixed reply, no tools
            return "post_guards"
        # Everything else goes to the agent, which decides for itself whether to use a tool.
        return "handoff" if state.get("intent") == "handoff_request" else "tool_think"

    # ---------------------------------------------------------------- wiring
    g = StateGraph(AgentState)
    for name, fn in {
        "pre_guards": pre_guards, "understand": understand, "capture_lead": capture_lead,
        "tool_think": tool_think, "tool_act": tool_act, "submit_approval": submit_approval,
        "compose": compose, "reflect": reflect, "handoff": handoff, "post_guards": post_guards,
        "send": send, "await_approval": await_approval, "finalize_visit": finalize_visit,
        "confirm_cancel": confirm_cancel,
    }.items():  # fmt: skip
        g.add_node(name, _traced(deps.tracer, name, fn, deps.progress))

    g.add_edge(START, "pre_guards")
    g.add_conditional_edges("pre_guards", after_pre, ["understand", "handoff", "post_guards"])
    g.add_edge("understand", "capture_lead")
    g.add_conditional_edges("capture_lead", route, ["tool_think", "handoff", "post_guards"])
    g.add_conditional_edges(
        "tool_think", after_think, ["tool_act", "submit_approval", "confirm_cancel", "compose"]
    )
    g.add_edge("confirm_cancel", "post_guards")
    g.add_edge("tool_act", "tool_think")
    g.add_conditional_edges("submit_approval", after_submit, ["post_guards", "compose"])
    g.add_conditional_edges("compose", after_compose, ["reflect", "post_guards", "handoff"])
    g.add_conditional_edges("reflect", after_reflect, ["post_guards", "compose", "handoff"])
    g.add_edge("handoff", "post_guards")
    g.add_edge("post_guards", "send")
    g.add_conditional_edges("send", after_send, ["await_approval", END])
    g.add_edge("await_approval", "finalize_visit")
    g.add_conditional_edges("finalize_visit", after_finalize, ["post_guards", "await_approval"])
    return g.compile(checkpointer=checkpointer)
