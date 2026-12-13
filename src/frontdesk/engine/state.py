import operator
from typing import Annotated, TypedDict


class AgentState(TypedDict, total=False):
    # identity (set once per turn by the engine)
    tenant_id: str
    thread_id: str
    user_text: str
    sensitive: list[str]  # kinds of data redacted from the buyer's message
    contact: dict  # name/phone/email of a signed-in buyer, else empty
    # conversation (persists across turns)
    messages: Annotated[list[dict], operator.add]
    slots: dict
    lang: str
    lead_id: int | None
    offered_slots: list[int]  # visit times shown to the buyer, so a later reply can pick one
    # per-turn working state (reset in pre_guards)
    offered_before: list[int]  # the times that had been shown before this message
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
    replaces_visit_id: int | None  # the buyer is moving this visit to the held one
    cancelled: dict | None  # a visit the buyer cancelled this turn
    memory: dict  # what a signed-in buyer said in earlier chats
    approval: str | None  # None | to_submit | pending | decided
    decision: dict | None
    status: str  # ok | awaiting_approval | handoff
    reply: str
    reply_key: str | None  # fixed template to use for this turn's reply
    draft_trusted: bool  # True for fixed templates (exempt from post checks)
    llm_failed: bool
    banned_claims: list[str]
    hidden_fields: list[str]  # details this company does not show buyers
