from frontdesk.tools._common import ToolResult
from frontdesk.tools.leads import raise_handoff, save_lead, stop_followups
from frontdesk.tools.my_visits import cancel_visit, list_my_visits, reschedule_visit
from frontdesk.tools.privacy import request_data_deletion
from frontdesk.tools.projects import get_project_details
from frontdesk.tools.recommend import recommend_units
from frontdesk.tools.registry import LLM_TOOL_SPECS, call_tool
from frontdesk.tools.units import get_unit_fact, search_units
from frontdesk.tools.visits import (
    confirm_visit,
    find_slots,
    hold_visit,
    reject_visit,
    release_expired_holds,
    submit_for_approval,
)

# What the LLM may call. confirm_visit/reject_visit/submit_for_approval are
# deliberately absent: only the graph's approval nodes may call them.
LLM_TOOLS = {name: spec.fn for name, spec in LLM_TOOL_SPECS.items()}

__all__ = [
    "LLM_TOOLS", "LLM_TOOL_SPECS", "call_tool", "ToolResult", "confirm_visit", "find_slots", "get_project_details", "get_unit_fact", "hold_visit",
    "raise_handoff", "recommend_units", "reject_visit", "release_expired_holds", "save_lead", "search_units",
    "stop_followups", "request_data_deletion", "submit_for_approval", "cancel_visit", "list_my_visits", "reschedule_visit",
]  # fmt: skip
