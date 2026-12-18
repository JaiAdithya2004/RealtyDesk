"""Shared plumbing for the graph nodes: database sessions, guard events and handoffs."""

from frontdesk.engine.deps import Deps
from frontdesk.engine.state import AgentState
from frontdesk.engine.store import record_guard_event
from frontdesk.tools import raise_handoff


class NodeBase:
    def __init__(self, deps: Deps) -> None:
        self.deps = deps

    def session(self):
        s = self.deps.session_factory()
        return s, s.begin()

    def event(
        self, state: AgentState, guard: str, stage: str, action: str, detail: dict | None = None
    ):
        s, tx = self.session()
        with s, tx:
            record_guard_event(
                s, state["tenant_id"], state["thread_id"], guard, stage, action, detail
            )

    def raise_(self, state: AgentState, reason: str, summary: str) -> None:
        s, tx = self.session()
        with s, tx:
            raise_handoff(
                s, state["tenant_id"], state["thread_id"], reason, summary,
                lead_id=state.get("lead_id"), now=self.deps.clock(),
            )  # fmt: skip
