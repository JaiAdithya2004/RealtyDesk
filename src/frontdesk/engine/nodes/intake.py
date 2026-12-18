"""Reading the buyer's message: safety pre-checks, understanding, and saving the lead."""

from sqlalchemy import select

from frontdesk.db.models import Lead, Tenant
from frontdesk.engine import guards, prompts, templates
from frontdesk.engine import model_context as mc
from frontdesk.engine.deps import LEAD_SLOTS
from frontdesk.engine.llm import LLMError
from frontdesk.engine.memory import recall
from frontdesk.engine.nodes.base import NodeBase
from frontdesk.engine.schemas import Understanding
from frontdesk.engine.state import AgentState
from frontdesk.engine.store import add_message, record_guard_event
from frontdesk.tools import (
    call_tool,
)
from frontdesk.tools.my_visits import ACCOUNT_KEY


class IntakeNodes(NodeBase):
    def pre_guards(self, state: AgentState) -> dict:
        text = state["user_text"]
        verdict = guards.pre_check(text, state.get("sensitive") or [])
        lang = state.get("lang") or guards.detect_lang_hint(text)
        s, tx = self.session()
        with s, tx:
            add_message(
                s,
                state["tenant_id"],
                state["thread_id"],
                "buyer",
                text,
                meta={"account": mc.account(state)} if mc.account(state) else None,
            )
            banned = (
                s.scalar(select(Tenant.banned_claims).where(Tenant.tenant_id == state["tenant_id"]))
                or []
            )
            hidden = s.scalar(
                select(Tenant.hidden_fields).where(Tenant.tenant_id == state["tenant_id"])
            )
            memory = recall(
                s, state["tenant_id"], state["thread_id"], mc.account(state), self.deps.clock()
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

    def understand(self, state: AgentState) -> dict:
        try:
            u = self.deps.llm.structured(
                Understanding, prompts.understand(), mc.history(state, self.deps.history_messages)
            )
        except LLMError:
            flags = state.get("guard_flags", []) + ["llm_error:understand"]
            return {"llm_failed": True, "guard_flags": flags}
        merged = {**state.get("slots", {}), **u.slots.model_dump(exclude_none=True)}
        out: dict = {"intent": u.intent, "lang": u.lang, "slots": merged}
        if u.steering_request:  # second layer behind the deterministic guard
            self.event(state, "protected_steering", "pre", "block", {"layer": "llm"})
            out.update(
                guard_action="reply",
                reply_key="community_refusal",
                draft_trusted=True,
                draft=templates.render("community_refusal", u.lang),
                guard_flags=state.get("guard_flags", []) + ["protected_steering"],
            )
        return out

    def capture_lead(self, state: AgentState) -> dict:
        # A signed-in buyer's details are known already; what they type in chat wins.
        slots = {**(state.get("contact") or {}), **state.get("slots", {})}
        fields = {k: slots[k] for k in LEAD_SLOTS if slots.get(k) is not None}
        if slots.get("locality"):
            fields["locality_pref"] = slots["locality"]
        if not fields:
            return {}
        s, tx = self.session()
        with s, tx:
            res, _ = call_tool(
                "save_lead",
                {**fields, "lang": state.get("lang")},
                db=s,
                tenant_id=state["tenant_id"],
                now=self.deps.clock(),
                ctx={"thread_id": state["thread_id"]},
            )
            if res.ok and mc.account(state):  # lets later chats find this buyer again
                lead = s.get(Lead, res.data.lead_id)
                lead.facts = {**(lead.facts or {}), ACCOUNT_KEY: mc.account(state)}
        out: dict = {"slots": slots}
        if res.ok:
            out["lead_id"] = res.data.lead_id
        else:
            out["tool_results"] = state.get("tool_results", []) + [
                {"tool": "save_lead", "result": res.model_dump(mode="json")}
            ]
        return out

    def after_pre(self, state: AgentState) -> str:
        return {"handoff": "handoff", "reply": "post_guards"}.get(
            state.get("guard_action", "pass"), "understand"
        )

    def route(self, state: AgentState) -> str:
        if state.get("llm_failed"):
            return "handoff"
        if state.get("guard_action") == "reply":  # e.g. steering refusal: fixed reply, no tools
            return "post_guards"
        # Everything else goes to the agent, which decides for itself whether to use a tool.
        return "handoff" if state.get("intent") == "handoff_request" else "tool_think"
