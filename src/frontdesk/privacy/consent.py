"""Who agreed to what, and whether we may use their details right now.

A visitor agrees once per chat. A signed-in buyer agrees once for their account, which
covers every company they chat with. An agreement to an older version of the notice no
longer counts. Follow-up messages are a separate, optional yes (off unless they ticked it).
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db.models import Buyer, Consent, DeletionRequest, Lead
from frontdesk.privacy import notice
from frontdesk.tools.my_visits import ACCOUNT_KEY


def buyer_id_for(db: Session, email: str | None) -> int | None:
    if not email:
        return None
    return db.scalar(select(Buyer.id).where(Buyer.email == email.lower()))


def current(db: Session, tenant_id: str, thread_id: str, buyer_id: int | None) -> Consent | None:
    """The agreement that covers this chat, if it is for the current notice."""
    v = notice.version()
    if buyer_id is not None:
        c = db.scalar(select(Consent).where(Consent.buyer_id == buyer_id))
        if c is not None and c.notice_version == v:
            return c
    c = db.scalar(
        select(Consent).where(Consent.tenant_id == tenant_id, Consent.thread_id == thread_id)
    )
    return c if c is not None and c.notice_version == v else None


def record(
    db: Session,
    tenant_id: str,
    thread_id: str,
    buyer_id: int | None,
    followups: bool,
    now: datetime,
) -> Consent:
    """Save (or renew) an agreement: on the account when signed in, else on the chat."""
    if buyer_id is not None:
        c = db.scalar(select(Consent).where(Consent.buyer_id == buyer_id))
        if c is None:
            c = Consent(buyer_id=buyer_id)
            db.add(c)
    else:
        c = db.scalar(
            select(Consent).where(Consent.tenant_id == tenant_id, Consent.thread_id == thread_id)
        )
        if c is None:
            c = Consent(tenant_id=tenant_id, thread_id=thread_id)
            db.add(c)
    c.notice_version, c.followups, c.given_at = notice.version(), followups, now
    db.flush()
    return c


def pending_deletion(
    db: Session, tenant_id: str, thread_id: str, buyer_id: int | None
) -> DeletionRequest | None:
    q = select(DeletionRequest).where(DeletionRequest.status == "pending")
    chat = db.scalar(
        q.where(DeletionRequest.tenant_id == tenant_id, DeletionRequest.thread_id == thread_id)
    )
    if chat or buyer_id is None:
        return chat
    return db.scalar(
        q.where(DeletionRequest.buyer_id == buyer_id, DeletionRequest.scope == "account")
    )


def followups_ok(db: Session, lead: Lead, cfg: Settings) -> bool:
    """May we send this lead a follow-up? They must have agreed to follow-ups, and must not
    have asked for their data to be deleted. With consent turned off (tests, demos) it is yes."""
    if not cfg.consent_required:
        return True
    account = (lead.facts or {}).get(ACCOUNT_KEY)
    buyer_id = buyer_id_for(db, account)
    if pending_deletion(db, lead.tenant_id, lead.thread_id, buyer_id) is not None:
        return False
    c = current(db, lead.tenant_id, lead.thread_id, buyer_id)
    return bool(c and c.followups)
