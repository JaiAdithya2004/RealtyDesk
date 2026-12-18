"""Everything a route needs from the running app: settings, engine, auth and rate limits."""

import logging
from collections.abc import Iterator

from fastapi import BackgroundTasks, Depends, Header, Request
from sqlalchemy.orm import Session

from frontdesk.api.auth import (
    ApiError,
    BuyerCtx,
    StaffCtx,
    authenticate_buyer,
    authenticate_staff,
)
from frontdesk.api.buyers import find_account
from frontdesk.api.ratelimit import RateLimiter
from frontdesk.config import Settings
from frontdesk.engine.service import Engine
from frontdesk.notifications import integrations as ig
from frontdesk.notifications.notify import Notifier, messages_for, waiting_on_staff

log = logging.getLogger("frontdesk.api")


class ApiContext:
    """Shared state for the route modules, created once per app by `create_app`."""

    def __init__(
        self,
        engine: Engine,
        cfg: Settings,
        limiter: RateLimiter,
        tracer,
        notifier: Notifier,
    ) -> None:
        self.engine = engine
        self.cfg = cfg
        self.limiter = limiter
        self.tracer = tracer
        self.notifier = notifier
        self.factory = engine.deps.session_factory
        self.calendar_api = ig.Composio(cfg.composio_api_key) if cfg.composio_api_key else None
        self._build_dependencies()

    # ------------------------------------------------------------ dependencies
    def client_ip(self, request: Request) -> str:
        if self.cfg.trust_proxy_headers:
            fwd = request.headers.get("x-forwarded-for", "")
            if fwd:
                return fwd.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def throttle(self, key: str, limit: int) -> None:
        ok, retry = self.limiter.hit(key, limit)
        if not ok:
            raise ApiError(
                429,
                "rate_limited",
                "Too many requests. Please slow down.",
                {"Retry-After": str(retry)},
            )

    def _build_dependencies(self) -> None:
        """FastAPI inspects a dependency's own signature, so these are plain functions that
        close over this object instead of bound methods."""
        cfg, factory = self.cfg, self.factory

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
            self.throttle(f"{bucket}:{self.client_ip(request)}", limit)  # before auth
            ctx = authenticate_buyer(s, x_site_key, origin, x_company)
            if x_site_key:
                return ctx
            account = find_account(s, x_buyer_token, self.engine.deps.clock())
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
                request,
                s,
                x_site_key,
                x_company,
                x_buyer_token,
                origin,
                "poll",
                cfg.poll_rate_per_ip,
            )

        def staff(
            request: Request,
            s: Session = Depends(db),
            authorization: str | None = Header(None),
        ) -> StaffCtx:
            self.throttle(f"ip:{self.client_ip(request)}", cfg.staff_rate_per_token)
            ctx = authenticate_staff(s, authorization, self.engine.deps.clock())
            self.throttle(f"staff:{ctx.token_hash}", cfg.staff_rate_per_token)
            return ctx

        self.db, self.buyer, self.buyer_polling, self.staff = db, buyer, buyer_polling, staff

    # ------------------------------------------------- work done after a response
    def waiting(self, tenant_id: str, thread_id: str, account: str | None):
        """None when email is off, so no extra queries run."""
        if not self.notifier.enabled:
            return None
        with self.factory() as s:
            return waiting_on_staff(s, tenant_id, thread_id, account)

    def queue_emails(
        self, tasks: BackgroundTasks, tenant_id: str, thread_id: str, account: str | None, before
    ) -> None:
        """Sent after the response, so a slow mail provider never delays the buyer."""
        try:
            with self.factory() as s:
                after = waiting_on_staff(s, tenant_id, thread_id, account)
                emails = messages_for(s, tenant_id, before, after, self.cfg.dashboard_url)
        except Exception:
            log.warning("could not prepare notification email", exc_info=True)
            return
        for to, subject, text_body in emails:
            tasks.add_task(self.notifier.send, to, subject, text_body, tenant_id)

    def sync_calendar(self, tenant_id: str) -> None:
        """Put confirmed visits in the company's own Google Calendar (and take cancelled ones
        out). Runs after the response; does nothing if the company has not connected one."""
        if self.calendar_api is None:
            return
        try:
            with self.factory() as s, s.begin():
                ig.sync_calendar(s, self.calendar_api, tenant_id, self.engine.deps.clock())
        except Exception:
            log.warning("calendar sync failed", exc_info=True)
