"""The system prompts. Their text lives in ``frontdesk/prompts/*.md``; edit it there.

Rules the model must follow are ALSO enforced in code (guards.py), so softening a
prompt cannot switch a safety rule off.

Nothing that changes between requests (time, names, chat) goes in these: they are
sent first and cached by the API, which only works if they stay identical.
"""

from frontdesk.prompt_files import read
from frontdesk.tools import LLM_TOOL_SPECS


def understand() -> str:
    return read("understand.md")


def decide() -> str:
    tools = "\n".join(spec.signature() for spec in LLM_TOOL_SPECS.values())
    return read("decide.md").replace("{tools}", tools)


def outcome() -> str:
    return read("outcome.md")


def followup(tools: str) -> str:
    return read("followup.md").replace("{tools}", tools)


def reply() -> str:
    return read("reply.md")


def review() -> str:
    return read("review.md")
