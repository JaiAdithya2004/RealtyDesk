from frontdesk.tools._common import ToolResult
from frontdesk.tools.leads import raise_handoff, save_lead
from frontdesk.tools.units import get_unit_fact, search_units
from frontdesk.tools.visits import (
    confirm_visit,
    find_slots,
    hold_visit,
    reject_visit,
    release_expired_holds,
    submit_for_approval,
)

# What the LLM may call. confirm_visit/reject_visit are deliberately absent:
# only the graph's post-approval node may call them.
LLM_TOOLS = {
    f.__name__: f
    for f in (search_units, get_unit_fact, find_slots, hold_visit, raise_handoff, save_lead)
}

__all__ = [
    "LLM_TOOLS", "ToolResult", "confirm_visit", "find_slots", "get_unit_fact", "hold_visit",
    "raise_handoff", "reject_visit", "release_expired_holds", "save_lead", "search_units",
    "submit_for_approval",
]  # fmt: skip
