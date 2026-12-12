"""Privacy: what buyers agree to, and deleting their data.

Buyer (site key, or company + buyer token, like chat):
  GET  /v1/privacy/notice?lang=en|hinglish        the wording and its version (public)
  GET  /v1/privacy/status?conv_id=                agreed? deletion pending?
  POST /v1/privacy/consent                        {conv_id, followups}
  POST /v1/privacy/delete                         {conv_id}  this conversation
  POST /v1/privacy/delete/cancel                  {conv_id}
Signed-in buyer (X-Buyer-Token):
  GET  /v1/privacy/account                        account deletion status
  POST /v1/privacy/account/delete                 {password}  the account and all its chats
  POST /v1/privacy/account/cancel
Staff:
  GET  /v1/staff/privacy                          requests waiting, and recent ones
  POST /v1/staff/privacy/start                    {lead_id, erase_now}  for a buyer who asked by phone
  POST /v1/staff/privacy/{id}/erase               erase now, ahead of the due date

Every request is finished within `deletion_days` (30) at the latest: a timer erases whatever
is due. Staff cannot cancel a buyer's request; only the buyer can.
"""

from datetime import timedelta

from fastapi import Depends, FastAPI, Header, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, BuyerCtx, StaffCtx
from frontdesk.api.buyers import check_password, find_account
from frontdesk.config import Settings
from frontdesk.db.models import Buyer, DeletionRequest, Lead
from frontdesk.privacy import consent, notice
from frontdesk.privacy.erase import (
    cancel_account,
    cancel_chat,
    erase,
    request_account,
    request_chat,
)

CONV = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
HISTORY_DAYS = 90


class ConvIn(BaseModel):
    conv_id: str = CONV


class ConsentIn(ConvIn):
    followups: bool = False


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class StartIn(BaseModel):
    lead_id: int
    erase_now: bool = False


def _iso(dt):
    return dt.isoformat() if dt else None


def _deletion(req: DeletionRequest | None) -> dict | None:
    return None if req is None else {"id": req.id, "scope": req.scope, "due_at": _iso(req.due_at)}


def enforce(db: Session, cfg: Settings, tenant_id: str, thread_id: str, email: str | None) -> None:
    """Called before every chat message: no chatting while a deletion is pending, and none
    without agreement to the current notice."""
    buyer_id = consent.buyer_id_for(db, email)
    pending = consent.pending_deletion(db, tenant_id, thread_id, buyer_id)
    if pending is not None:
        raise ApiError(
            409,
            "deletion_pending",
            "You asked us to delete your data, so this chat is paused. "
            "Cancel the deletion if you want to keep chatting.",
        )
    if cfg.consent_required and consent.current(db, tenant_id, thread_id, buyer_id) is None:
        raise ApiError(
            403,
            "consent_required",
            "Please read and agree to how we use your details before chatting.",
        )


def register_privacy_routes(
    app: FastAPI, engine, staff, db, buyer, throttle, client_ip, cfg: Settings
) -> None:
    clock = engine.deps.clock

    def locate(s: Session, ctx: BuyerCtx, conv_id: str) -> tuple[str, int | None]:
        try:
            tid = engine.thread_id(ctx.tenant_id, conv_id)
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        return tid, consent.buyer_id_for(s, (ctx.contact or {}).get("email"))

    # ------------------------------------------------------------- buyers
    @app.get("/v1/privacy/notice")
    def get_notice(lang: str = Query("en", pattern="^(en|hinglish)$")):
        return notice.text(lang)

    @app.get("/v1/privacy/status")
    def status(
        conv_id: str = Query(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
        ctx: BuyerCtx = Depends(buyer),
        s: Session = Depends(db),
    ):
        tid, buyer_id = locate(s, ctx, conv_id)
        c = consent.current(s, ctx.tenant_id, tid, buyer_id)
        return {
            "required": cfg.consent_required,
            "agreed": c is not None or not cfg.consent_required,
            "followups": bool(c and c.followups),
            "notice_version": notice.version(),
            "deletion": _deletion(consent.pending_deletion(s, ctx.tenant_id, tid, buyer_id)),
        }

    @app.post("/v1/privacy/consent")
    def give_consent(body: ConsentIn, ctx: BuyerCtx = Depends(buyer), s: Session = Depends(db)):
        tid, buyer_id = locate(s, ctx, body.conv_id)
        if consent.pending_deletion(s, ctx.tenant_id, tid, buyer_id) is not None:
            raise ApiError(409, "deletion_pending", "Cancel your deletion request first.")
        consent.record(s, ctx.tenant_id, tid, buyer_id, body.followups, clock())
        s.commit()
        return {"agreed": True, "followups": body.followups, "notice_version": notice.version()}

    @app.post("/v1/privacy/delete")
    def delete_chat(body: ConvIn, ctx: BuyerCtx = Depends(buyer), s: Session = Depends(db)):
        tid, _ = locate(s, ctx, body.conv_id)
        req = request_chat(s, ctx.tenant_id, tid, "buyer", clock(), cfg)
        s.commit()
        return {"requested": True, "due_at": _iso(req.due_at), "days": cfg.deletion_days}

    @app.post("/v1/privacy/delete/cancel")
    def cancel_delete_chat(body: ConvIn, ctx: BuyerCtx = Depends(buyer), s: Session = Depends(db)):
        tid, _ = locate(s, ctx, body.conv_id)
        ok = cancel_chat(s, ctx.tenant_id, tid)
        s.commit()
        return {"cancelled": ok}

    # ------------------------------------------------------------ accounts
    def account(s: Session, token: str | None) -> Buyer:
        a = find_account(s, token, clock())
        if a is None:
            raise ApiError(401, "sign_in_required", "Sign in to continue.")
        return s.get(Buyer, a.id)

    @app.get("/v1/privacy/account")
    def account_status(s: Session = Depends(db), x_buyer_token: str | None = Header(None)):
        b = account(s, x_buyer_token)
        req = s.scalar(
            select(DeletionRequest).where(
                DeletionRequest.status == "pending",
                DeletionRequest.scope == "account",
                DeletionRequest.buyer_id == b.id,
            )
        )
        return {"deletion": _deletion(req), "days": cfg.deletion_days}

    @app.post("/v1/privacy/account/delete")
    def delete_account(
        body: PasswordIn,
        request: Request,
        s: Session = Depends(db),
        x_buyer_token: str | None = Header(None),
    ):
        b = account(s, x_buyer_token)
        throttle(f"auth:{client_ip(request)}", 10)
        throttle(f"auth:{b.email}", 10)
        # A stolen sign-in must not be enough to start deleting someone's account.
        if not check_password(body.password, b.password_hash):
            raise ApiError(403, "bad_password", "That password is not right.")
        req = request_account(s, b, "buyer", clock(), cfg)
        s.commit()
        return {"requested": True, "due_at": _iso(req.due_at), "days": cfg.deletion_days}

    @app.post("/v1/privacy/account/cancel")
    def cancel_delete_account(s: Session = Depends(db), x_buyer_token: str | None = Header(None)):
        b = account(s, x_buyer_token)
        ok = cancel_account(s, b)
        s.commit()
        return {"cancelled": ok}

    # --------------------------------------------------------------- staff
    def row(req: DeletionRequest, lead: Lead | None, now) -> dict:
        return {
            "id": req.id,
            "status": req.status,
            "requested_by": req.requested_by,
            "requested_at": _iso(req.requested_at),
            "due_at": _iso(req.due_at),
            "days_left": max(0, (req.due_at - now).days) if req.status == "pending" else None,
            "lead": {"id": lead.id, "name": lead.name} if lead else None,
            "completed_at": _iso(req.completed_at),
            "completed_by": req.completed_by,
            "removed": req.summary or {},
        }

    @app.get("/v1/staff/privacy")
    def staff_requests(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        now = clock()
        mine = DeletionRequest.tenant_id == ctx.tenant_id
        pending = s.scalars(
            select(DeletionRequest)
            .where(mine, DeletionRequest.status == "pending")
            .order_by(DeletionRequest.due_at)
        ).all()
        leads = {
            ld.thread_id: ld
            for ld in s.scalars(
                select(Lead).where(
                    Lead.tenant_id == ctx.tenant_id,
                    Lead.thread_id.in_([r.thread_id for r in pending if r.thread_id]),
                )
            )
        }
        done = s.scalars(
            select(DeletionRequest)
            .where(
                mine,
                DeletionRequest.status == "completed",
                DeletionRequest.completed_at > now - timedelta(days=HISTORY_DAYS),
            )
            .order_by(DeletionRequest.completed_at.desc())
            .limit(50)
        ).all()
        return {
            "days": cfg.deletion_days,
            "pending": [row(r, leads.get(r.thread_id), now) for r in pending],
            "done": [row(r, None, now) for r in done],
        }

    @app.post("/v1/staff/privacy/start")
    def staff_start(body: StartIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        lead = s.scalar(
            select(Lead).where(Lead.tenant_id == ctx.tenant_id, Lead.id == body.lead_id)
        )
        if lead is None:
            raise ApiError(404, "not_found", "Lead not found.")
        now = clock()
        req = request_chat(s, ctx.tenant_id, lead.thread_id, "staff", now, cfg)
        removed = None
        if body.erase_now:
            removed = erase(s, engine.checkpointer, req.id, ctx.staff_id, now)
        s.commit()
        return {
            "id": req.id,
            "due_at": _iso(req.due_at),
            "erased": removed is not None,
            "removed": removed,
        }

    @app.post("/v1/staff/privacy/{request_id}/erase")
    def staff_erase(request_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        req = s.scalar(
            select(DeletionRequest).where(
                DeletionRequest.id == request_id,
                DeletionRequest.tenant_id == ctx.tenant_id,
                DeletionRequest.status == "pending",
            )
        )
        if req is None:  # same answer for missing, finished and another company's
            raise ApiError(404, "not_found", "No waiting request with that number.")
        removed = erase(s, engine.checkpointer, req.id, ctx.staff_id, clock())
        s.commit()
        return {"erased": removed is not None, "removed": removed}
