"""What the agent graph needs from the outside world, and a few shared limits."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from frontdesk.engine.llm import LLM
from frontdesk.engine.progress import Progress
from frontdesk.observability import NoopTracer, Tracer

MOVED_NOTE = "moved by buyer"
AUTO_APPROVER = "auto"
MAX_UPCOMING_VISITS = 3  # per buyer, so one chat cannot fill a company's calendar
LEAD_SLOTS = ("name", "phone", "email", "budget_min_inr", "budget_max_inr", "bhk", "timeline")


@dataclass
class Deps:
    session_factory: Callable[[], Session]
    llm: LLM
    clock: Callable[[], datetime]
    max_steps: int = 4
    max_reflect_retries: int = 1
    tracer: Tracer = field(default_factory=NoopTracer)
    embedder: Any = None  # None -> knowledge search runs keyword-only
    reranker: Any = None
    # True: a free time on the calendar is booked at once. False: staff approve first.
    auto_confirm_visits: bool = False
    history_messages: int = 8  # how much of the chat the model is shown
    max_upcoming_visits: int = MAX_UPCOMING_VISITS
    # "always": every drafted reply gets a second model call to check it.
    # "smart": skip it for replies with no looked-up facts or numbers (greetings, thanks).
    review: str = "always"
    progress: Progress = field(default_factory=Progress)  # what step each chat is on
