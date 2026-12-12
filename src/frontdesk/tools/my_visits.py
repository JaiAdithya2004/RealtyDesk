"""A buyer's own visits: see them, cancel one, move one.

"Own" means booked in this conversation, or by the same signed-in account. ``thread_id``
and ``account`` are supplied by the engine from the request, never by the model or from
anything the buyer types, so naming someone else's visit id or email gets nothing.
"""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from frontdesk.db.enums import LeadStatus, SlotStatus, VisitStatus
from frontdesk.db.models import Lead, Project, Slot, Visit
from frontdesk.engine.templates import when
from frontdesk.tools._common import failure, success, utc
from frontdesk.tools.visits import hold_visit

ACCOUNT_KEY = "account"  # key in Lead.facts, set by the engine for signed-in buyers


def owned_by(thread_id: str, account: str | None):
    """SQL condition on Lead: does it belong to whoever is chatting?"""
    same_chat = Lead.thread_id == thread_id
    if not account:
        return same_chat
    return or_(same_chat, Lead.facts[ACCOUNT_KEY].astext == account)


class MyVisit(BaseModel):
    visit_id: int
    project_id: int
    project_name: str
    starts_at: datetime
    when: str  # ready to show, in Indian time
    status: str


class MyVisitsData(BaseModel):
    visits: list[MyVisit]


def _upcoming(db: Session, tenant_id: str, thread_id: str, account: str | None, now: datetime):
    return db.execute(
        select(Visit, Slot, Project)
        .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
        .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
        .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
        .where(
            Visit.tenant_id == tenant_id,
            Visit.status == VisitStatus.CONFIRMED.value,
            Slot.starts_at > now,
            owned_by(thread_id, account),
        )
        .order_by(Slot.starts_at)
    ).all()


def list_my_visits(
    db: Session,
    tenant_id: str,
    thread_id: str,
    account: str | None = None,
    *,
    now: datetime | None = None,
):
    """The buyer's upcoming booked visits."""
    now = utc(now)
    return success(
        MyVisitsData(
            visits=[
                MyVisit(
                    visit_id=v.id,
                    project_id=p.id,
                    project_name=p.name,
                    starts_at=slot.starts_at,
                    when=when(slot.starts_at),
                    status=v.status,
                )
                for v, slot, p in _upcoming(db, tenant_id, thread_id, account, now)
            ]
        )
    )


def _find(db, tenant_id, thread_id, account, visit_id, now):
    return next(
        (r for r in _upcoming(db, tenant_id, thread_id, account, now) if r[0].id == visit_id),
        None,
    )


_NOT_YOURS = ("visit_not_found", "No upcoming booked visit with that id for this buyer")


class CancelledData(BaseModel):
    visit_id: int
    project_name: str
    when: str


def release_visit(db: Session, tenant_id: str, visit_id: int, note: str) -> None:
    """Cancel a booked visit and free its time. The caller has checked ownership."""
    v = db.scalars(
        select(Visit).where(Visit.tenant_id == tenant_id, Visit.id == visit_id).with_for_update()
    ).one()
    if v.status != VisitStatus.CONFIRMED.value:
        return
    v.status, v.note = VisitStatus.CANCELLED.value, note
    slot = db.scalars(select(Slot).where(Slot.tenant_id == tenant_id, Slot.id == v.slot_id)).one()
    slot.status = SlotStatus.FREE.value
    db.flush()
    lead = db.scalars(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == v.lead_id)).one()
    still_booked = db.scalar(
        select(Visit.id).where(
            Visit.tenant_id == tenant_id,
            Visit.lead_id == lead.id,
            Visit.status == VisitStatus.CONFIRMED.value,
        )
    )
    if not still_booked and lead.status == LeadStatus.VISIT_BOOKED.value:
        lead.status = LeadStatus.QUALIFIED.value
    db.flush()


def cancel_visit(
    db: Session,
    tenant_id: str,
    thread_id: str,
    account: str | None = None,
    *,
    visit_id: int,
    now: datetime | None = None,
):
    """Cancel one of the buyer's own visits."""
    now = utc(now)
    found = _find(db, tenant_id, thread_id, account, visit_id, now)
    if found is None:
        return failure(*_NOT_YOURS)
    _, slot, project = found
    release_visit(db, tenant_id, visit_id, "cancelled by buyer")
    return success(
        CancelledData(visit_id=visit_id, project_name=project.name, when=when(slot.starts_at))
    )


class MovedData(BaseModel):
    visit_id: int  # the new visit, held until the system confirms it
    replaces_visit_id: int
    slot_id: int
    status: str
    starts_at: datetime


def reschedule_visit(
    db: Session,
    tenant_id: str,
    thread_id: str,
    account: str | None = None,
    lead_id: int | None = None,
    *,
    visit_id: int,
    slot_id: int,
    now: datetime | None = None,
):
    """Hold a new time for one of the buyer's visits. The old one is only cancelled after
    the new one is confirmed, so a buyer never ends up with neither."""
    now = utc(now)
    if _find(db, tenant_id, thread_id, account, visit_id, now) is None:
        return failure(*_NOT_YOURS)
    held = hold_visit(db, tenant_id, lead_id, slot_id, now=now)
    if not held.ok:
        return held
    return success(
        MovedData(
            visit_id=held.data.visit_id,
            replaces_visit_id=visit_id,
            slot_id=slot_id,
            status=held.data.status,
            starts_at=held.data.starts_at,
        )
    )
