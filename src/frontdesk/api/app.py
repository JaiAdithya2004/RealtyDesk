"""HTTP API entry point: builds the FastAPI app and mounts every route module.

Handlers are sync `def`: FastAPI runs them in its threadpool, which is what the
synchronous LangGraph engine and SQLAlchemy sessions want.
"""

from fastapi import FastAPI

from frontdesk.api.background import make_lifespan
from frontdesk.api.buyers import register_buyer_routes
from frontdesk.api.calendar_routes import register_calendar_routes
from frontdesk.api.chat_routes import register_chat_routes
from frontdesk.api.company_routes import register_company_routes
from frontdesk.api.context import ApiContext
from frontdesk.api.data_routes import register_data_routes
from frontdesk.api.errors import install_error_handlers, install_middleware
from frontdesk.api.export_routes import register_export_routes
from frontdesk.api.followup_routes import register_followup_routes
from frontdesk.api.integration_routes import register_integration_routes
from frontdesk.api.outcome_routes import register_outcome_routes
from frontdesk.api.privacy_routes import register_privacy_routes
from frontdesk.api.ratelimit import RateLimiter, SlidingWindowLimiter
from frontdesk.api.staff_accounts import register_staff_account_routes
from frontdesk.api.staff_routes import register_staff_routes
from frontdesk.api.visit_routes import register_visit_routes
from frontdesk.config import Settings, get_settings
from frontdesk.engine.service import Engine
from frontdesk.notifications import integrations as ig
from frontdesk.notifications.notify import Notifier, get_notifier
from frontdesk.observability import NoopTracer


def create_app(
    engine: Engine,
    settings: Settings | None = None,
    limiter: RateLimiter | None = None,
    tracer=None,
    notifier: Notifier | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    factory = engine.deps.session_factory

    def own_mailbox(tenant_id: str):
        with factory() as s:
            return ig.active_connection(s, tenant_id, "gmail")

    api = ApiContext(
        engine,
        cfg,
        limiter or SlidingWindowLimiter(),
        tracer or engine.deps.tracer or NoopTracer(),
        notifier or get_notifier(cfg, own_mailbox),
    )

    prod = cfg.environment != "dev"
    app = FastAPI(
        title="RealtyDesk",
        version="0.5.0",
        lifespan=make_lifespan(api),
        docs_url=None if prod else "/docs",
        redoc_url=None,
        openapi_url=None if prod else "/openapi.json",
    )
    install_middleware(app)
    install_error_handlers(app)

    register_chat_routes(app, api)
    register_staff_routes(app, api)
    register_data_routes(app, engine, api.buyer, api.staff, api.db)
    register_company_routes(app, engine, api.staff, api.db)
    register_visit_routes(app, engine, api.staff, api.db)
    register_followup_routes(app, engine, api.staff, api.db, api.notifier, cfg)
    register_export_routes(app, api.staff, api.db)
    register_calendar_routes(app, engine, api.staff, api.db, cfg)
    register_integration_routes(app, engine, api.staff, api.db, cfg)
    register_buyer_routes(app, engine, api.db, api.throttle, api.client_ip, cfg)
    register_staff_account_routes(
        app, engine, api.db, api.throttle, api.client_ip, cfg, api.staff, api.notifier
    )
    register_privacy_routes(
        app, engine, api.staff, api.db, api.buyer, api.throttle, api.client_ip, cfg
    )
    register_outcome_routes(app, engine, api.staff, api.db, cfg)
    return app
