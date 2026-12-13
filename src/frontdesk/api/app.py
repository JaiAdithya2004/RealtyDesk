"""HTTP API.

    Buyer (X-Site-Key)                    Staff (Bearer token)
    POST /v1/chat                         GET  /v1/staff/me
    GET  /v1/chat/{conv_id}/messages      GET  /v1/staff/leads            ?status=
                                          GET  /v1/staff/leads/{id}
    Ops                                   GET  /v1/staff/leads/{id}/messages
    GET  /healthz   GET /readyz           POST /v1/staff/leads/{id}/brief
                                          GET  /v1/staff/handoffs         ?status=
                                          POST /v1/staff/handoffs/{id}/resolve
                                          GET  /v1/staff/approvals
                                          POST /v1/staff/approvals/{visit_id}
                                          GET  /v1/staff/guard-events

Handlers are sync `def`: FastAPI runs them in its threadpool, which is what the
synchronous LangGraph engine and SQLAlchemy sessions want.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import BackgroundTasks, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from frontdesk.api.auth import (
    ApiError,
    BuyerCtx,
    StaffCtx,
    authenticate_buyer,
    authenticate_staff,
)
from frontdesk.api.buyers import find_account, register_buyer_routes
from frontdesk.api.calendar_routes import register_calendar_routes
from frontdesk.api.company_routes import register_company_routes
from frontdesk.api.data_routes import register_data_routes
from frontdesk.api.directory import list_companies
from frontdesk.api.export_routes import register_export_routes
from frontdesk.api.followup_routes import register_followup_routes
from frontdesk.api.integration_routes import register_integration_routes
from frontdesk.api.outcome_routes import register_outcome_routes
from frontdesk.api.privacy_routes import enforce as privacy_enforce
from frontdesk.api.privacy_routes import register_privacy_routes
from frontdesk.api.ratelimit import RateLimiter, SlidingWindowLimiter
from frontdesk.api.staff_accounts import register_staff_account_routes
from frontdesk.api.visit_routes import register_visit_routes
from frontdesk.config import Settings, get_settings
from frontdesk.db.models import (
    DeletionRequest,
    GuardEvent,
    Handoff,
    Lead,
    Message,
    Project,
    Slot,
    Visit,
)
from frontdesk.engine.brief import build_brief, latest_brief
from frontdesk.engine.service import Engine
from frontdesk.followups.runner import run_cycle
from frontdesk.notifications import integrations as ig
from frontdesk.notifications.notify import Notifier, get_notifier, messages_for, waiting_on_staff
from frontdesk.notifications.reminders import send_due_reminders
from frontdesk.observability import NoopTracer
from frontdesk.outcomes.watcher import run_cycle as outcome_cycle
from frontdesk.privacy.erase import run_due as erase_due
from frontdesk.schedule.busy import run_cycle as calendar_cycle
from frontdesk.scoring import band

log = logging.getLogger("frontdesk.api")
BUYER_VISIBLE_ROLES = ("buyer", "agent", "staff")


# --------------------------------------------------------------- request models
class ChatIn(BaseModel):
    conv_id: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    message: str = Field(min_length=1)


class DecisionIn(BaseModel):
    approved: bool
    note: str | None = Field(None, max_length=500)


# --------------------------------------------------------------------- helpers
def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _err(status: int, code: str, message: str, rid: str | None, headers: dict | None = None):
    body = {"error": {"code": code, "message": message, "request_id": rid}}
    return JSONResponse(body, status_code=status, headers=headers)


def create_app(
    engine: Engine,
    settings: Settings | None = None,
    limiter: RateLimiter | None = None,
    tracer=None,
    notifier: Notifier | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    limiter = limiter or SlidingWindowLimiter()
    tracer = tracer or engine.deps.tracer or NoopTracer()
    factory = engine.deps.session_factory

    def own_mailbox(tenant_id: str):
        with factory() as s:
            return ig.active_connection(s, tenant_id, "gmail")

    notifier = notifier or get_notifier(cfg, own_mailbox)
    calendar_api = ig.Composio(cfg.composio_api_key) if cfg.composio_api_key else None
    prod = cfg.environment != "dev"

    async def remind_loop():
        while True:
            await asyncio.sleep(cfg.reminder_check_seconds)
            try:
                await asyncio.to_thread(
                    send_due_reminders, factory, notifier, cfg, engine.deps.clock()
                )
            except Exception:  # a bad check must never stop the next one
                log.warning("reminder check failed", exc_info=True)

    async def followup_loop():
        while True:
            await asyncio.sleep(cfg.followup_check_seconds)
            try:
                stats = await asyncio.to_thread(
                    run_cycle, engine.deps, notifier, cfg, engine.deps.clock()
                )
                if stats:
                    log.info("follow-up check: %s", dict(stats))
            except Exception:
                log.warning("follow-up check failed", exc_info=True)

    async def outcome_loop():
        while True:
            await asyncio.sleep(cfg.outcome_check_seconds)
            try:
                stats = await asyncio.to_thread(
                    outcome_cycle, engine.deps, cfg, engine.deps.clock()
                )
                if stats:
                    log.info("outcome check: %s", dict(stats))
            except Exception:
                log.warning("outcome check failed", exc_info=True)

    async def privacy_loop():
        while True:
            try:
                done = await asyncio.to_thread(
                    erase_due, factory, engine.checkpointer, engine.deps.clock()
                )
                if done:
                    log.info("erased %s data deletion request(s) that were due", done)
            except Exception:
                log.warning("deletion check failed", exc_info=True)
            await asyncio.sleep(cfg.privacy_check_seconds)

    async def calendar_loop():
        while True:
            await asyncio.sleep(cfg.calendar_check_seconds)
            try:
                await asyncio.to_thread(calendar_cycle, factory, engine.deps.clock())
            except Exception:
                log.warning("calendar check failed", exc_info=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        loops = []
        if cfg.calendar_enabled:
            loops.append(asyncio.create_task(calendar_loop()))
        if cfg.outcomes_enabled:
            loops.append(asyncio.create_task(outcome_loop()))
        loops.append(asyncio.create_task(privacy_loop()))  # a promise to buyers: never optional
        if notifier.enabled and cfg.reminders_enabled:
            loops.append(asyncio.create_task(remind_loop()))
        if cfg.followups_enabled:
            loops.append(asyncio.create_task(followup_loop()))
        yield
        for task in loops:
            task.cancel()
        tracer.flush()

    app = FastAPI(
        title="Real-estate front desk",
        version="0.5.0",
        lifespan=lifespan,
        docs_url=None if prod else "/docs",
        redoc_url=None,
        openapi_url=None if prod else "/openapi.json",
    )
    # Origins are enforced per tenant in `authenticate_buyer`; CORS here only lets the
    # browser read the response. No cookies are used anywhere, so there is no CSRF surface.
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=".*",
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "X-Site-Key",
            "X-Company",
            "X-Buyer-Token",
            "Authorization",
            "X-Request-ID",
        ],
        expose_headers=["X-Request-ID", "Retry-After"],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:16]
        request.state.rid = rid
        started = time.perf_counter()
        resp = await call_next(request)
        # The route template, never the raw path: paths carry conversation ids.
        route = getattr(request.scope.get("route"), "path", "unmatched")
        if route not in ("/healthz", "/readyz"):
            log.info(
                "request",
                extra={
                    "rid": rid,
                    "method": request.method,
                    "route": route,
                    "status": resp.status_code,
                    "ms": round((time.perf_counter() - started) * 1000),
                },
            )
        resp.headers["X-Request-ID"] = rid
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ------------------------------------------------------------ error shapes
    def rid_of(request: Request) -> str | None:
        return getattr(request.state, "rid", None)

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, e: ApiError):
        return _err(e.status, e.code, e.message, rid_of(request), e.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, e: RequestValidationError):
        fields = [
            {"field": ".".join(str(p) for p in x["loc"][1:]), "problem": x["msg"]}
            for x in e.errors()
        ]
        # Deliberately no echo of the submitted values: they may contain personal data.
        body = {
            "error": {
                "code": "invalid_request",
                "message": "Request validation failed.",
                "fields": fields,
                "request_id": rid_of(request),
            }
        }
        return JSONResponse(body, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, e: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(e.status_code, "http_error")
        return _err(e.status_code, code, str(e.detail), rid_of(request))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, e: Exception):
        log.exception("unhandled error rid=%s", rid_of(request))
        return _err(500, "internal_error", "Something went wrong.", rid_of(request))

    # ------------------------------------------------------------ dependencies
    def client_ip(request: Request) -> str:
        if cfg.trust_proxy_headers:
            fwd = request.headers.get("x-forwarded-for", "")
            if fwd:
                return fwd.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def throttle(key: str, limit: int) -> None:
        ok, retry = limiter.hit(key, limit)
        if not ok:
            raise ApiError(
                429,
                "rate_limited",
                "Too many requests. Please slow down.",
                {"Retry-After": str(retry)},
            )

    def db() -> Iterator[Session]:
        with factory() as s:
            yield s

    def check_buyer(
        request: Request,
        s: Session,
        x_site_key: str | None,
        x_company: str | None,
        x_buyer_token: str | None,
        origin: str | None,
        bucket: str,
        limit: int,
    ) -> BuyerCtx:
        throttle(f"{bucket}:{client_ip(request)}", limit)  # before auth: slows key guessing
        ctx = authenticate_buyer(s, x_site_key, origin, x_company)
        if x_site_key:
            return ctx
        account = find_account(s, x_buyer_token, engine.deps.clock())
        if account is None:
            raise ApiError(401, "sign_in_required", "Sign in to chat with this company.")
        contact = {"name": account.name, "phone": account.phone, "email": account.email}
        return BuyerCtx(ctx.tenant_id, contact)

    def buyer(
        request: Request,
        s: Session = Depends(db),
        x_site_key: str | None = Header(None),
        x_company: str | None = Header(None),
        x_buyer_token: str | None = Header(None),
        origin: str | None = Header(None),
    ) -> BuyerCtx:
        return check_buyer(
            request, s, x_site_key, x_company, x_buyer_token, origin, "ip", cfg.chat_rate_per_ip
        )

    def buyer_polling(
        request: Request,
        s: Session = Depends(db),
        x_site_key: str | None = Header(None),
        x_company: str | None = Header(None),
        x_buyer_token: str | None = Header(None),
        origin: str | None = Header(None),
    ) -> BuyerCtx:
        """For the 'what step is it on' check, which the page repeats every second or so.
        Its own, higher limit, so it never uses up the allowance for real messages."""
        return check_buyer(
            request, s, x_site_key, x_company, x_buyer_token, origin, "poll", cfg.poll_rate_per_ip
        )

    def staff(
        request: Request,
        s: Session = Depends(db),
        authorization: str | None = Header(None),
    ) -> StaffCtx:
        throttle(f"ip:{client_ip(request)}", cfg.staff_rate_per_token)
        ctx = authenticate_staff(s, authorization, engine.deps.clock())
        throttle(f"staff:{ctx.token_hash}", cfg.staff_rate_per_token)
        return ctx

    # ------------------------------------------------------------------- ops
    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz(s: Session = Depends(db)):
        try:
            s.execute(text("SELECT 1"))
        except Exception:
            raise ApiError(503, "db_unavailable", "Database is not reachable.") from None
        return {"status": "ready"}

    # ----------------------------------------------------------- notifications
    def waiting(tenant_id: str, thread_id: str, account: str | None):
        """None when email is off, so no extra queries run."""
        if not notifier.enabled:
            return None
        with factory() as s:
            return waiting_on_staff(s, tenant_id, thread_id, account)

    def queue_emails(
        tasks: BackgroundTasks, tenant_id: str, thread_id: str, account: str | None, before
    ) -> None:
        """Sent after the response, so a slow mail provider never delays the buyer."""
        try:
            with factory() as s:
                after = waiting_on_staff(s, tenant_id, thread_id, account)
                emails = messages_for(s, tenant_id, before, after, cfg.dashboard_url)
        except Exception:
            log.warning("could not prepare notification email", exc_info=True)
            return
        for to, subject, text_body in emails:
            tasks.add_task(notifier.send, to, subject, text_body, tenant_id)

    def sync_calendar(tenant_id: str) -> None:
        """Put confirmed visits in the company's own Google Calendar (and take cancelled ones
        out). Runs after the response; does nothing if the company has not connected one."""
        if calendar_api is None:
            return
        try:
            with factory() as s, s.begin():
                ig.sync_calendar(s, calendar_api, tenant_id, engine.deps.clock())
        except Exception:
            log.warning("calendar sync failed", exc_info=True)

    # ---------------------------------------------------------------- public
    @app.get("/v1/directory")
    def directory(
        request: Request,
        s: Session = Depends(db),
        x_buyer_token: str | None = Header(None),
    ):
        throttle(f"dir:{client_ip(request)}", cfg.chat_rate_per_ip * 2)
        signed_in = find_account(s, x_buyer_token, engine.deps.clock()) is not None
        return {"signed_in": signed_in, "companies": list_companies(s, full=signed_in)}

    # ----------------------------------------------------------------- buyer
    @app.post("/v1/chat")
    def chat(body: ChatIn, tasks: BackgroundTasks, ctx: BuyerCtx = Depends(buyer)):
        if len(body.message) > cfg.max_message_chars:
            raise ApiError(
                413,
                "message_too_long",
                f"Messages are limited to {cfg.max_message_chars} characters.",
            )
        throttle(f"conv:{ctx.tenant_id}:{body.conv_id}", cfg.chat_rate_per_conversation)
        try:
            tid = engine.thread_id(ctx.tenant_id, body.conv_id)
            account = (ctx.contact or {}).get("email")
            with factory() as gate:  # agreed to the notice? not waiting to be deleted?
                privacy_enforce(gate, cfg, ctx.tenant_id, tid, account)
            before = waiting(ctx.tenant_id, tid, account)
            r = engine.handle_message(
                ctx.tenant_id, body.conv_id, body.message, contact=ctx.contact
            )
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        if before is not None:
            queue_emails(tasks, ctx.tenant_id, tid, account, before)
        tasks.add_task(sync_calendar, ctx.tenant_id)
        with factory() as s:
            last = s.scalar(
                select(Message.id)
                .where(Message.tenant_id == ctx.tenant_id, Message.thread_id == r.thread_id)
                .order_by(Message.id.desc())
                .limit(1)
            )
        return {
            "conv_id": body.conv_id,
            "reply": r.reply,
            "status": r.status,
            "lang": r.lang,
            "last_message_id": last,
        }

    @app.get("/v1/chat/{conv_id}/progress")
    def chat_progress(conv_id: str, ctx: BuyerCtx = Depends(buyer_polling)):
        """Which step the reply is on (reading, lookup, writing...), or null. No chat text."""
        try:
            tid = engine.thread_id(ctx.tenant_id, conv_id)
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        return {"stage": engine.deps.progress.get(tid)}

    @app.get("/v1/chat/{conv_id}/messages")
    def chat_messages(
        conv_id: str,
        after: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
        ctx: BuyerCtx = Depends(buyer),
        s: Session = Depends(db),
    ):
        try:
            tid = engine.thread_id(ctx.tenant_id, conv_id)
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        if len(conv_id) < 16:
            raise ApiError(400, "invalid_request", "conv_id must be at least 16 characters.")
        rows = s.scalars(
            select(Message)
            .where(
                Message.tenant_id == ctx.tenant_id,
                Message.thread_id == tid,
                Message.id > after,
                Message.role.in_(BUYER_VISIBLE_ROLES),
            )
            .order_by(Message.id)
            .limit(limit)
        ).all()
        return {
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "lang": m.lang,
                    "at": _iso(m.created_at),
                }
                for m in rows
            ],
            "next_after": rows[-1].id if rows else after,
        }

    # ----------------------------------------------------------------- staff
    @app.get("/v1/staff/me")
    def me(ctx: StaffCtx = Depends(staff)):
        return {
            "tenant_id": ctx.tenant_id,
            "staff_id": ctx.staff_id,
            "name": ctx.name,
            "role": ctx.role,
        }

    def lead_row(ld: Lead, deletion_due: datetime | None = None) -> dict:
        return {
            "deletion_due": _iso(deletion_due),
            "id": ld.id,
            "name": ld.name,
            "phone": ld.phone,
            "email": ld.email,
            "lang": ld.lang,
            "bhk": ld.bhk,
            "budget_min_inr": ld.budget_min_inr,
            "budget_max_inr": ld.budget_max_inr,
            "locality_pref": ld.locality_pref,
            "timeline": ld.timeline,
            "status": ld.status,
            "score": ld.score,
            "band": band(ld.score),
            "score_reasons": ld.score_reasons or [],
            "outcome": ld.outcome,
            "outcome_note": ld.outcome_note,
            "outcome_at": _iso(ld.outcome_at),
            "outcome_suggestion": ld.outcome_suggestion,
            "thread_id": ld.thread_id,
            "updated_at": _iso(ld.updated_at),
        }

    def pending_deletions(s: Session, tenant_id: str) -> dict[str, datetime]:
        """thread -> the day its deletion is due, for leads whose buyer asked to be deleted."""
        return dict(
            s.execute(
                select(DeletionRequest.thread_id, DeletionRequest.due_at).where(
                    DeletionRequest.tenant_id == tenant_id,
                    DeletionRequest.status == "pending",
                    DeletionRequest.thread_id.is_not(None),
                )
            ).all()
        )

    def get_lead(s: Session, ctx: StaffCtx, lead_id: int) -> Lead:
        lead = s.scalars(
            select(Lead).where(Lead.tenant_id == ctx.tenant_id, Lead.id == lead_id)
        ).first()
        if lead is None:  # same answer for "missing" and "other tenant's": no existence leak
            raise ApiError(404, "not_found", "Lead not found.")
        return lead

    @app.get("/v1/staff/leads")
    def leads(
        status: str | None = Query(None, max_length=32),
        limit: int = Query(50, ge=1, le=200),
        sort: str = Query("recent", pattern="^(recent|score)$"),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        q = select(Lead).where(Lead.tenant_id == ctx.tenant_id)
        if status:
            q = q.where(Lead.status == status)
        order = [Lead.updated_at.desc(), Lead.id.desc()]
        if sort == "score":
            order = [Lead.score.desc().nulls_last(), *order]
        rows = s.scalars(q.order_by(*order).limit(limit)).all()
        due = pending_deletions(s, ctx.tenant_id)
        return {"leads": [lead_row(r, due.get(r.thread_id)) for r in rows]}

    @app.get("/v1/staff/leads/{lead_id}")
    def lead_detail(lead_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        lead = get_lead(s, ctx, lead_id)
        visits = s.execute(
            select(Visit, Slot.starts_at, Project.name)
            .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
            .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
            .where(Visit.tenant_id == ctx.tenant_id, Visit.lead_id == lead_id)
            .order_by(Visit.id)
        ).all()
        handoffs = s.scalars(
            select(Handoff)
            .where(Handoff.tenant_id == ctx.tenant_id, Handoff.lead_id == lead_id)
            .order_by(Handoff.id)
        ).all()
        b = latest_brief(s, ctx.tenant_id, lead_id)
        return {
            "lead": lead_row(lead, pending_deletions(s, ctx.tenant_id).get(lead.thread_id)),
            "visits": [
                {
                    "id": v.id,
                    "status": v.status,
                    "project": pname,
                    "starts_at": _iso(starts),
                    "approved_by": v.approved_by,
                    "note": v.note,
                }
                for v, starts, pname in visits
            ],
            "handoffs": [
                {
                    "id": h.id,
                    "reason": h.reason,
                    "status": h.status,
                    "created_at": _iso(h.created_at),
                }
                for h in handoffs
            ],
            "brief": _brief_json(b),
        }

    def _brief_json(b) -> dict | None:
        if b is None:
            return None
        return {
            "body": b.body,
            "verified": b.verified,
            "checks": b.numbers_checked,
            "created_at": _iso(b.created_at),
        }

    @app.post("/v1/staff/leads/{lead_id}/brief")
    def make_brief(lead_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        get_lead(s, ctx, lead_id)
        with tracer.span("brief.build", input={"lead_id": lead_id}):
            brief, created = build_brief(s, engine.deps.llm, ctx.tenant_id, lead_id)
        s.commit()
        return {"created": created, "brief": _brief_json(brief)}

    @app.get("/v1/staff/leads/{lead_id}/messages")
    def lead_messages(
        lead_id: int,
        limit: int = Query(200, ge=1, le=500),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        lead = get_lead(s, ctx, lead_id)
        rows = s.scalars(
            select(Message)
            .where(Message.tenant_id == ctx.tenant_id, Message.thread_id == lead.thread_id)
            .order_by(Message.id)
            .limit(limit)
        ).all()
        return {
            "messages": [
                {"id": m.id, "role": m.role, "content": m.content, "at": _iso(m.created_at)}
                for m in rows
            ]
        }

    @app.get("/v1/staff/handoffs")
    def handoffs(
        status: str = Query("open", max_length=16),
        limit: int = Query(50, ge=1, le=200),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        rows = s.scalars(
            select(Handoff)
            .where(Handoff.tenant_id == ctx.tenant_id, Handoff.status == status)
            .order_by(Handoff.created_at.desc(), Handoff.id.desc())
            .limit(limit)
        ).all()
        return {
            "handoffs": [
                {
                    "id": h.id,
                    "lead_id": h.lead_id,
                    "reason": h.reason,
                    "summary": h.summary,
                    "status": h.status,
                    "created_at": _iso(h.created_at),
                    "resolved_by": h.resolved_by,
                }
                for h in rows
            ]
        }

    @app.post("/v1/staff/handoffs/{handoff_id}/resolve")
    def resolve_handoff(handoff_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        h = s.scalars(
            select(Handoff)
            .where(Handoff.tenant_id == ctx.tenant_id, Handoff.id == handoff_id)
            .with_for_update()
        ).first()
        if h is None:
            raise ApiError(404, "not_found", "Handoff not found.")
        if h.status != "open":
            raise ApiError(409, "already_resolved", "This handoff is already resolved.")
        h.status, h.resolved_by, h.resolved_at = "resolved", ctx.staff_id, engine.deps.clock()
        s.commit()
        return {"id": h.id, "status": h.status, "resolved_by": h.resolved_by}

    @app.get("/v1/staff/approvals")
    def approvals(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        rows = s.execute(
            select(Visit, Lead.name, Lead.phone, Slot.starts_at, Project.name)
            .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
            .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
            .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
            .where(Visit.tenant_id == ctx.tenant_id, Visit.status == "pending_approval")
            .order_by(Visit.created_at, Visit.id)
        ).all()
        return {
            "approvals": [
                {
                    "visit_id": v.id,
                    "lead_id": v.lead_id,
                    "lead_name": name,
                    "lead_phone": phone,
                    "project": pname,
                    "starts_at": _iso(starts),
                    "decide_by": _iso(v.hold_expires_at),
                }
                for v, name, phone, starts, pname in rows
            ]
        }

    @app.post("/v1/staff/approvals/{visit_id}")
    def decide(
        visit_id: int,
        body: DecisionIn,
        tasks: BackgroundTasks,
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        row = s.execute(
            select(Visit.status, Lead.thread_id)
            .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
            .where(Visit.tenant_id == ctx.tenant_id, Visit.id == visit_id)
        ).first()
        if row is None:
            raise ApiError(404, "not_found", "Visit not found.")
        if row.status != "pending_approval":
            raise ApiError(
                409, "not_pending", f"This visit is '{row.status}', not awaiting approval."
            )
        s.rollback()  # release the read transaction before the engine takes over
        try:
            # staff_id comes from the authenticated token, never from the request body.
            r = engine.resume_approval(
                ctx.tenant_id,
                row.thread_id,
                approved=body.approved,
                staff_id=ctx.staff_id,
                note=body.note,
            )
        except PermissionError:
            raise ApiError(403, "forbidden", "Not allowed for this tenant.") from None
        except LookupError as e:
            raise ApiError(409, "not_pending", str(e)) from None
        s.expire_all()
        final = s.scalar(
            select(Visit.status).where(Visit.tenant_id == ctx.tenant_id, Visit.id == visit_id)
        )
        tasks.add_task(sync_calendar, ctx.tenant_id)
        return {"visit_id": visit_id, "visit_status": final, "buyer_notified_with": r.reply}

    @app.get("/v1/staff/guard-events")
    def guard_events(
        limit: int = Query(50, ge=1, le=200),
        guard: str | None = Query(None, max_length=48),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        q = select(GuardEvent).where(GuardEvent.tenant_id == ctx.tenant_id)
        if guard:
            q = q.where(GuardEvent.guard == guard)
        rows = s.scalars(q.order_by(GuardEvent.id.desc()).limit(limit)).all()
        return {
            "events": [
                {
                    "id": g.id,
                    "thread_id": g.thread_id,
                    "guard": g.guard,
                    "stage": g.stage,
                    "action": g.action,
                    "detail": g.detail,
                    "at": _iso(g.created_at),
                }
                for g in rows
            ]
        }

    register_data_routes(app, engine, buyer, staff, db)
    register_company_routes(app, engine, staff, db)
    register_visit_routes(app, engine, staff, db)
    register_followup_routes(app, engine, staff, db, notifier, cfg)
    register_export_routes(app, staff, db)
    register_calendar_routes(app, engine, staff, db, cfg)
    register_integration_routes(app, engine, staff, db, cfg)
    register_buyer_routes(app, engine, db, throttle, client_ip, cfg)
    register_staff_account_routes(app, engine, db, throttle, client_ip, cfg, staff, notifier)
    register_privacy_routes(app, engine, staff, db, buyer, throttle, client_ip, cfg)
    register_outcome_routes(app, engine, staff, db, cfg)
    return app
