"""Buyer accounts: needed to see full listing details and to chat from the directory.

    POST /v1/buyers/signup    name, email, phone, password  -> session token
    POST /v1/buyers/login     email, password               -> session token
    POST /v1/buyers/logout
    GET  /v1/buyers/me
    POST /v1/buyers/google    Google sign-in token          -> session token (or "needs_profile")
    GET  /v1/auth/config      which sign-in options are on
    GET  /v1/buyers/chats     the signed-in buyer's earlier chats, newest first

The token goes in `X-Buyer-Token`. Only its sha256 is stored. Passwords are stored as
salted scrypt hashes. Email addresses are not verified yet.
"""

import secrets
from dataclasses import dataclass
from datetime import timedelta

from fastapi import Depends, FastAPI, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from frontdesk.api import google
from frontdesk.api.auth import ApiError, sha256
from frontdesk.common.passwords import DUMMY_HASH, check_password, hash_password
from frontdesk.db.models import Buyer, BuyerSession, Message, Tenant
from frontdesk.privacy import consent
from frontdesk.tools.leads import normalise_indian_phone

SESSION_DAYS = 30
AUTH_RATE = 10  # sign-up / sign-in attempts per minute, per address and per email
_EMAIL = r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$"


class LoginIn(BaseModel):
    email: str = Field(max_length=254, pattern=_EMAIL)
    password: str = Field(min_length=8, max_length=128)


class SignupIn(LoginIn):
    name: str = Field(min_length=1, max_length=80)
    phone: str = Field(min_length=10, max_length=20)
    # Must be ticked by the buyer (see frontdesk.privacy). Follow-ups are a separate, optional yes.
    accepted_privacy: bool = False
    followups: bool = False


class GoogleIn(BaseModel):
    credential: str = Field(min_length=20, max_length=4096)
    # Only needed the first time, when there is no account yet.
    phone: str | None = Field(None, max_length=20)
    accepted_privacy: bool = False
    followups: bool = False


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    email: str
    phone: str


def find_account(s: Session, token: str | None, now) -> Account | None:
    if not token:
        return None
    b = s.scalars(
        select(Buyer)
        .join(BuyerSession, BuyerSession.buyer_id == Buyer.id)
        .where(BuyerSession.token_hash == sha256(token), BuyerSession.expires_at > now)
    ).first()
    return Account(b.id, b.name, b.email, b.phone) if b else None


def register_buyer_routes(app: FastAPI, engine, db, throttle, client_ip, cfg) -> None:
    def start_session(s: Session, b: Buyer) -> dict:
        token = "by_" + secrets.token_urlsafe(32)
        expires = engine.deps.clock() + timedelta(days=SESSION_DAYS)
        s.add(BuyerSession(token_hash=sha256(token), buyer_id=b.id, expires_at=expires))
        s.commit()
        return {"token": token, "buyer": {"name": b.name, "email": b.email}}

    def limit(request: Request, email: str) -> None:
        throttle(f"auth:{client_ip(request)}", AUTH_RATE)
        throttle(f"auth:{sha256(email.lower())}", AUTH_RATE)

    @app.post("/v1/buyers/signup", status_code=201)
    def signup(body: SignupIn, request: Request, s: Session = Depends(db)):
        limit(request, body.email)
        name = " ".join(body.name.split())
        phone = normalise_indian_phone(body.phone)
        if not name:
            raise ApiError(422, "bad_name", "Enter your name.")
        if phone is None:
            raise ApiError(422, "bad_phone", "Enter a 10-digit Indian mobile number.")
        if cfg.consent_required and not body.accepted_privacy:
            raise ApiError(
                422, "privacy_consent_required", "Please agree to how we use your details."
            )
        b = Buyer(
            email=body.email.lower(),
            name=name,
            phone=phone,
            password_hash=hash_password(body.password),
        )
        s.add(b)
        try:
            s.flush()
        except IntegrityError:
            s.rollback()
            raise ApiError(
                409, "email_taken", "That email already has an account. Sign in instead."
            ) from None
        if body.accepted_privacy:
            consent.record(s, None, None, b.id, body.followups, engine.deps.clock())
        return start_session(s, b)

    @app.post("/v1/buyers/login")
    def login(body: LoginIn, request: Request, s: Session = Depends(db)):
        limit(request, body.email)
        b = s.scalars(select(Buyer).where(Buyer.email == body.email.lower())).first()
        ok = check_password(body.password, b.password_hash if b else DUMMY_HASH)
        if b is None or not ok:
            raise ApiError(401, "bad_login", "Wrong email or password.")
        return start_session(s, b)

    @app.post("/v1/buyers/logout")
    def logout(s: Session = Depends(db), x_buyer_token: str | None = Header(None)):
        if x_buyer_token:
            s.execute(delete(BuyerSession).where(BuyerSession.token_hash == sha256(x_buyer_token)))
            s.commit()
        return {"ok": True}

    @app.get("/v1/buyers/me")
    def me(s: Session = Depends(db), x_buyer_token: str | None = Header(None)):
        a = find_account(s, x_buyer_token, engine.deps.clock())
        if a is None:
            raise ApiError(401, "sign_in_required", "Sign in to continue.")
        return {"name": a.name, "email": a.email}

    @app.get("/v1/auth/config")
    def auth_config():
        return {"google_client_id": cfg.google_client_id or None}

    @app.post("/v1/buyers/google")
    def google_signin(body: GoogleIn, request: Request, s: Session = Depends(db)):
        throttle(f"auth:{client_ip(request)}", AUTH_RATE)
        verify = getattr(app.state, "google_verifier", None) or google.verify
        try:
            who = verify(body.credential, cfg.google_client_id)
        except google.GoogleError:
            raise ApiError(
                401, "google_failed", "Google sign-in did not work. Try again."
            ) from None
        b = s.scalars(select(Buyer).where(Buyer.google_sub == who["sub"])).first()
        if b is not None:
            return start_session(s, b)
        if s.scalars(select(Buyer.id).where(Buyer.email == who["email"])).first() is not None:
            # Email addresses on password accounts are not verified, so the two are never merged.
            raise ApiError(
                409,
                "email_taken",
                "That email already has a password account. Sign in with your password.",
            )
        name = who["name"] or who["email"].split("@")[0]
        if body.phone is None:  # first time: ask for the rest
            return {"needs_profile": True, "name": name, "email": who["email"]}
        phone = normalise_indian_phone(body.phone)
        if phone is None:
            raise ApiError(422, "bad_phone", "Enter a 10-digit Indian mobile number.")
        if cfg.consent_required and not body.accepted_privacy:
            raise ApiError(
                422, "privacy_consent_required", "Please agree to how we use your details."
            )
        b = Buyer(
            email=who["email"],
            name=name[:80],
            phone=phone,
            password_hash=hash_password(secrets.token_urlsafe(24)),  # nobody knows it
            google_sub=who["sub"],
        )
        s.add(b)
        try:
            s.flush()
        except IntegrityError:
            s.rollback()
            raise ApiError(409, "email_taken", "That account already exists. Try again.") from None
        if body.accepted_privacy:
            consent.record(s, None, None, b.id, body.followups, engine.deps.clock())
        return start_session(s, b)

    @app.get("/v1/buyers/chats")
    def my_chats(s: Session = Depends(db), x_buyer_token: str | None = Header(None)):
        """Chats this account has had, across every company. Found by the account email stamped
        on the buyer's own messages while signed in; chats from before sign-in are not linked."""
        a = find_account(s, x_buyer_token, engine.deps.clock())
        if a is None:
            raise ApiError(401, "sign_in_required", "Sign in to see your chats.")
        mine = Message.meta["account"].astext == a.email
        rows = s.execute(
            select(
                Message.tenant_id,
                Message.thread_id,
                func.max(Message.created_at).label("last_at"),
                func.min(Message.id).label("first_id"),
            )
            .where(Message.role == "buyer", mine)
            .group_by(Message.tenant_id, Message.thread_id)
            .order_by(func.max(Message.created_at).desc())
            .limit(50)
        ).all()
        names = dict(
            s.execute(
                select(Tenant.tenant_id, Tenant.name).where(
                    Tenant.tenant_id.in_({r.tenant_id for r in rows})
                )
            ).all()
        )
        out = []
        for r in rows:
            first = s.scalar(select(Message.content).where(Message.id == r.first_id))
            last = s.scalar(
                select(Message.content)
                .where(
                    Message.tenant_id == r.tenant_id,
                    Message.thread_id == r.thread_id,
                    Message.role.in_(("buyer", "agent", "staff")),
                )
                .order_by(Message.id.desc())
                .limit(1)
            )
            out.append(
                {
                    "company_id": r.tenant_id,
                    "company_name": names.get(r.tenant_id, r.tenant_id),
                    "conv_id": r.thread_id.split(":", 1)[1],
                    "started_with": (first or "")[:80],
                    "last_message": (last or "")[:140],
                    "last_at": r.last_at.isoformat(),
                }
            )
        return {"chats": out}
