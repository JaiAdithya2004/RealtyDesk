"""Writing the reply: compose, review, hand off to a person, post-checks and send."""

from langgraph.graph import END

from frontdesk.engine import guards, prompts, templates
from frontdesk.engine import model_context as mc
from frontdesk.engine.llm import LLMError
from frontdesk.engine.nodes.base import NodeBase
from frontdesk.engine.schemas import Critique
from frontdesk.engine.state import AgentState
from frontdesk.engine.store import add_message, record_guard_event

# Which violation maps to which handoff reason and fixed reply.
_BLOCK_REPLY = {
    "payment_solicitation": ("payment", "payment_refusal"),
    "protected_steering": ("community_steering", "community_refusal"),
}


class ReplyNodes(NodeBase):
    def compose(self, state: AgentState) -> dict:
        try:
            draft = self.deps.llm.text(
                prompts.reply(),
                [
                    *mc.history(state, self.deps.history_messages),
                    mc.context(state, critique=state.get("critique", [])),
                ],
            )
        except LLMError:
            flags = state.get("guard_flags", []) + ["llm_error:compose"]
            return {"llm_failed": True, "guard_flags": flags}
        return {"draft": draft, "draft_trusted": False}

    def after_compose(self, state: AgentState) -> str:
        if state.get("llm_failed"):
            return "handoff"
        # The code checks in post_guards run on every reply either way.
        small_talk = not (
            state.get("tool_results")
            or state.get("memory")
            or any(c.isdigit() for c in state["draft"])
        )
        return "post_guards" if self.deps.review == "smart" and small_talk else "reflect"

    def reflect(self, state: AgentState) -> dict:
        try:
            c = self.deps.llm.structured(
                Critique, prompts.review(), [mc.context(state, draft=state["draft"])]
            )
        except LLMError:  # fail closed: an unreviewed draft is never sent
            flags = state.get("guard_flags", []) + ["llm_error:reflect"]
            return {"llm_failed": True, "guard_flags": flags}
        return {
            "critique": [] if c.ok else c.issues,
            "retries": state.get("retries", 0) + (0 if c.ok else 1),
        }

    def after_reflect(self, state: AgentState) -> str:
        if state.get("llm_failed"):
            return "handoff"
        if not state.get("critique"):
            return "post_guards"
        return "compose" if state["retries"] <= self.deps.max_reflect_retries else "handoff"

    def handoff(self, state: AgentState) -> dict:
        if state.get("llm_failed"):
            reason = "guard_failure"
        else:
            reason = state.get("handoff_reason") or (
                "guard_failure" if state.get("critique") else "user_request"
            )
        self.raise_(
            state, reason, f"intent={state.get('intent')}; flags={state.get('guard_flags')}"
        )
        key = state.get("reply_key") or "handoff"
        return {
            "draft": templates.render(key, state.get("lang")),
            "draft_trusted": True,
            "status": "handoff",
        }

    def post_guards(self, state: AgentState) -> dict:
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
        s, tx = self.session()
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
            self.raise_(state, reason, "blocked: " + ", ".join(v.name for v in blocks))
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

    def send(self, state: AgentState) -> dict:
        reply = state["draft"]
        s, tx = self.session()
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

    def after_send(self, state: AgentState) -> str:
        return "await_approval" if state.get("approval") == "pending" else END
