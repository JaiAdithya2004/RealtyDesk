"""Who is calling?

Buyer from the directory: `X-Company` names a company that chose to be listed, and the
buyer must be signed in (`X-Buyer-Token`, see api/buyers.py). The same Origin,
rate-limit and conv_id rules apply as for a site key.

Buyer (public web chat): `X-Site-Key` identifies the tenant. A site key is PUBLIC by
design (it ships in the page), so it grants almost nothing on its own: the request's
Origin must be on the tenant's allow-list, every route is rate limited, and a
conversation is reachable only by its unguessable conv_id (>= 16 chars).

Staff: `Authorization: Bearer <token>`. Only the token's sha256 is stored. The staff
identity used for approvals always comes from the token, never from a request body.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.db.models import StaffSession, StaffUser, Tenant


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}


@dataclass(frozen=True)
class BuyerCtx:
    tenant_id: str
    # Contact details of a signed-in buyer; None on a company's own embedded chat.
    contact: dict | None = None


@dataclass(frozen=True)
class StaffCtx:
    tenant_id: str
    staff_id: str
    name: str
    token_hash: str
    role: str = "staff"


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def authenticate_buyer(
    db: Session, site_key: str | None, origin: str | None, company: str | None = None
) -> BuyerCtx:
    found = select(Tenant.tenant_id, Tenant.allowed_origins)
    if site_key:
        t = db.execute(found.where(Tenant.site_key_hash == sha256(site_key))).first()
        if t is None:
            raise ApiError(401, "invalid_site_key", "Unknown site key.")
    elif company:
        t = db.execute(found.where(Tenant.tenant_id == company, Tenant.listed.is_(True))).first()
        if t is None:
            raise ApiError(401, "unknown_company", "This company is not listed.")
    else:
        raise ApiError(401, "invalid_site_key", "Missing X-Site-Key header.")
    # Browsers always send Origin on cross-origin calls; server-to-server calls omit it.
    if origin is not None and origin not in (t.allowed_origins or []):
        raise ApiError(403, "origin_not_allowed", "This origin may not use this site key.")
    return BuyerCtx(t.tenant_id)


SESSION_PREFIX = "ss_"


def _now() -> datetime:
    return datetime.now(UTC)


def authenticate_staff(
    db: Session, authorization: str | None, now: datetime | None = None
) -> StaffCtx:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(
            401,
            "invalid_token",
            "Send 'Authorization: Bearer <token>'.",
            {"WWW-Authenticate": "Bearer"},
        )
    digest = sha256(token.strip())
    if token.strip().startswith(SESSION_PREFIX):  # a browser session from email + password
        u = db.scalars(
            select(StaffUser)
            .join(
                StaffSession,
                (StaffSession.tenant_id == StaffUser.tenant_id)
                & (StaffSession.staff_id == StaffUser.staff_id),
            )
            .where(StaffSession.token_hash == digest, StaffSession.expires_at > (now or _now()))
        ).first()
    else:  # a long access token, for scripts and the command line
        u = db.scalars(select(StaffUser).where(StaffUser.token_hash == digest)).first()
    if u is None or not u.active:
        raise ApiError(
            401,
            "invalid_token",
            "Unknown, expired or disabled login.",
            {"WWW-Authenticate": "Bearer"},
        )
    return StaffCtx(u.tenant_id, u.staff_id, u.name, digest, u.role)
