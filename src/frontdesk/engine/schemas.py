from typing import Literal

from pydantic import BaseModel, Field

Intent = Literal[
    "greeting",
    "search_units",
    "unit_question",
    "schedule_visit",
    "knowledge_question",
    "handoff_request",
    "smalltalk",
    "other",
]


class Slots(BaseModel):
    """Everything the buyer has told us. Money is always integer INR."""

    city: str | None = None
    locality: str | None = None
    project_name: str | None = None
    bhk: int | None = Field(None, ge=1, le=6)
    budget_min_inr: int | None = Field(None, gt=0)
    budget_max_inr: int | None = Field(None, gt=0)
    name: str | None = None
    phone: str | None = None
    email: str | None = None
    timeline: str | None = None
    unit_id: int | None = None
    slot_id: int | None = None


class Understanding(BaseModel):
    intent: Intent
    lang: Literal["en", "hinglish", "hi-deva"] = "en"
    slots: Slots = Field(default_factory=Slots)


class ToolDecision(BaseModel):
    action: Literal["call", "finish"]
    tool: str | None = None
    args: dict = Field(default_factory=dict)
    reason: str = ""


class Critique(BaseModel):
    ok: bool
    issues: list[str] = Field(default_factory=list)
