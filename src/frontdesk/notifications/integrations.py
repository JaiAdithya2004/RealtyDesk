"""Let each company connect its own Gmail and Google Calendar, through Composio.

The company clicks "Connect", signs in with Google on Composio's page, and comes back.
Google's tokens stay at Composio; we keep only the ids needed to use the connection.

- Gmail: our alerts, reminders and follow-ups to that company's desk and buyers are sent
  from the company's own mailbox. A company that has not connected falls back to the shared
  sender, if there is one.
- Calendar: every confirmed visit becomes an event in the company's own calendar, and the
  event is removed if the visit is cancelled or moved. Application code does this, never
  the model, and the text is fixed: only the project, the time and the buyer's first name.

Everything here is best effort. A broken connection is logged and never stops a chat.
"""

import logging
from datetime import datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.common.timeutil import IST
from frontdesk.config import Settings
from frontdesk.db.models import Lead, Project, Slot, Tenant, TenantConnection, Visit

log = logging.getLogger("frontdesk.notifications.integrations")

API = "https://backend.composio.dev/api/v3.1"
KINDS = ("gmail", "calendar")
SLUGS = {
    "gmail_send": "GMAIL_SEND_EMAIL",
    "event_create": "GOOGLECALENDAR_CREATE_EVENT",
    "event_delete": "GOOGLECALENDAR_DELETE_EVENT",
}


class IntegrationError(Exception):
    """Shown to staff as is, so keep the wording plain."""


def user_id_for(tenant_id: str) -> str:
    """Composio groups a person's connections under a user id; one per company."""
    return f"company-{tenant_id}"


class Composio:
    def __init__(self, api_key: str, client: httpx.Client | None = None):
        self._headers = {"x-api-key": api_key}
        self._client = client or httpx.Client(timeout=20)

    def link(self, auth_config_id: str, user_id: str, callback_url: str) -> tuple[str, str]:
        """Start a sign-in. Returns (page to send the person to, connected account id)."""
        try:
            r = self._client.post(
                f"{API}/connected_accounts/link",
                json={
                    "auth_config_id": auth_config_id,
                    "user_id": user_id,
                    "callback_url": callback_url,
                },
                headers=self._headers,
            )
            r.raise_for_status()
            data = r.json()
            return data["redirect_url"], data["connected_account_id"]
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.warning("connect link failed: %s", type(e).__name__)
            raise IntegrationError("Could not start the connection. Try again in a moment.") from e

    def status(self, account_id: str) -> str | None:
        try:
            r = self._client.get(f"{API}/connected_accounts/{account_id}", headers=self._headers)
            r.raise_for_status()
            return str(r.json().get("status") or "").upper() or None
        except (httpx.HTTPError, ValueError):
            return None

    def delete(self, account_id: str) -> None:
        try:
            self._client.delete(f"{API}/connected_accounts/{account_id}", headers=self._headers)
        except httpx.HTTPError:
            log.warning("could not delete the connection at the provider")

    def execute(self, slug: str, user_id: str, account_id: str, arguments: dict) -> dict | None:
        """The tool's data when it worked, otherwise None."""
        try:
            r = self._client.post(
                f"{API}/tools/execute/{slug}",
                json={
                    "user_id": user_id,
                    "connected_account_id": account_id,
                    "arguments": arguments,
                },
                headers=self._headers,
            )
            r.raise_for_status()
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            log.warning("%s failed: %s status=%s", slug, type(e).__name__, status)
            return None
        if not body.get("successful"):
            log.warning("%s failed: provider reported failure", slug)
            return None
        return body.get("data") or {}


# ------------------------------------------------------------------ connections
def auth_config(cfg: Settings, kind: str) -> str:
    return (
        cfg.composio_gmail_auth_config_id
        if kind == "gmail"
        else cfg.composio_calendar_auth_config_id
    )


def available(cfg: Settings) -> dict[str, bool]:
    """Which connections this server can offer (needs Composio keys + an auth config for each)."""
    return {k: bool(cfg.composio_api_key and auth_config(cfg, k)) for k in KINDS}


def get_connection(db: Session, tenant_id: str, kind: str) -> TenantConnection | None:
    return db.get(TenantConnection, (tenant_id, kind))


def active_connection(db: Session, tenant_id: str, kind: str) -> tuple[str, str] | None:
    """(composio user id, connected account id) once the company has finished connecting."""
    c = get_connection(db, tenant_id, kind)
    if c is None or c.status != "active":
        return None
    return c.composio_user_id, c.composio_account_id


def start_connect(
    db: Session, api: Composio, cfg: Settings, tenant_id: str, kind: str, callback_url: str
) -> str:
    if kind not in KINDS:
        raise IntegrationError("Unknown connection.")
    if not available(cfg)[kind]:
        raise IntegrationError("This connection is not switched on for this server yet.")
    user_id = user_id_for(tenant_id)
    redirect, account_id = api.link(auth_config(cfg, kind), user_id, callback_url)
    old = get_connection(db, tenant_id, kind)
    if old is not None:
        db.delete(old)
        db.flush()
    db.add(
        TenantConnection(
            tenant_id=tenant_id,
            kind=kind,
            composio_user_id=user_id,
            composio_account_id=account_id,
            status="pending",
        )
    )
    return redirect


def refresh(db: Session, api: Composio, tenant_id: str, now: datetime) -> dict[str, str]:
    """Check pending connections with Composio. Returns {kind: 'active'|'pending'} for what exists."""
    out = {}
    for kind in KINDS:
        c = get_connection(db, tenant_id, kind)
        if c is None:
            continue
        if c.status == "pending" and api.status(c.composio_account_id) == "ACTIVE":
            c.status, c.connected_at = "active", now
        out[kind] = c.status
    return out


def disconnect(db: Session, api: Composio, tenant_id: str, kind: str) -> None:
    c = get_connection(db, tenant_id, kind)
    if c is None:
        return
    account_id = c.composio_account_id
    db.delete(c)
    db.flush()
    api.delete(account_id)


# --------------------------------------------------------------------- calendar
def _event_args(starts: datetime, ends: datetime, project: str, buyer: str, company: str) -> dict:
    local = starts.astimezone(IST).replace(tzinfo=None)
    end_local = ends.astimezone(IST).replace(tzinfo=None)
    return {
        "calendar_id": "primary",
        "summary": f"Site visit: {project}",
        "description": f"Booked through the {company} assistant. Buyer: {buyer}.",
        "start_datetime": local.isoformat(timespec="seconds"),
        "end_datetime": end_local.isoformat(timespec="seconds"),
        "timezone": "Asia/Kolkata",
        "send_updates": "none",
    }


def _event_id(data: dict) -> str | None:
    """Composio nests the created event; accept the shapes it is known to use."""
    for node in (data, data.get("response_data"), (data.get("data") or {}).get("response_data")):
        if isinstance(node, dict) and isinstance(node.get("id"), str):
            return node["id"]
    return None


def sync_calendar(db: Session, api: Composio, tenant_id: str, now: datetime) -> dict[str, int]:
    """Make the company's Google Calendar match its visits: add events for confirmed visits
    that have none, remove events for visits that are no longer confirmed. Safe to repeat."""
    conn = active_connection(db, tenant_id, "calendar")
    if conn is None:
        return {"added": 0, "removed": 0}
    user_id, account_id = conn
    company = db.scalar(select(Tenant.name).where(Tenant.tenant_id == tenant_id)) or "company"
    added = removed = 0
    gone = db.execute(
        select(Visit).where(
            Visit.tenant_id == tenant_id,
            Visit.gcal_event_id.is_not(None),
            Visit.status != "confirmed",
        )
    ).scalars()
    for v in list(gone):
        if api.execute(
            SLUGS["event_delete"], user_id, account_id,
            {"calendar_id": "primary", "event_id": v.gcal_event_id, "send_updates": "none"},
        ) is not None:  # fmt: skip
            v.gcal_event_id = None
            removed += 1
    new = db.execute(
        select(Visit, Slot, Project.name, Lead.name)
        .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
        .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
        .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
        .where(
            Visit.tenant_id == tenant_id,
            Visit.status == "confirmed",
            Visit.gcal_event_id.is_(None),
            Slot.ends_at > now - timedelta(hours=1),
        )
    ).all()
    for v, slot, project, buyer in new:
        first = (buyer or "").split()[0] if (buyer or "").strip() else "a buyer"
        data = api.execute(
            SLUGS["event_create"], user_id, account_id,
            _event_args(slot.starts_at, slot.ends_at, project, first, company),
        )  # fmt: skip
        event_id = _event_id(data) if data is not None else None
        if event_id:
            v.gcal_event_id = event_id
            added += 1
    return {"added": added, "removed": removed}
