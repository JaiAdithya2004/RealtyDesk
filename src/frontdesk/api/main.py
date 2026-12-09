"""Production wiring. Run with:

uvicorn --factory frontdesk.api.main:create_default_app --host 0.0.0.0 --port 8000
"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.config import get_settings
from frontdesk.db.session import make_engine
from frontdesk.engine.anthropic_llm import make_llm
from frontdesk.engine.checkpointer import make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.service import Engine
from frontdesk.observability import TracedLLM, make_tracer


def create_default_app():
    cfg = get_settings()
    tracer = make_tracer(cfg)
    db = make_engine()
    deps = Deps(
        session_factory=lambda: Session(db),
        llm=TracedLLM(make_llm(cfg), tracer),
        clock=lambda: datetime.now(UTC),
        tracer=tracer,
    )
    return create_app(
        Engine(deps, make_checkpointer(cfg.database_url, max_size=8)), cfg, tracer=tracer
    )
