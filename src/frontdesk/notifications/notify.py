"""Email the sales desk when a visit is booked or cancelled, or a buyer needs a human.

Sending is done by application code, never by the model: there is no email tool in
the registry, the recipient is the tenant's `handoff_contact`, and the text is a
fixed template. Nothing a buyer types is put in the email, so a chat message cannot
choose who gets mail or what it says. Details stay behind the staff login.

Delivery goes through Composio (Gmail). Without keys every notice is a no-op.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db.models import Handoff, Lead, Project, Slot, Tenant, Visit
from frontdesk.engine import templates
from frontdesk.tools.my_visits import owned_by

log = logging.getLogger("frontdesk.notifications.notify")
COMPOSIO_URL = "https://backend.composio.dev/api/v3.1/tools/execute/GMAIL_SEND_EMAIL"


class Notifier(Protocol):
    enabled: bool

    def send(self, to: str, subject: str, body: str, tenant_id: str | None = None) -> bool: ...


class NoopNotifier:
    enabled = False

    def send(self, to: str, subject: str, body: str, tenant_id: str | None = None) -> bool:
        return False


class ComposioNotifier:
    enabled = True

    def __init__(
        self,
        api_key: str,
        user_id: str,
        connected_account_id: str = "",
        client: httpx.Client | None = None,
        own_mailbox: Callable[[str], tuple[str, str] | None] | None = None,
    ):
        self._key = api_key
        self._user_id = user_id
        self._account = connected_account_id
        self._client = client or httpx.Client(timeout=15)
        # (tenant id) -> (composio user id, connected account id) of that company's own Gmail
        self._own = own_mailbox

    def send(self, to: str, subject: str, body: str, tenant_id: str | None = None) -> bool:
        """Best effort: a failed email is logged and never breaks the chat. A company that
        connected its own Gmail sends from it; everyone else uses the shared sender."""
        user_id, account = self._user_id, self._account
        if tenant_id and self._own:
            try:
                own = self._own(tenant_id)
            except Exception:
                log.warning("could not look up the company mailbox", exc_info=True)
                own = None
            if own:
                user_id, account = own
        payload = {
            "user_id": user_id,
            "arguments": {"recipient_email": to, "subject": subject, "body": body},
        }
        if account:
            payload["connected_account_id"] = account
        try:
            r = self._client.post(COMPOSIO_URL, json=payload, headers={"x-api-key": self._key})
            r.raise_for_status()
            # Composio answers 200 even when the tool itself failed.
            if not r.json().get("successful"):
                log.warning("email not sent: provider reported failure")
                return False
        except (httpx.HTTPError, ValueError) as e:
            # Type and status only: error bodies can echo the recipient address.
            status = getattr(getattr(e, "response", None), "status_code", None)
            log.warning("email not sent: %s status=%s", type(e).__name__, status)
            return False
        return True


def get_notifier(
    cfg: Settings, own_mailbox: Callable[[str], tuple[str, str] | None] | None = None
) -> Notifier:
    if cfg.composio_api_key and cfg.composio_user_id:
        return ComposioNotifier(
            cfg.composio_api_key,
            cfg.composio_user_id,
            cfg.composio_connected_account_id,
            own_mailbox=own_mailbox,
        )
    return NoopNotifier()


# ------------------------------------------------------------- what needs a human
@dataclass(frozen=True)
class Waiting:
    """Items on one conversation that staff should hear about."""

    visits: frozenset[int] = frozenset()
    handoffs: frozenset[int] = frozenset()


def waiting_on_staff(
    db: Session, tenant_id: str, thread_id: str, account: str | None = None
) -> Waiting:
    """Includes a signed-in buyer's visits from earlier chats, since they can cancel those."""
    visits = db.scalars(
        select(Visit.id)
        .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
        .where(
            Visit.tenant_id == tenant_id,
            owned_by(thread_id, account),
            Visit.status.in_(("pending_approval", "confirmed")),
        )
    ).all()
    handoffs = db.scalars(
        select(Handoff.id).where(
            Handoff.tenant_id == tenant_id,
            Handoff.thread_id == thread_id,
            Handoff.status == "open",
        )
    ).all()
    return Waiting(frozenset(visits), frozenset(handoffs))


def messages_for(
    db: Session, tenant_id: str, before: Waiting, after: Waiting, dashboard_url: str
) -> list[tuple[str, str, str]]:
    """(to, subject, body) for each item that appeared between `before` and `after`."""
    new_visits = sorted(after.visits - before.visits)
    new_handoffs = sorted(after.handoffs - before.handoffs)
    gone = sorted(before.visits - after.visits)
    if not (new_visits or new_handoffs or gone):
        return []
    tenant = db.get(Tenant, tenant_id)
    to = (tenant.handoff_contact or "").strip() if tenant else ""
    if "@" not in to:
        return []
    base = dashboard_url.rstrip("/")
    out = []
    for vid in gone:
        status, starts, project = db.execute(
            select(Visit.status, Slot.starts_at, Project.name)
            .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
            .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
            .where(Visit.tenant_id == tenant_id, Visit.id == vid)
        ).one()
        if status == "cancelled":
            out.append(
                (
                    to,
                    f"[{tenant.name}] Site visit cancelled: {project}",
                    f"A buyer cancelled this visit, so the time is free again.\n\n"
                    f"{project}\n{templates.when(starts)}\n\n"
                    f"See your calendar: {base}/staff/visits\n",
                )
            )
    for vid in new_visits:
        status, starts, project = db.execute(
            select(Visit.status, Slot.starts_at, Project.name)
            .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
            .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
            .where(Visit.tenant_id == tenant_id, Visit.id == vid)
        ).one()
        if status == "confirmed":
            out.append(
                (
                    to,
                    f"[{tenant.name}] Site visit booked: {project}",
                    f"A site visit was booked.\n\n{project}\n{templates.when(starts)}\n\n"
                    f"See who is coming: {base}/staff/visits\n",
                )
            )
            continue
        out.append(
            (
                to,
                f"[{tenant.name}] Site visit #{vid} needs approval",
                f"A buyer has asked for a site visit and is waiting for your decision.\n"
                f"The slot is only held for a limited time.\n\n"
                f"Review it: {base}/staff/approvals\n",
            )
        )
    for hid in new_handoffs:
        out.append(
            (
                to,
                f"[{tenant.name}] Buyer needs a person (handoff #{hid})",
                f"The assistant has passed a conversation to your team.\n\n"
                f"Open it: {base}/staff/handoffs\n",
            )
        )
    return out
