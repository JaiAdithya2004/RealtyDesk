"""The LangGraph brain.

START -> pre_guards -> understand -> capture_lead -> router
router -> tool_think <-> tool_act   (step-capped loop)   | compose | handoff | post_guards
tool_think -> submit_approval (if a visit was held) -> compose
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
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.db.models import Slot, Tenant, Visit
from frontdesk.engine import guards, prompts, templates
from frontdesk.engine.llm import LLM, LLMError, Msg
from frontdesk.engine.schemas import Critique, ToolDecision, Understanding
from frontdesk.engine.state import AgentState
from frontdesk.engine.store import add_message, record_guard_event
from frontdesk.observability import NoopTracer, Tracer
from frontdesk.tools import (
    LLM_TOOL_SPECS,
    call_tool,
    confirm_visit,
    raise_handoff,
    reject_visit,
    submit_for_approval,
)

HISTORY_WINDOW = 12
LEAD_SLOTS = ("name", "phone", "email", "budget_min_inr", "budget_max_inr", "bhk", "timeline")
TOOL_INTENTS = {"search_units", "unit_question", "schedule_visit", "knowledge_question"}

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


# Only these keys of a node's output are copied into a trace: no free text, no PII.
_TRACE_KEYS = ("intent", "lang", "guard_action", "guard_flags", "status", "approval", "llm_failed")


def _traced(tracer: Tracer, name: str, fn):
    def run(state):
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


def _history(state: AgentState) -> list[Msg]:
    return [Msg(role=m["role"], content=m["content"]) for m in state.get("messages", [])][
        -HISTORY_WINDOW:
    ]


def _context(state: AgentState, **extra) -> Msg:
    """What the model is shown besides the chat history. Tool results are
    included verbatim; the model may not state numbers that are not in here."""
    ctx = {
        "intent": state.get("intent"),
        "lang": state.get("lang"),
        "slots": state.get("slots", {}),
        "tool_results": state.get("tool_results", []),
        "approval": state.get("approval"),
        **extra,
    }
    return Msg(role="user", content="CONTEXT " + json.dumps(ctx, default=str, ensure_ascii=False))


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
            add_message(s, state["tenant_id"], state["thread_id"], "buyer", text)
            banned = (
                s.scalar(select(Tenant.banned_claims).where(Tenant.tenant_id == state["tenant_id"]))
                or []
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
            "lang": lang,
            "intent": "other",
            "guard_action": verdict.action,
            "guard_flags": verdict.flags,
            "handoff_reason": verdict.reason,
            "reply_key": verdict.reply_key,
            "draft_trusted": verdict.reply_key is not None,
            "banned_claims": banned,
            "llm_failed": False,
            "steps": 0,
            "last_decision": {},
            "tool_results": [],
            "critique": [],
            "retries": 0,
            "draft": templates.render(verdict.reply_key, lang) if verdict.reply_key else "",
            "visit_id": None,
            "approval": None,
            "decision": None,
            "status": "ok",
            "reply": "",
        }

    def understand(state: AgentState) -> dict:
        try:
            u = deps.llm.structured(Understanding, prompts.UNDERSTAND, _history(state))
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
        slots = state.get("slots", {})
        fields = {k: slots[k] for k in LEAD_SLOTS if slots.get(k) is not None}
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
        out: dict = {}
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
        specs = json.dumps([s.schema() for s in LLM_TOOL_SPECS.values()])
        try:
            d = deps.llm.structured(
                ToolDecision, prompts.tool_system(specs), [*_history(state), _context(state)]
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
            res, dropped = call_tool(
                d.get("tool") or "",
                d.get("args") or {},
                db=s,
                tenant_id=state["tenant_id"],
                now=deps.clock(),
                ctx={
                    "thread_id": state["thread_id"],
                    "lead_id": state.get("lead_id"),
                    "embedder": deps.embedder,
                    "reranker": deps.reranker,
                },
            )
        entry = {
            "tool": d.get("tool"),
            "args": d.get("args") or {},
            "result": res.model_dump(mode="json"),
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
        if res.ok and d.get("tool") == "save_lead":
            out["lead_id"] = res.data.lead_id
        if res.ok and d.get("tool") == "hold_visit":
            out["visit_id"] = res.data.visit_id
            out["approval"] = "to_submit"
        return out

    def after_think(state: AgentState) -> str:
        d = state.get("last_decision", {})
        if d.get("action") == "call":
            return "tool_act"
        return "submit_approval" if state.get("approval") == "to_submit" else "compose"

    def submit_approval(state: AgentState) -> dict:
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

    def compose(state: AgentState) -> dict:
        try:
            draft = deps.llm.text(
                prompts.COMPOSE,
                [*_history(state), _context(state, critique=state.get("critique", []))],
            )
        except LLMError:
            flags = state.get("guard_flags", []) + ["llm_error:compose"]
            return {"llm_failed": True, "guard_flags": flags}
        return {"draft": draft, "draft_trusted": False}

    def after_compose(state: AgentState) -> str:
        return "handoff" if state.get("llm_failed") else "reflect"

    def reflect(state: AgentState) -> dict:
        try:
            c = deps.llm.structured(
                Critique, prompts.REFLECT, [_context(state, draft=state["draft"])]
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
        violations = guards.post_check(
            state["draft"],
            state.get("tool_results", []),
            slots=state.get("slots"),
            user_texts=user_texts,
            banned_claims=state.get("banned_claims"),
            approval=state.get("approval"),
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
        intent = state.get("intent")
        if intent == "handoff_request":
            return "handoff"
        return "tool_think" if intent in TOOL_INTENTS else "compose"

    # ---------------------------------------------------------------- wiring
    g = StateGraph(AgentState)
    for name, fn in {
        "pre_guards": pre_guards, "understand": understand, "capture_lead": capture_lead,
        "tool_think": tool_think, "tool_act": tool_act, "submit_approval": submit_approval,
        "compose": compose, "reflect": reflect, "handoff": handoff, "post_guards": post_guards,
        "send": send, "await_approval": await_approval, "finalize_visit": finalize_visit,
    }.items():  # fmt: skip
        g.add_node(name, _traced(deps.tracer, name, fn))

    g.add_edge(START, "pre_guards")
    g.add_conditional_edges("pre_guards", after_pre, ["understand", "handoff", "post_guards"])
    g.add_edge("understand", "capture_lead")
    g.add_conditional_edges(
        "capture_lead", route, ["tool_think", "compose", "handoff", "post_guards"]
    )
    g.add_conditional_edges("tool_think", after_think, ["tool_act", "submit_approval", "compose"])
    g.add_edge("tool_act", "tool_think")
    g.add_edge("submit_approval", "compose")
    g.add_conditional_edges("compose", after_compose, ["reflect", "handoff"])
    g.add_conditional_edges("reflect", after_reflect, ["post_guards", "compose", "handoff"])
    g.add_edge("handoff", "post_guards")
    g.add_edge("post_guards", "send")
    g.add_conditional_edges("send", after_send, ["await_approval", END])
    g.add_edge("await_approval", "finalize_visit")
    g.add_conditional_edges("finalize_visit", after_finalize, ["post_guards", "await_approval"])
    return g.compile(checkpointer=checkpointer)
