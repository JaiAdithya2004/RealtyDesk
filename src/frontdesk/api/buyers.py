"""Buyer accounts: needed to see full listing details and to chat from the directory.

    POST /v1/buyers/signup    name, email, phone, password  -> session token
    POST /v1/buyers/login     email, password               -> session token
    POST /v1/buyers/logout
    GET  /v1/buyers/me

The token goes in `X-Buyer-Token`. Only its sha256 is stored. Passwords are stored as
salted scrypt hashes. Email addresses are not verified yet.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta

from fastapi import Depends, FastAPI, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, sha256
from frontdesk.db.models import Buyer, BuyerSession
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


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    email: str
    phone: str


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt).hex()}"


def check_password(password: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(digest))


# Checked when the email is unknown, so a wrong email takes as long as a wrong password.
_DUMMY = hash_password(secrets.token_urlsafe(16))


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
        ok = check_password(body.password, b.password_hash if b else _DUMMY)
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
