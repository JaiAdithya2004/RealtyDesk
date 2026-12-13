import json
from typing import Literal

from pydantic import BaseModel, Field, model_validator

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
    # True when the buyer asks to select or avoid homes/neighbourhoods by religion, caste,
    # community, ethnicity or nationality. Second layer behind the deterministic guard.
    steering_request: bool = False


class ToolDecision(BaseModel):
    """`args` travels as a JSON string: free-form objects are not allowed in strict
    structured outputs. Code may still construct it with `args={...}`."""

    action: Literal["call", "finish"]
    tool: str | None = None
    args_json: str = "{}"
    reason: str = ""

    @model_validator(mode="before")
    @classmethod
    def _accept_args(cls, v):
        if isinstance(v, dict) and "args" in v:
            v = dict(v)
            v["args_json"] = json.dumps(v.pop("args"))
        return v

    @property
    def args(self) -> dict:
        try:
            parsed = json.loads(self.args_json or "{}")
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}


class Critique(BaseModel):
    # `issues` comes first on purpose: the model decides what is wrong, then `ok` follows from it.
    issues: list[str] = Field(
        default_factory=list,
        description="Real violations only, one sentence each. Empty if there are none.",
    )
    ok: bool = Field(description="false only if issues lists at least one real violation")
