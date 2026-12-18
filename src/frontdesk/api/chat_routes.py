"""Public and buyer endpoints: health checks, the company directory and the chat itself."""

from fastapi import BackgroundTasks, Depends, FastAPI, Header, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, BuyerCtx
from frontdesk.api.buyers import find_account
from frontdesk.api.context import ApiContext
from frontdesk.api.directory import list_companies
from frontdesk.api.privacy_routes import enforce as privacy_enforce
from frontdesk.common.timeutil import iso
from frontdesk.db.models import Message

BUYER_VISIBLE_ROLES = ("buyer", "agent", "staff")


class ChatIn(BaseModel):
    conv_id: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    message: str = Field(min_length=1)


def register_chat_routes(app: FastAPI, api: ApiContext) -> None:
    cfg, engine, factory = api.cfg, api.engine, api.factory
    db, buyer, buyer_polling = api.db, api.buyer, api.buyer_polling
    throttle, client_ip = api.throttle, api.client_ip
    waiting, queue_emails, sync_calendar = api.waiting, api.queue_emails, api.sync_calendar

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
                    "at": iso(m.created_at),
                }
                for m in rows
            ],
            "next_after": rows[-1].id if rows else after,
        }
