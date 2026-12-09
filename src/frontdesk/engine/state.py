import operator
from typing import Annotated, TypedDict


class AgentState(TypedDict, total=False):
    # identity (set once per turn by the engine)
    tenant_id: str
    thread_id: str
    user_text: str
    # conversation (persists across turns)
    messages: Annotated[list[dict], operator.add]
    slots: dict
    lang: str
    lead_id: int | None
    # per-turn working state (reset in pre_guards)
    intent: str
    guard_action: str  # pass | handoff | reply
    guard_flags: list[str]
    steps: int
    last_decision: dict
    tool_results: list[dict]
    critique: list[str]
    retries: int
    draft: str
    handoff_reason: str | None
    visit_id: int | None
    approval: str | None  # None | to_submit | pending | decided
    decision: dict | None
    status: str  # ok | awaiting_approval | handoff
    reply: str
