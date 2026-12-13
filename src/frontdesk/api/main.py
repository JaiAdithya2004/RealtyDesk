"""Production wiring. Run with:

uvicorn --factory frontdesk.api.main:create_default_app --host 0.0.0.0 --port 8000
"""

import logging
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.common.logs import setup_logging
from frontdesk.config import get_settings
from frontdesk.db.session import make_engine
from frontdesk.engine.anthropic_llm import make_llm
from frontdesk.engine.checkpointer import make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.service import Engine
from frontdesk.observability import TracedLLM, make_tracer
from frontdesk.rag.embeddings import get_embedder
from frontdesk.rag.rerank import FastEmbedReranker
from frontdesk.spend import SpendMeter

log = logging.getLogger("frontdesk.api")


def create_default_app():
    cfg = get_settings()
    setup_logging(json_logs=cfg.environment != "dev")
    tracer = make_tracer(cfg)
    db = make_engine()
    embedder = reranker = None
    if cfg.rag_enabled:
        try:
            embedder = get_embedder(cfg)
            if cfg.embedding_provider == "local":  # load the model now, not on the first request
                embedder.embed_query("warm up")
        except Exception:
            log.warning(
                "embedding model unavailable; knowledge search is keyword-only", exc_info=True
            )
            embedder = None
        if cfg.rag_rerank and embedder is not None:
            reranker = FastEmbedReranker()
    meter = SpendMeter(lambda: Session(db), cfg.llm_daily_budget_usd, cfg.llm_total_budget_usd)
    deps = Deps(
        session_factory=lambda: Session(db),
        llm=TracedLLM(make_llm(cfg, meter), tracer),
        clock=lambda: datetime.now(UTC),
        tracer=tracer,
        embedder=embedder,
        reranker=reranker,
        auto_confirm_visits=cfg.auto_confirm_visits,
        max_steps=cfg.agent_max_steps,
        history_messages=cfg.agent_history_messages,
        max_upcoming_visits=cfg.agent_max_upcoming_visits,
        review=cfg.agent_review,
    )
    return create_app(
        Engine(deps, make_checkpointer(cfg.database_url, max_size=8)), cfg, tracer=tracer
    )
