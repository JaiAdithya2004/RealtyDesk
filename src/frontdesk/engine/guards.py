"""Guard hooks. Day 3 ships the seams with no rules; Day 4 fills them in.

pre_check runs on the buyer's text BEFORE any model call.
post_check runs on the drafted reply AFTER the model, before sending.
"""

from dataclasses import dataclass, field


@dataclass
class GuardVerdict:
    action: str = "pass"  # pass | handoff | reply
    flags: list[str] = field(default_factory=list)
    reason: str | None = None  # HandoffReason value when action == "handoff"
    reply_key: str | None = None  # template key when action == "reply"


def pre_check(text: str) -> GuardVerdict:
    return GuardVerdict()


def post_check(draft: str, tool_results: list[dict]) -> list[str]:
    """Return a list of violation names (empty = clean)."""
    return []
