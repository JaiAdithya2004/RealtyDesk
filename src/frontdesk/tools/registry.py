"""Tool registry: the single description of what the LLM may call.

Each spec has an argument model containing ONLY what the model may choose.
`tenant_id`, the DB session, the clock, `thread_id` and `lead_id` are injected
by the engine and can never be set by the model, so a prompt-injected model
cannot reach another tenant's data or act on another lead. The same specs will
back the MCP server (tool discovery = `args_model.model_json_schema()`).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from frontdesk.tools._common import ToolResult, failure
from frontdesk.tools.knowledge import search_knowledge_base
from frontdesk.tools.leads import raise_handoff, save_lead, stop_followups
from frontdesk.tools.my_visits import cancel_visit, list_my_visits, reschedule_visit
from frontdesk.tools.privacy import request_data_deletion
from frontdesk.tools.projects import get_project_details
from frontdesk.tools.recommend import recommend_units
from frontdesk.tools.units import get_unit_fact, search_units
from frontdesk.tools.visits import find_slots, hold_visit


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchUnitsArgs(_Args):
    city: str | None = None
    locality: str | None = None
    project_name: str | None = None
    bhk: int | None = Field(None, ge=1, le=6)
    min_price_inr: int | None = Field(None, gt=0)
    max_price_inr: int | None = Field(None, gt=0)
    limit: int = Field(5, ge=1, le=10)


class GetUnitFactArgs(_Args):
    unit_id: int
    field: str


class FindSlotsArgs(_Args):
    project_id: int | None = None
    project_name: str | None = None
    from_date: date | None = None
    days: int = Field(7, ge=1, le=30)
    limit: int = Field(6, ge=1, le=12)


class HoldVisitArgs(_Args):
    slot_id: int
    unit_id: int | None = None


class ListMyVisitsArgs(_Args):
    pass


class CancelVisitArgs(_Args):
    visit_id: int


class RescheduleVisitArgs(_Args):
    visit_id: int
    slot_id: int


class SaveLeadArgs(_Args):
    name: str | None = None
    phone: str | None = None
    email: str | None = None
    lang: str | None = None
    budget_min_inr: int | None = None
    budget_max_inr: int | None = None
    bhk: int | None = None
    locality_pref: str | None = None
    timeline: str | None = None


class RecommendUnitsArgs(_Args):
    budget_min_inr: int | None = Field(None, gt=0)
    budget_max_inr: int | None = Field(None, gt=0)
    bhk: int | None = Field(None, ge=1, le=6)
    locality: str | None = None
    min_sqft: int | None = Field(None, gt=0)
    possession_by: date | None = None
    limit: int = Field(5, ge=1, le=10)


class GetProjectDetailsArgs(_Args):
    project_id: int | None = None
    project_name: str | None = None


class SearchKnowledgeArgs(_Args):
    query: str = Field(min_length=2, max_length=300)
    project_name: str | None = None
    limit: int = Field(4, ge=1, le=6)


class StopFollowupsArgs(_Args):
    pass


class RequestDeletionArgs(_Args):
    pass


class RaiseHandoffArgs(_Args):
    reason: str
    summary: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: Callable[..., ToolResult]
    ctx_params: tuple[str, ...] = ()  # engine-injected keys (thread_id, lead_id)

    def signature(self) -> str:
        """One line for the prompt: a fraction of the size of the JSON schema."""
        schema = self.args_model.model_json_schema()
        required = set(schema.get("required", []))
        args = []
        for name, prop in schema.get("properties", {}).items():
            kind = next((o for o in prop.get("anyOf", [prop]) if o.get("type") != "null"), prop)
            label = {"integer": "int", "string": "str"}.get(kind.get("type"), kind.get("type"))
            if kind.get("format") == "date":
                label = "YYYY-MM-DD"
            low, high = kind.get("minimum"), kind.get("maximum")
            if low is not None and high is not None:
                label += f" {low}-{high}"
            args.append(f"{name}{'' if name in required else '?'}:{label}")
        return f"- {self.name}({', '.join(args)}): {self.description}"

    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.args_model.model_json_schema(),
        }


LLM_TOOL_SPECS: dict[str, ToolSpec] = {
    s.name: s
    for s in (
        ToolSpec(
            "search_units",
            "Search available units by city, locality, project, BHK and budget (INR).",
            SearchUnitsArgs,
            search_units,
        ),
        ToolSpec(
            "get_unit_fact",
            "Get one fact (price_inr, status, carpet_sqft, floor, facing, rera_id, "
            "possession_date, ...) about a unit, with its as-of time.",
            GetUnitFactArgs,
            get_unit_fact,
        ),
        ToolSpec(
            "recommend_units",
            "Suggest available units for what the buyer stated (budget, BHK, locality, size, "
            "possession), best suggestion first. Returns match % and data-derived reasons. Use "
            "when the buyer asks what you would suggest; use search_units for exact filters.",
            RecommendUnitsArgs,
            recommend_units,
            ctx_params=("thread_id",),
        ),
        ToolSpec(
            "get_project_details",
            "Facts about one project (city, locality, RERA registration number or 'not on "
            "file', possession date) and the configurations currently available with their "
            "price ranges. Use project_id or project_name.",
            GetProjectDetailsArgs,
            get_project_details,
        ),
        ToolSpec(
            "find_slots",
            "List free site-visit slots for a project.",
            FindSlotsArgs,
            find_slots,
        ),
        ToolSpec(
            "hold_visit",
            "Tentatively hold a visit slot for the current lead. Staff must still approve.",
            HoldVisitArgs,
            hold_visit,
            ctx_params=("lead_id",),
        ),
        ToolSpec(
            "list_my_visits",
            "The buyer's own upcoming booked visits, with their visit_id.",
            ListMyVisitsArgs,
            list_my_visits,
            ctx_params=("thread_id", "account"),
        ),
        ToolSpec(
            "cancel_visit",
            "Cancel one of the buyer's own visits (visit_id from list_my_visits).",
            CancelVisitArgs,
            cancel_visit,
            ctx_params=("thread_id", "account"),
        ),
        ToolSpec(
            "reschedule_visit",
            "Move one of the buyer's visits (visit_id from list_my_visits) to a new time "
            "(slot_id from find_slots). The old time is kept until the new one is confirmed.",
            RescheduleVisitArgs,
            reschedule_visit,
            ctx_params=("thread_id", "account", "lead_id"),
        ),
        ToolSpec(
            "search_knowledge_base",
            "Search brochures, FAQs and process guides (amenities, parking, pets, possession, "
            "loans, RERA, visit policy). Returns cited passages. Prices are masked: use "
            "search_units for prices. answerable=false means nothing relevant was found.",
            SearchKnowledgeArgs,
            search_knowledge_base,
            ctx_params=("embedder", "reranker"),
        ),
        ToolSpec(
            "save_lead",
            "Save the buyer's contact details and requirements.",
            SaveLeadArgs,
            save_lead,
            ctx_params=("thread_id",),
        ),
        ToolSpec(
            "stop_followups",
            "The buyer asked not to be contacted again (no more messages or follow-ups). "
            "Only when they clearly ask.",
            StopFollowupsArgs,
            stop_followups,
            ctx_params=("thread_id", "lead_id"),
        ),
        ToolSpec(
            "request_data_deletion",
            "The buyer clearly asks for their data to be deleted or to be forgotten. "
            "Starts the deletion; it is finished within the days given and can be cancelled.",
            RequestDeletionArgs,
            request_data_deletion,
            ctx_params=("thread_id",),
        ),
        ToolSpec(
            "raise_handoff",
            "Escalate to a human team member.",
            RaiseHandoffArgs,
            raise_handoff,
            ctx_params=("thread_id", "lead_id"),
        ),
    )
}


def call_tool(
    name: str,
    raw_args: dict[str, Any],
    *,
    db: Session,
    tenant_id: str,
    now: datetime,
    ctx: dict[str, Any],
) -> tuple[ToolResult, list[str]]:
    """Validate model-supplied args, inject trusted context, run the tool.

    Returns (result, dropped) where `dropped` lists model-supplied args that
    tried to set an injected parameter (a prompt-injection signal)."""
    spec = LLM_TOOL_SPECS.get(name)
    if spec is None:
        return failure("unknown_tool", f"No such tool: {name!r}"), []

    protected = {
        "tenant_id", "db", "now", "thread_id", "lead_id", "account", "embedder", "reranker",
    }  # fmt: skip
    dropped = sorted(protected & set(raw_args))
    clean = {k: v for k, v in raw_args.items() if k not in protected}
    try:
        args = spec.args_model(**clean)
    except ValidationError as e:
        return failure("invalid_arguments", str(e.errors(include_url=False)[:3])), dropped

    injected = {k: ctx.get(k) for k in spec.ctx_params}
    if name in ("hold_visit", "reschedule_visit") and injected.get("lead_id") is None:
        return failure("lead_required", "Collect the buyer's name and phone first"), dropped
    result = spec.fn(
        db=db, tenant_id=tenant_id, now=now, **injected, **args.model_dump(exclude_none=True)
    )
    return result, dropped
