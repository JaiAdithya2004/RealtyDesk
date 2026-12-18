"""The tool loop: the model picks a tool, code runs it."""

from frontdesk.common.timeutil import IST
from frontdesk.common.visibility import hide
from frontdesk.engine import booking_rules, prompts
from frontdesk.engine import model_context as mc
from frontdesk.engine.llm import LLMError
from frontdesk.engine.nodes.base import NodeBase
from frontdesk.engine.schemas import ToolDecision
from frontdesk.engine.state import AgentState
from frontdesk.importer.inventory import top_up_visit_slots
from frontdesk.recommend.events import record_tool_use
from frontdesk.schedule.busy import refresh_before_booking
from frontdesk.tools import (
    call_tool,
)


class ToolNodes(NodeBase):
    def tool_think(self, state: AgentState) -> dict:
        if state.get("steps", 0) >= self.deps.max_steps:
            flags = state.get("guard_flags", []) + ["step_cap_hit"]
            return {
                "last_decision": {"action": "finish", "reason": "step cap"},
                "guard_flags": flags,
            }
        now = self.deps.clock().astimezone(IST).strftime("%A %d %B %Y, %H:%M IST")
        extra = {"now": now}
        hint = mc.slots_hint(state)
        if hint:
            extra["hint"] = hint
        try:
            d = self.deps.llm.structured(
                ToolDecision,
                prompts.decide(),
                [*mc.history(state, self.deps.history_messages), mc.context(state, **extra)],
            )
        except LLMError:
            flags = state.get("guard_flags", []) + ["llm_error:tool_think"]
            return {
                "last_decision": {"action": "finish", "reason": "llm error"},
                "guard_flags": flags,
            }
        return {"last_decision": {**d.model_dump(), "args": d.args}}

    def tool_act(self, state: AgentState) -> dict:
        d = state["last_decision"]
        s, tx = self.session()
        with s, tx:
            if d.get("tool") == "find_slots":
                top_up_visit_slots(s, state["tenant_id"], self.deps.clock())
            if d.get("tool") in ("find_slots", "hold_visit", "reschedule_visit"):
                refresh_before_booking(s, state["tenant_id"], self.deps.clock())
            chosen = booking_rules.slot_not_chosen(state, d, s)
            res, dropped = chosen or call_tool(
                d.get("tool") or "",
                d.get("args") or {},
                db=s,
                tenant_id=state["tenant_id"],
                now=self.deps.clock(),
                ctx={
                    "thread_id": state["thread_id"],
                    "lead_id": state.get("lead_id"),
                    "account": mc.account(state),
                    "embedder": self.deps.embedder,
                    "reranker": self.deps.reranker,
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
            self.event(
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

    def after_think(self, state: AgentState) -> str:
        d = state.get("last_decision", {})
        if d.get("action") == "call":
            return "tool_act"
        if state.get("approval") == "to_submit":
            return "submit_approval"
        return "confirm_cancel" if state.get("cancelled") else "compose"
