"""Delete a buyer's data, within the promised number of days.

A request is a countdown: it is recorded with a due date (`deletion_days`, 30 by default),
follow-ups stop and the chat pauses at once, staff can erase earlier, and a timer erases
whatever is due. The buyer can cancel until it is done.

Erasing removes, for each chat: the lead, its visits (a held or booked time is given back),
briefs, handoffs, follow-ups, every message, the home-viewing events, guard events, the AI's
saved conversation state, and the agreement record. For an account it also removes the
account and its sign-ins. What stays is the request itself with its date and counts, but
no name, number, email, chat id or text.
"""

import logging
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db.enums import ACTIVE_VISIT_STATUSES, SlotStatus
from frontdesk.db.models import (
    Buyer,
    Consent,
    DeletionRequest,
    FollowUp,
    GuardEvent,
    Handoff,
    Lead,
    LeadBrief,
    Message,
    Slot,
    UnitEvent,
    Visit,
)
from frontdesk.tools.my_visits import ACCOUNT_KEY

log = logging.getLogger("frontdesk.privacy")
_ACTIVE = [s.value for s in ACTIVE_VISIT_STATUSES]


def _pending_chat(db: Session, tenant_id: str, thread_id: str) -> DeletionRequest | None:
    return db.scalar(
        select(DeletionRequest).where(
            DeletionRequest.status == "pending",
            DeletionRequest.scope == "chat",
            DeletionRequest.tenant_id == tenant_id,
            DeletionRequest.thread_id == thread_id,
        )
    )


def request_chat(
    db: Session, tenant_id: str, thread_id: str, by: str, now: datetime, cfg: Settings
) -> DeletionRequest:
    """Ask for one conversation to be deleted. Asking twice gives back the first request."""
    existing = _pending_chat(db, tenant_id, thread_id)
    if existing is not None:
        return existing
    req = DeletionRequest(
        scope="chat",
        tenant_id=tenant_id,
        thread_id=thread_id,
        requested_by=by,
        requested_at=now,
        due_at=now + timedelta(days=cfg.deletion_days),
    )
    try:
        with db.begin_nested():
            db.add(req)
            db.flush()
    except IntegrityError:  # two requests at once: the other one won
        return _pending_chat(db, tenant_id, thread_id)  # type: ignore[return-value]
    return req


def account_threads(db: Session, email: str) -> list[tuple[str, str]]:
    rows = db.execute(
        select(Lead.tenant_id, Lead.thread_id).where(
            Lead.facts[ACCOUNT_KEY].astext == email.lower()
        )
    ).all()
    return [(t, th) for t, th in rows]


def request_account(
    db: Session, buyer: Buyer, by: str, now: datetime, cfg: Settings
) -> DeletionRequest:
    """Ask for the account and every chat made with it to be deleted. Each company with a
    chat from this account gets its own request, so it sees what is coming."""
    existing = db.scalar(
        select(DeletionRequest).where(
            DeletionRequest.status == "pending",
            DeletionRequest.scope == "account",
            DeletionRequest.buyer_id == buyer.id,
        )
    )
    if existing is not None:
        return existing
    req = DeletionRequest(
        scope="account",
        buyer_id=buyer.id,
        requested_by=by,
        requested_at=now,
        due_at=now + timedelta(days=cfg.deletion_days),
    )
    db.add(req)
    db.flush()
    for tenant_id, thread_id in account_threads(db, buyer.email):
        request_chat(db, tenant_id, thread_id, by, now, cfg)
    return req


def _cancel(req: DeletionRequest) -> None:
    req.status, req.thread_id, req.buyer_id = "cancelled", None, None


def cancel_chat(db: Session, tenant_id: str, thread_id: str) -> bool:
    req = _pending_chat(db, tenant_id, thread_id)
    if req is None:
        return False
    _cancel(req)
    return True


def cancel_account(db: Session, buyer: Buyer) -> bool:
    req = db.scalar(
        select(DeletionRequest).where(
            DeletionRequest.status == "pending",
            DeletionRequest.scope == "account",
            DeletionRequest.buyer_id == buyer.id,
        )
    )
    if req is None:
        return False
    _cancel(req)
    for tenant_id, thread_id in account_threads(db, buyer.email):
        cancel_chat(db, tenant_id, thread_id)
    return True


# ------------------------------------------------------------------- doing it
def _erase_thread(db: Session, tenant_id: str, thread_id: str) -> Counter:
    done: Counter = Counter()

    def gone(name: str, stmt) -> None:
        done[name] += db.execute(stmt).rowcount or 0

    lead = db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.thread_id == thread_id))
    if lead is not None:
        held = db.scalars(
            select(Visit.slot_id).where(
                Visit.tenant_id == tenant_id, Visit.lead_id == lead.id, Visit.status.in_(_ACTIVE)
            )
        ).all()
        if held:  # give the time back to everyone else
            db.execute(
                update(Slot)
                .where(
                    Slot.tenant_id == tenant_id,
                    Slot.id.in_(held),
                    Slot.status.in_([SlotStatus.HELD.value, SlotStatus.BOOKED.value]),
                )
                .values(status=SlotStatus.FREE.value)
            )
        gone(
            "follow_ups",
            delete(FollowUp).where(FollowUp.tenant_id == tenant_id, FollowUp.lead_id == lead.id),
        )
        gone(
            "briefs",
            delete(LeadBrief).where(LeadBrief.tenant_id == tenant_id, LeadBrief.lead_id == lead.id),
        )
        gone("visits", delete(Visit).where(Visit.tenant_id == tenant_id, Visit.lead_id == lead.id))
    gone(
        "handoffs",
        delete(Handoff).where(
            Handoff.tenant_id == tenant_id,
            (Handoff.thread_id == thread_id) | (Handoff.lead_id == (lead.id if lead else -1)),
        ),
    )
    if lead is not None:
        gone("leads", delete(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead.id))
    gone(
        "messages",
        delete(Message).where(Message.tenant_id == tenant_id, Message.thread_id == thread_id),
    )
    gone(
        "viewing_events",
        delete(UnitEvent).where(UnitEvent.tenant_id == tenant_id, UnitEvent.thread_id == thread_id),
    )
    gone(
        "guard_events",
        delete(GuardEvent).where(
            GuardEvent.tenant_id == tenant_id, GuardEvent.thread_id == thread_id
        ),
    )
    gone(
        "agreements",
        delete(Consent).where(Consent.tenant_id == tenant_id, Consent.thread_id == thread_id),
    )
    return done


def erase(db: Session, saver, request_id: int, by: str, now: datetime) -> dict | None:
    """Carry out one pending request. Returns what was removed, or None if it was not pending
    (already done, cancelled, or another worker has it)."""
    req = db.scalar(
        select(DeletionRequest)
        .where(DeletionRequest.id == request_id, DeletionRequest.status == "pending")
        .with_for_update(skip_locked=True)
    )
    if req is None:
        return None
    buyer = db.get(Buyer, req.buyer_id) if req.scope == "account" and req.buyer_id else None
    if req.scope == "account":
        threads = account_threads(db, buyer.email) if buyer else []
    else:
        threads = [(req.tenant_id, req.thread_id)]
    # The AI's saved conversation first: it can be repeated safely, and if it fails the
    # request stays pending and is tried again, so nothing is half-deleted and forgotten.
    if saver is not None:
        for _, thread_id in threads:
            saver.delete_thread(thread_id)
    done: Counter = Counter()
    for tenant_id, thread_id in threads:
        done.update(_erase_thread(db, tenant_id, thread_id))
        other = _pending_chat(db, tenant_id, thread_id)
        if other is not None and other.id != req.id:  # the per-company request of an account
            other.status, other.completed_at, other.completed_by = "completed", now, by
            other.thread_id, other.summary = None, {}
    if buyer is not None:
        db.execute(delete(Consent).where(Consent.buyer_id == buyer.id))
        db.delete(buyer)  # sign-ins go with it (ON DELETE CASCADE)
        done["account"] += 1
    req.status, req.completed_at, req.completed_by = "completed", now, by
    req.thread_id = req.buyer_id = None
    req.summary = dict(done)
    db.flush()
    return dict(done)


def run_due(factory: Callable[[], Session], saver, now: datetime) -> int:
    """Erase every request that has reached its due date. One failure never stops the rest."""
    with factory() as s:
        ids = s.scalars(
            select(DeletionRequest.id)
            .where(DeletionRequest.status == "pending", DeletionRequest.due_at <= now)
            .order_by(DeletionRequest.due_at)
        ).all()
    done = 0
    for rid in ids:
        try:
            with factory() as s, s.begin():
                if erase(s, saver, rid, "system", now) is not None:
                    done += 1
        except Exception:
            log.exception("erasure failed; it will be tried again", extra={"request": rid})
    return done
