"""Company staff accounts: sign in with email + password, invitations and password resets.

    GET  /v1/companies/config                          -> whether sign-up is open
    POST /v1/companies/signup company, name, email, password -> session token (a new company)
    POST /v1/staff/login      email, password          -> session token
    POST /v1/staff/logout
    POST /v1/staff/accept     link token, password     -> session token   (invitation)
    POST /v1/staff/forgot     email                    -> always the same answer
    POST /v1/staff/reset      link token, password     -> session token
    GET  /v1/staff/team                                (admin)
    POST /v1/staff/team/invite   name, email, role     (admin)
    POST /v1/staff/team/{id}/disable | enable          (admin)

The session token goes in the same `Authorization: Bearer` header as the older access token.
Only hashes are stored. Links are single use and expire (invitation 7 days, reset 2 hours).
Companies are created by the platform owner (see frontdesk.tenants) or, when COMPANY_SIGNUP is on
(the default only in dev), by the person who signs up on the staff page and becomes its admin.
"""

import re
import secrets
from datetime import datetime, timedelta

from fastapi import BackgroundTasks, Depends, FastAPI, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from frontdesk.api.auth import SESSION_PREFIX, ApiError, StaffCtx, sha256
from frontdesk.common.passwords import DUMMY_HASH, check_password, hash_password
from frontdesk.db.models import StaffLink, StaffSession, StaffUser, Tenant
from frontdesk.tenants import create_tenant

SESSION_HOURS = 12
INVITE_DAYS = 7
RESET_HOURS = 2
AUTH_RATE = 10  # attempts per minute, per address and per email
MIN_PASSWORD = 10
_EMAIL = r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$"


class LoginIn(BaseModel):
    email: str = Field(max_length=254, pattern=_EMAIL)
    password: str = Field(min_length=1, max_length=128)


class ForgotIn(BaseModel):
    email: str = Field(max_length=254, pattern=_EMAIL)


class SignupIn(BaseModel):
    company: str = Field(min_length=2, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(max_length=254, pattern=_EMAIL)
    password: str = Field(min_length=MIN_PASSWORD, max_length=128)


class LinkIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=MIN_PASSWORD, max_length=128)


class InviteIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(max_length=254, pattern=_EMAIL)
    role: str = Field("staff", pattern="^(admin|staff)$")


def new_session(db: Session, u: StaffUser, now: datetime) -> str:
    token = SESSION_PREFIX + secrets.token_urlsafe(32)
    db.execute(delete(StaffSession).where(StaffSession.expires_at < now))  # tidy up
    db.add(
        StaffSession(
            token_hash=sha256(token),
            tenant_id=u.tenant_id,
            staff_id=u.staff_id,
            expires_at=now + timedelta(hours=SESSION_HOURS),
        )
    )
    return token


def new_link(db: Session, u: StaffUser, kind: str, now: datetime) -> str:
    """A fresh single-use link token; any older unused link of the same kind stops working."""
    db.execute(
        delete(StaffLink).where(
            StaffLink.tenant_id == u.tenant_id,
            StaffLink.staff_id == u.staff_id,
            StaffLink.kind == kind,
            StaffLink.used_at.is_(None),
        )
    )
    token = "sl_" + secrets.token_urlsafe(32)
    life = timedelta(days=INVITE_DAYS) if kind == "invite" else timedelta(hours=RESET_HOURS)
    db.add(
        StaffLink(
            token_hash=sha256(token),
            tenant_id=u.tenant_id,
            staff_id=u.staff_id,
            kind=kind,
            expires_at=now + life,
        )
    )
    return token


def staff_id_for(db: Session, tenant_id: str, name: str) -> str:
    base = "staff_" + (re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "user")
    staff_id, n = base, 2
    while db.get(StaffUser, (tenant_id, staff_id)) is not None:
        staff_id, n = f"{base}_{n}", n + 1
    return staff_id


def invite_email(company: str, who: str, link: str, days: int = INVITE_DAYS) -> tuple[str, str]:
    return (
        f"[{company}] You are invited to the staff dashboard",
        f"Hi {who},\n\nYou have been invited to join {company} on the front-desk dashboard.\n"
        f"Choose your password here (the link works once, for {days} days):\n{link}\n",
    )


def reset_email(company: str, link: str) -> tuple[str, str]:
    return (
        f"[{company}] Reset your password",
        f"Someone asked to reset the password for your staff login.\n"
        f"If it was you, choose a new one here (the link works once, for {RESET_HOURS} hours):\n"
        f"{link}\n\nIf it was not you, ignore this email: nothing changes.\n",
    )


def register_staff_account_routes(
    app: FastAPI, engine, db, throttle, client_ip, cfg, staff, notifier
) -> None:
    def clock() -> datetime:
        return engine.deps.clock()

    def limit(request: Request, email: str) -> None:
        throttle(f"slogin:{client_ip(request)}", AUTH_RATE)
        throttle(f"slogin:{sha256(email.lower())}", AUTH_RATE)

    def session_out(s: Session, u: StaffUser) -> dict:
        token = new_session(s, u, clock())
        s.commit()
        return {
            "token": token,
            "me": {
                "tenant_id": u.tenant_id,
                "staff_id": u.staff_id,
                "name": u.name,
                "role": u.role,
            },
        }

    def link_url(path: str, token: str) -> str:
        return f"{cfg.dashboard_url.rstrip('/')}/staff/{path}?token={token}"

    def admin(ctx: StaffCtx = Depends(staff)) -> StaffCtx:
        if ctx.role != "admin":
            raise ApiError(403, "admin_only", "Only a company administrator can do this.")
        return ctx

    # ------------------------------------------------------------ company sign-up
    signup_open = cfg.company_signup if cfg.company_signup is not None else cfg.environment == "dev"

    @app.get("/v1/companies/config")
    def company_config():
        return {"signup": bool(signup_open)}

    @app.post("/v1/companies/signup")
    def company_signup(body: SignupIn, request: Request, s: Session = Depends(db)):
        if not signup_open:
            raise ApiError(
                403, "signup_closed", "Company sign-up is closed. Ask for an invitation."
            )
        throttle(f"csignup:{client_ip(request)}", 5)
        email = body.email.lower()
        if s.scalars(select(StaffUser).where(StaffUser.email == email)).first() is not None:
            raise ApiError(
                409, "email_taken", "That email already has a company login. Sign in instead."
            )
        base = re.sub(r"[^a-z0-9]+", "_", body.company.lower()).strip("_")[:30] or "company"
        if not base[0].isalpha():
            base = "co_" + base
        tenant_id = base if len(base) >= 3 else base + "_co"
        while s.get(Tenant, tenant_id) is not None:
            tenant_id = f"{base[:30]}_{secrets.token_hex(2)}"
        origin = "/".join(cfg.dashboard_url.rstrip("/").split("/")[:3])
        try:
            create_tenant(s, tenant_id, body.company.strip(), origins=[origin], contact=email)
            u = StaffUser(
                tenant_id=tenant_id,
                staff_id=staff_id_for(s, tenant_id, body.name),
                name=body.name.strip(),
                email=email,
                role="admin",
                password_hash=hash_password(body.password),
            )
            s.add(u)
            s.flush()
            return session_out(s, u)
        except IntegrityError:
            s.rollback()
            raise ApiError(409, "email_taken", "That email already has a company login.") from None

    # ------------------------------------------------------------- sign in / out
    @app.post("/v1/staff/login")
    def login(body: LoginIn, request: Request, s: Session = Depends(db)):
        limit(request, body.email)
        u = s.scalars(select(StaffUser).where(StaffUser.email == body.email.lower())).first()
        ok = check_password(body.password, (u.password_hash if u else None) or DUMMY_HASH)
        if u is None or not u.password_hash or not ok or not u.active:
            raise ApiError(401, "bad_login", "Wrong email or password.")
        return session_out(s, u)

    @app.post("/v1/staff/logout")
    def logout(s: Session = Depends(db), authorization: str | None = Header(None)):
        token = (authorization or "").partition(" ")[2].strip()
        if token.startswith(SESSION_PREFIX):
            s.execute(delete(StaffSession).where(StaffSession.token_hash == sha256(token)))
            s.commit()
        return {"ok": True}

    # ------------------------------------------------------- links from email
    def use_link(s: Session, token: str, kind: str) -> StaffUser:
        row = s.scalars(
            select(StaffLink).where(
                StaffLink.token_hash == sha256(token),
                StaffLink.kind == kind,
                StaffLink.used_at.is_(None),
                StaffLink.expires_at > clock(),
            )
        ).first()
        u = s.get(StaffUser, (row.tenant_id, row.staff_id)) if row else None
        if row is None or u is None or not u.active:
            raise ApiError(
                410, "link_invalid", "This link has expired or was already used. Ask for a new one."
            )
        row.used_at = clock()
        return u

    def set_password(s: Session, u: StaffUser, password: str) -> None:
        u.password_hash = hash_password(password)
        # Anyone signed in with the old password is signed out.
        s.execute(
            delete(StaffSession).where(
                StaffSession.tenant_id == u.tenant_id, StaffSession.staff_id == u.staff_id
            )
        )

    @app.post("/v1/staff/accept")
    def accept(body: LinkIn, request: Request, s: Session = Depends(db)):
        throttle(f"slogin:{client_ip(request)}", AUTH_RATE)
        u = use_link(s, body.token, "invite")
        set_password(s, u, body.password)
        return session_out(s, u)

    @app.post("/v1/staff/reset")
    def reset(body: LinkIn, request: Request, s: Session = Depends(db)):
        throttle(f"slogin:{client_ip(request)}", AUTH_RATE)
        u = use_link(s, body.token, "reset")
        set_password(s, u, body.password)
        return session_out(s, u)

    @app.post("/v1/staff/forgot")
    def forgot(body: ForgotIn, request: Request, tasks: BackgroundTasks, s: Session = Depends(db)):
        limit(request, body.email)
        u = s.scalars(select(StaffUser).where(StaffUser.email == body.email.lower())).first()
        if u is not None and u.active and notifier.enabled:
            company = s.get(Tenant, u.tenant_id)
            token = new_link(s, u, "reset", clock())
            s.commit()
            subject, text = reset_email(
                company.name if company else "Front desk", link_url("reset", token)
            )
            tasks.add_task(notifier.send, u.email, subject, text)
        # The same answer whether or not the address is known, so it cannot be used to look people up.
        return {
            "ok": True,
            "message": "If that email has a staff login, a reset link is on its way.",
        }

    # ------------------------------------------------------------------ team
    @app.get("/v1/staff/team")
    def team(ctx: StaffCtx = Depends(admin), s: Session = Depends(db)):
        rows = s.scalars(
            select(StaffUser)
            .where(StaffUser.tenant_id == ctx.tenant_id)
            .order_by(StaffUser.created_at)
        ).all()
        return {
            "members": [
                {
                    "staff_id": u.staff_id,
                    "name": u.name,
                    "email": u.email,
                    "role": u.role,
                    "active": u.active,
                    "status": "invited"
                    if (u.email and not u.password_hash and not u.token_hash)
                    else "active",
                    "me": u.staff_id == ctx.staff_id,
                }
                for u in rows
            ],
            "email_on": notifier.enabled,
        }

    @app.post("/v1/staff/team/invite", status_code=201)
    def invite(
        body: InviteIn,
        tasks: BackgroundTasks,
        ctx: StaffCtx = Depends(admin),
        s: Session = Depends(db),
    ):
        email = body.email.lower()
        name = " ".join(body.name.split())
        if not name:
            raise ApiError(422, "bad_name", "Enter a name.")
        existing = s.scalars(select(StaffUser).where(StaffUser.email == email)).first()
        if existing is not None:
            raise ApiError(409, "email_taken", "That email already has a staff login.")
        u = StaffUser(
            tenant_id=ctx.tenant_id,
            staff_id=staff_id_for(s, ctx.tenant_id, name),
            name=name,
            email=email,
            role=body.role,
        )
        s.add(u)
        try:
            s.flush()
        except IntegrityError:
            s.rollback()
            raise ApiError(409, "email_taken", "That email already has a staff login.") from None
        token = new_link(s, u, "invite", clock())
        s.commit()
        link = link_url("accept", token)
        company = s.get(Tenant, ctx.tenant_id)
        sent = False
        if notifier.enabled:
            subject, text = invite_email(company.name if company else "Front desk", name, link)
            tasks.add_task(notifier.send, email, subject, text)
            sent = True
        # The link is also returned, once, so an administrator can pass it on if email is off.
        return {"staff_id": u.staff_id, "link": link, "emailed": sent}

    def set_active(s: Session, ctx: StaffCtx, staff_id: str, active: bool) -> dict:
        u = s.get(StaffUser, (ctx.tenant_id, staff_id))
        if u is None:
            raise ApiError(404, "not_found", "No such person.")
        if staff_id == ctx.staff_id and not active:
            raise ApiError(409, "not_yourself", "You cannot disable your own login.")
        u.active = active
        if not active:  # signed out everywhere at once
            s.execute(
                delete(StaffSession).where(
                    StaffSession.tenant_id == ctx.tenant_id, StaffSession.staff_id == staff_id
                )
            )
        s.commit()
        return {"staff_id": staff_id, "active": active}

    @app.post("/v1/staff/team/{staff_id}/disable")
    def disable(staff_id: str, ctx: StaffCtx = Depends(admin), s: Session = Depends(db)):
        return set_active(s, ctx, staff_id, False)

    @app.post("/v1/staff/team/{staff_id}/enable")
    def enable(staff_id: str, ctx: StaffCtx = Depends(admin), s: Session = Depends(db)):
        return set_active(s, ctx, staff_id, True)

    @app.post("/v1/staff/team/{staff_id}/resend")
    def resend(
        staff_id: str,
        tasks: BackgroundTasks,
        ctx: StaffCtx = Depends(admin),
        s: Session = Depends(db),
    ):
        u = s.get(StaffUser, (ctx.tenant_id, staff_id))
        if u is None or not u.email or u.password_hash:
            raise ApiError(404, "not_found", "Nobody is waiting on an invitation here.")
        link = link_url("accept", new_link(s, u, "invite", clock()))
        s.commit()
        company = s.get(Tenant, ctx.tenant_id)
        if notifier.enabled:
            subject, text = invite_email(company.name if company else "Front desk", u.name, link)
            tasks.add_task(notifier.send, u.email, subject, text)
        return {"link": link, "emailed": notifier.enabled}
