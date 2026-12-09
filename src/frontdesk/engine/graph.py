"""The LangGraph brain.

START -> pre_guards -> understand -> capture_lead -> router
router -> tool_think <-> tool_act   (step-capped loop)   | compose | handoff
tool_think -> submit_approval (if a visit was held) -> compose
compose -> reflect -> (retry compose once | handoff) -> post_guards -> send
send -> await_approval (interrupt) -> finalize_visit -> post_guards -> send -> END

The interrupt sits BEFORE confirm_visit. Side effects happen in earlier nodes
(submit_approval) because a node that calls interrupt() re-runs from its top
on resume.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.db.models import Slot, Visit
from frontdesk.engine import guards, templates
from frontdesk.engine.llm import LLM, Msg
from frontdesk.engine.schemas import Critique, ToolDecision, Understanding
from frontdesk.engine.state import AgentState
from frontdesk.engine.store import add_message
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


@dataclass
class Deps:
    session_factory: Callable[[], Session]
    llm: LLM
    clock: Callable[[], datetime]
    max_steps: int = 4
    max_reflect_retries: int = 1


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

    # ---------------------------------------------------------------- nodes
    def pre_guards(state: AgentState) -> dict:
        text = state["user_text"]
        verdict = guards.pre_check(text)
        s, tx = session()
        with s, tx:
            add_message(s, state["tenant_id"], state["thread_id"], "buyer", text)
        return {
            "messages": [{"role": "user", "content": text}],
            "intent": "other",
            "guard_action": verdict.action,
            "guard_flags": verdict.flags,
            "handoff_reason": verdict.reason,
            "steps": 0,
            "last_decision": {},
            "tool_results": [],
            "critique": [],
            "retries": 0,
            "draft": templates.render(verdict.reply_key, state.get("lang"))
            if verdict.reply_key
            else "",
            "visit_id": None,
            "approval": None,
            "decision": None,
            "status": "ok",
            "reply": "",
        }

    def understand(state: AgentState) -> dict:
        u = deps.llm.structured(
            Understanding,
            "Extract intent, language and slots from the buyer's latest message.",
            _history(state),
        )
        merged = {**state.get("slots", {}), **u.slots.model_dump(exclude_none=True)}
        return {"intent": u.intent, "lang": u.lang, "slots": merged}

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
        specs = [s.schema() for s in LLM_TOOL_SPECS.values()]
        d = deps.llm.structured(
            ToolDecision,
            "Decide the next tool call or finish. Tools: " + json.dumps(specs),
            [*_history(state), _context(state)],
        )
        return {"last_decision": d.model_dump()}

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
                ctx={"thread_id": state["thread_id"], "lead_id": state.get("lead_id")},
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
        draft = deps.llm.text(
            "Write the reply in the buyer's language. Use only facts present in CONTEXT.",
            [*_history(state), _context(state, critique=state.get("critique", []))],
        )
        return {"draft": draft}

    def reflect(state: AgentState) -> dict:
        c = deps.llm.structured(
            Critique,
            "Check the DRAFT against the tool results: every number and claim must be supported.",
            [_context(state, draft=state["draft"])],
        )
        return {
            "critique": [] if c.ok else c.issues,
            "retries": state.get("retries", 0) + (0 if c.ok else 1),
        }

    def after_reflect(state: AgentState) -> str:
        if not state.get("critique"):
            return "post_guards"
        return "compose" if state["retries"] <= deps.max_reflect_retries else "handoff"

    def handoff(state: AgentState) -> dict:
        reason = state.get("handoff_reason") or (
            "guard_failure" if state.get("critique") else "user_request"
        )
        s, tx = session()
        with s, tx:
            raise_handoff(
                s,
                state["tenant_id"],
                state["thread_id"],
                reason,
                f"intent={state.get('intent')}; flags={state.get('guard_flags')}",
                lead_id=state.get("lead_id"),
                now=deps.clock(),
            )
        return {"draft": templates.render("handoff", state.get("lang")), "status": "handoff"}

    def post_guards(state: AgentState) -> dict:
        violations = guards.post_check(state["draft"], state.get("tool_results", []))
        if not violations:
            return {}
        return {
            "guard_flags": state.get("guard_flags", []) + violations,
            "handoff_reason": "guard_failure",
            "draft": templates.render("handoff", state.get("lang")),
            "status": "handoff",
        }

    def send(state: AgentState) -> dict:
        reply = state["draft"]
        if state.get("approval") == "pending" and state.get("status") == "awaiting_approval":
            # First message of an approval flow: tell the buyer it is pending.
            reply = reply or templates.render(
                "pending", state.get("lang"), when=templates.when(None)
            )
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
            "draft": templates.render(key, lang, when=templates.when(slot_start)),
        }

    def after_finalize(state: AgentState) -> str:
        return "post_guards" if state.get("approval") == "decided" else "await_approval"

    def after_pre(state: AgentState) -> str:
        return {"handoff": "handoff", "reply": "post_guards"}.get(
            state.get("guard_action", "pass"), "understand"
        )

    def route(state: AgentState) -> str:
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
        g.add_node(name, fn)

    g.add_edge(START, "pre_guards")
    g.add_conditional_edges("pre_guards", after_pre, ["understand", "handoff", "post_guards"])
    g.add_edge("understand", "capture_lead")
    g.add_conditional_edges("capture_lead", route, ["tool_think", "compose", "handoff"])
    g.add_conditional_edges("tool_think", after_think, ["tool_act", "submit_approval", "compose"])
    g.add_edge("tool_act", "tool_think")
    g.add_edge("submit_approval", "compose")
    g.add_edge("compose", "reflect")
    g.add_conditional_edges("reflect", after_reflect, ["post_guards", "compose", "handoff"])
    g.add_edge("handoff", "post_guards")
    g.add_edge("post_guards", "send")
    g.add_conditional_edges("send", after_send, ["await_approval", END])
    g.add_edge("await_approval", "finalize_visit")
    g.add_conditional_edges("finalize_visit", after_finalize, ["post_guards", "await_approval"])
    return g.compile(checkpointer=checkpointer)
