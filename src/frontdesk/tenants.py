"""Create and manage firms (tenants). Secrets are printed ONCE; only their hashes are stored.

python -m frontdesk.tenants create acme_realty "Acme Realty" \\
    --origin https://chat.example.com --contact sales@acme.example --staff "Priya Shah"
python -m frontdesk.tenants add-staff acme_realty "Rahul Khanna"
python -m frontdesk.tenants disable-staff acme_realty staff_rahul_khanna
python -m frontdesk.tenants set-origins acme_realty https://chat.example.com
python -m frontdesk.tenants rotate-site-key acme_realty
python -m frontdesk.tenants list
"""

import argparse
import re
import secrets
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.auth import sha256
from frontdesk.db.models import StaffUser, Tenant

_TENANT_ID = re.compile(r"^[a-z][a-z0-9_]{2,39}$")
_ORIGIN = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?$")
DEFAULT_HOURS = {"tz": "Asia/Kolkata", "days": "mon-sun", "open": "10:00", "close": "19:00"}
DEFAULT_BANNED = ["rera approved", "guaranteed returns", "assured returns", "best investment"]


class TenantError(ValueError):
    pass


def new_site_key() -> str:
    return "pk_" + secrets.token_urlsafe(24)


def new_staff_token() -> str:
    return "st_" + secrets.token_urlsafe(32)


def check_origins(origins: list[str]) -> list[str]:
    cleaned = [o.rstrip("/") for o in origins]
    for o in cleaned:
        if not _ORIGIN.match(o):
            raise TenantError(f"{o!r} is not an origin like https://example.com (no path)")
    return cleaned


def _get(db: Session, tenant_id: str) -> Tenant:
    t = db.get(Tenant, tenant_id)
    if t is None:
        raise TenantError(f"unknown tenant {tenant_id!r}")
    return t


def add_staff(db: Session, tenant_id: str, name: str) -> tuple[str, str]:
    """Returns (staff_id, token)."""
    _get(db, tenant_id)
    base = "staff_" + (re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "user")
    staff_id, n = base, 2
    while db.get(StaffUser, (tenant_id, staff_id)) is not None:
        staff_id, n = f"{base}_{n}", n + 1
    token = new_staff_token()
    db.add(StaffUser(tenant_id=tenant_id, staff_id=staff_id, name=name, token_hash=sha256(token)))
    db.flush()
    return staff_id, token


def invite_admin(
    db: Session, tenant_id: str, name: str, email: str, role: str = "admin"
) -> tuple[str, str]:
    """Add a person who signs in with email + password. Returns (staff_id, invitation link token).
    The link is shown once; the person chooses their own password with it."""
    from datetime import UTC, datetime

    from frontdesk.api.staff_accounts import new_link, staff_id_for

    _get(db, tenant_id)
    email = email.strip().lower()
    if not re.match(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$", email):
        raise TenantError(f"{email!r} is not an email address")
    if db.scalars(select(StaffUser).where(StaffUser.email == email)).first() is not None:
        raise TenantError(f"{email} already has a staff login")
    u = StaffUser(
        tenant_id=tenant_id,
        staff_id=staff_id_for(db, tenant_id, name),
        name=name,
        email=email,
        role=role,
    )
    db.add(u)
    db.flush()
    return u.staff_id, new_link(db, u, "invite", datetime.now(UTC))


def create_tenant(
    db: Session,
    tenant_id: str,
    name: str,
    *,
    origins: list[str],
    contact: str | None = None,
    staff: list[str] = (),
    admin_email: str | None = None,
    admin_name: str | None = None,
) -> dict:
    if not _TENANT_ID.match(tenant_id):
        raise TenantError(
            "tenant id: 3-40 chars, lowercase letters, digits, '_', starts with a letter"
        )
    if db.get(Tenant, tenant_id) is not None:
        raise TenantError(f"tenant {tenant_id!r} already exists")
    site_key = new_site_key()
    db.add(
        Tenant(
            tenant_id=tenant_id,
            name=name,
            site_key_hash=sha256(site_key),
            allowed_origins=check_origins(origins),
            handoff_contact=contact,
            office_hours=DEFAULT_HOURS,
            banned_claims=DEFAULT_BANNED,
        )
    )
    db.flush()
    out = {
        "tenant_id": tenant_id,
        "site_key": site_key,
        "staff": [(*add_staff(db, tenant_id, s), s) for s in staff],
    }
    if admin_email:
        out["invite"] = invite_admin(db, tenant_id, admin_name or name + " admin", admin_email)
    return out


def disable_staff(db: Session, tenant_id: str, staff_id: str) -> None:
    u = db.get(StaffUser, (tenant_id, staff_id))
    if u is None:
        raise TenantError(f"no staff {staff_id!r} in {tenant_id!r}")
    u.active = False
    db.flush()


def set_origins(db: Session, tenant_id: str, origins: list[str]) -> list[str]:
    t = _get(db, tenant_id)
    t.allowed_origins = check_origins(origins)
    db.flush()
    return t.allowed_origins


def set_listed(db: Session, tenant_id: str, listed: bool) -> None:
    _get(db, tenant_id).listed = listed
    db.flush()


def rotate_site_key(db: Session, tenant_id: str) -> str:
    t = _get(db, tenant_id)
    key = new_site_key()
    t.site_key_hash = sha256(key)
    db.flush()
    return key


def main(argv: list[str] | None = None) -> int:
    from frontdesk.config import get_settings
    from frontdesk.db.session import make_engine

    ap = argparse.ArgumentParser(description="Manage firms")
    ap.add_argument("--target", choices=["main", "test"], default="main")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("tenant_id")
    c.add_argument("name")
    c.add_argument(
        "--origin", action="append", default=[], help="allowed website origin; repeatable"
    )
    c.add_argument("--contact", help="email that receives visit approvals and handoffs")
    c.add_argument("--admin-email", help="invite this person as the company's first administrator")
    c.add_argument("--admin-name", help="their name (default: '<company> admin')")
    c.add_argument("--staff", action="append", default=[], help="staff member name; repeatable")
    for name, extra in (("add-staff", "name"), ("disable-staff", "staff_id")):
        p = sub.add_parser(name)
        p.add_argument("tenant_id")
        p.add_argument(extra)
    p = sub.add_parser("invite", help="invite a person to sign in with email + password")
    p.add_argument("tenant_id")
    p.add_argument("name")
    p.add_argument("email")
    p.add_argument("--role", choices=["admin", "staff"], default="staff")
    p = sub.add_parser("set-origins")
    p.add_argument("tenant_id")
    p.add_argument("origins", nargs="+")
    sub.add_parser("rotate-site-key").add_argument("tenant_id")
    p = sub.add_parser("listing", help="show or hide a firm in the public directory")
    p.add_argument("tenant_id")
    p.add_argument("state", choices=["on", "off"])
    sub.add_parser("list")
    a = ap.parse_args(argv)

    s = get_settings()
    url = s.sqlalchemy_test_url if a.target == "test" else s.sqlalchemy_url
    try:
        with Session(make_engine(url)) as db, db.begin():
            if a.cmd == "create":
                r = create_tenant(
                    db,
                    a.tenant_id,
                    a.name,
                    origins=a.origin,
                    contact=a.contact,
                    staff=a.staff,
                    admin_email=a.admin_email,
                    admin_name=a.admin_name,
                )
                print(f"Created {r['tenant_id']}. Copy these now; they are not shown again.\n")
                print(f"  site key (public):  {r['site_key']}")
                for staff_id, token, who in r["staff"]:
                    print(f"  staff token for {who} ({staff_id}):  {token}")
                if "invite" in r:
                    print(f"  invitation for {a.admin_email} (7 days, one use):")
                    print(f"    {s.dashboard_url.rstrip('/')}/staff/accept?token={r['invite'][1]}")
            elif a.cmd == "invite":
                staff_id, token = invite_admin(db, a.tenant_id, a.name, a.email, a.role)
                print(
                    f"Invited {a.email} as {staff_id} ({a.role}). Send them this link (7 days, one use):"
                )
                print(f"  {s.dashboard_url.rstrip('/')}/staff/accept?token={token}")
            elif a.cmd == "add-staff":
                staff_id, token = add_staff(db, a.tenant_id, a.name)
                print(f"Added {staff_id}. Token (shown once):  {token}")
            elif a.cmd == "disable-staff":
                disable_staff(db, a.tenant_id, a.staff_id)
                print("Disabled.")
            elif a.cmd == "set-origins":
                print("Allowed origins:", set_origins(db, a.tenant_id, a.origins))
            elif a.cmd == "listing":
                set_listed(db, a.tenant_id, a.state == "on")
                print(f"{a.tenant_id} directory listing: {a.state}")
            elif a.cmd == "rotate-site-key":
                print(
                    f"New site key (the old one stops working):  {rotate_site_key(db, a.tenant_id)}"
                )
            else:
                for t in db.scalars(select(Tenant).order_by(Tenant.tenant_id)):
                    print(f"{t.tenant_id:20} {t.name:30} origins={t.allowed_origins}")
    except TenantError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
