"""Site-visit tools.

Lifecycle:  free slot --hold_visit--> held (TTL 15 min)
            --submit_for_approval--> pending_approval (TTL 4 h, waiting for staff)
            --confirm_visit--> confirmed / --reject_visit--> rejected (slot freed)
Anything past its TTL is expired and its slot freed (release_expired_holds).

confirm_visit/reject_visit are NOT exposed to the LLM: the graph calls them
only after the human-approval interrupt resumes, and they refuse to act on
a visit that never went through `pending_approval`.
"""

from datetime import date, datetime, time, timedelta

from pydantic import BaseModel
from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from frontdesk.common.timeutil import IST
from frontdesk.db.enums import LeadStatus, SlotStatus, UnitStatus, VisitStatus
from frontdesk.db.models import Lead, Project, Slot, Unit, Visit
from frontdesk.tools._common import failure, is_stale, staleness_hours, success, utc

HOLD_TTL_MINUTES = 15
APPROVAL_TTL_MINUTES = 240
_LIVE = (VisitStatus.HELD.value, VisitStatus.PENDING_APPROVAL.value)


def release_expired_holds(db: Session, tenant_id: str, now: datetime) -> int:
    """Expire overdue held/pending visits and free their slots. Returns count."""
    slot_ids = db.scalars(
        update(Visit)
        .where(
            Visit.tenant_id == tenant_id,
            Visit.status.in_(_LIVE),
            Visit.hold_expires_at < now,
        )
        .values(status=VisitStatus.EXPIRED.value)
        .returning(Visit.slot_id)
    ).all()
    if slot_ids:
        db.execute(
            update(Slot)
            .where(
                Slot.tenant_id == tenant_id,
                Slot.id.in_(slot_ids),
                Slot.status == SlotStatus.HELD.value,
            )
            .values(status=SlotStatus.FREE.value)
        )
    return len(slot_ids)


def _bookable(now: datetime):
    """A slot a buyer could take right now, decided WITHOUT writing anything.

    Free, or held where every hold on it has already run out (nobody else is waiting on it).
    The row itself is only cleaned up later by release_expired_holds, inside a tool that
    is allowed to write (hold_visit). This keeps find_slots read-only, which is what lets a
    read-only MCP session serve it."""
    still_live = exists().where(
        Visit.tenant_id == Slot.tenant_id,
        Visit.slot_id == Slot.id,
        Visit.status.in_(_LIVE),
        or_(Visit.hold_expires_at.is_(None), Visit.hold_expires_at >= now),
    )
    return or_(
        Slot.status == SlotStatus.FREE.value,
        and_(Slot.status == SlotStatus.HELD.value, ~still_live),
    )


class SlotView(BaseModel):
    slot_id: int
    project_id: int
    project_name: str
    starts_at: datetime
    ends_at: datetime
    as_of: datetime
    stale: bool


class SlotsData(BaseModel):
    slots: list[SlotView]


def find_slots(
    db: Session,
    tenant_id: str,
    *,
    project_id: int | None = None,
    project_name: str | None = None,
    from_date: date | None = None,
    days: int = 7,
    limit: int = 6,
    now: datetime | None = None,
):
    """Free future slots for a project, earliest first."""
    now = utc(now)
    hours = staleness_hours(db, tenant_id)
    if hours is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    if project_id is None and not project_name:
        return failure("invalid_argument", "give project_id or project_name")

    q = select(Project).where(Project.tenant_id == tenant_id)
    q = (
        q.where(Project.id == project_id)
        if project_id is not None
        else q.where(Project.name.ilike(f"%{project_name.strip()}%"))
    )
    project = db.scalars(q.order_by(Project.id)).first()
    if project is None:
        return failure("project_not_found", "No matching project for this tenant")

    days = max(1, min(days, 30))
    limit = max(1, min(limit, 12))
    start_day = from_date or now.astimezone(IST).date()
    window_start = max(now, datetime.combine(start_day, time.min, tzinfo=IST))
    window_end = datetime.combine(start_day + timedelta(days=days), time.min, tzinfo=IST)

    rows = db.scalars(
        select(Slot)
        .where(
            Slot.tenant_id == tenant_id,
            Slot.project_id == project.id,
            _bookable(now),
            Slot.starts_at > window_start,
            Slot.starts_at < window_end,
        )
        .order_by(Slot.starts_at)
        .limit(limit)
    ).all()
    slots = [
        SlotView(
            slot_id=s.id,
            project_id=project.id,
            project_name=project.name,
            starts_at=s.starts_at,
            ends_at=s.ends_at,
            as_of=s.as_of,
            stale=is_stale(s.as_of, now, hours),
        )
        for s in rows
    ]
    return success(
        SlotsData(slots=slots),
        as_of=min((s.as_of for s in slots), default=None),
        stale=any(s.stale for s in slots),
    )


class VisitData(BaseModel):
    visit_id: int
    slot_id: int
    status: str
    starts_at: datetime
    hold_expires_at: datetime | None


def _visit_data(v: Visit, slot: Slot) -> VisitData:
    return VisitData(
        visit_id=v.id,
        slot_id=slot.id,
        status=v.status,
        starts_at=slot.starts_at,
        hold_expires_at=v.hold_expires_at,
    )


def hold_visit(
    db: Session,
    tenant_id: str,
    lead_id: int,
    slot_id: int,
    *,
    unit_id: int | None = None,
    ttl_minutes: int = HOLD_TTL_MINUTES,
    now: datetime | None = None,
):
    """Tentatively reserve a slot. The DB's partial unique index is the final
    arbiter against double-booking; the row lock just makes failures cleaner."""
    now = utc(now)
    hours = staleness_hours(db, tenant_id)
    if hours is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    release_expired_holds(db, tenant_id, now)

    lead = db.scalar(select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
    if lead is None:
        return failure("lead_not_found", f"No lead {lead_id} for this tenant")
    slot = db.scalar(
        select(Slot).where(Slot.tenant_id == tenant_id, Slot.id == slot_id).with_for_update()
    )
    if slot is None:
        return failure("slot_not_found", f"No slot {slot_id} for this tenant")
    if slot.starts_at <= now:
        return failure("slot_in_past", "That slot has already started")
    if slot.status != SlotStatus.FREE.value:
        return failure("slot_unavailable", "That slot is no longer free")

    if unit_id is not None:
        unit = db.scalar(select(Unit).where(Unit.tenant_id == tenant_id, Unit.id == unit_id))
        if unit is None:
            return failure("unit_not_found", f"No unit {unit_id} for this tenant")
        if unit.project_id != slot.project_id:
            return failure(
                "unit_slot_mismatch", "That unit is in a different project than the slot"
            )
        if unit.status == UnitStatus.SOLD.value:
            return failure("unit_unavailable", "That unit is sold")

    visit = Visit(
        tenant_id=tenant_id,
        lead_id=lead_id,
        slot_id=slot_id,
        unit_id=unit_id,
        status=VisitStatus.HELD.value,
        hold_expires_at=now + timedelta(minutes=ttl_minutes),
    )
    try:
        with db.begin_nested():
            db.add(visit)
            db.flush()
            slot.status = SlotStatus.HELD.value
    except IntegrityError:
        return failure("slot_unavailable", "That slot was just taken")
    return success(
        _visit_data(visit, slot), as_of=slot.as_of, stale=is_stale(slot.as_of, now, hours)
    )


def _lock_visit(db: Session, tenant_id: str, visit_id: int) -> Visit | None:
    return db.scalar(
        select(Visit).where(Visit.tenant_id == tenant_id, Visit.id == visit_id).with_for_update()
    )


def _slot_of(db: Session, v: Visit) -> Slot:
    return db.scalars(select(Slot).where(Slot.tenant_id == v.tenant_id, Slot.id == v.slot_id)).one()


def submit_for_approval(
    db: Session,
    tenant_id: str,
    visit_id: int,
    *,
    ttl_minutes: int = APPROVAL_TTL_MINUTES,
    now: datetime | None = None,
):
    """held -> pending_approval, extending the TTL to the staff response window."""
    now = utc(now)
    v = _lock_visit(db, tenant_id, visit_id)
    if v is None:
        return failure("visit_not_found", f"No visit {visit_id} for this tenant")
    if v.status != VisitStatus.HELD.value:
        return failure("invalid_state", f"Visit is {v.status}, expected held")
    if v.hold_expires_at is not None and v.hold_expires_at < now:
        release_expired_holds(db, tenant_id, now)
        return failure("hold_expired", "The hold expired; pick a slot again")
    v.status = VisitStatus.PENDING_APPROVAL.value
    v.hold_expires_at = now + timedelta(minutes=ttl_minutes)
    db.flush()
    return success(_visit_data(v, _slot_of(db, v)))


def _decide(db, tenant_id, visit_id, approved_by, approve, note, now):
    now = utc(now)
    if not approved_by or not approved_by.strip():
        return failure("approval_required", "A named staff member must approve or reject")
    v = _lock_visit(db, tenant_id, visit_id)
    if v is None:
        return failure("visit_not_found", f"No visit {visit_id} for this tenant")
    if v.status != VisitStatus.PENDING_APPROVAL.value:
        return failure("invalid_state", f"Visit is {v.status}, expected pending_approval")
    if v.hold_expires_at is not None and v.hold_expires_at < now:
        release_expired_holds(db, tenant_id, now)
        return failure("hold_expired", "The approval window expired")

    slot = _slot_of(db, v)
    v.approved_by, v.decided_at, v.note = approved_by.strip(), now, note
    v.hold_expires_at = None
    if approve:
        v.status = VisitStatus.CONFIRMED.value
        slot.status = SlotStatus.BOOKED.value
        db.execute(
            update(Lead)
            .where(Lead.tenant_id == tenant_id, Lead.id == v.lead_id)
            .values(status=LeadStatus.VISIT_BOOKED.value, updated_at=now)
        )
    else:
        v.status = VisitStatus.REJECTED.value
        slot.status = SlotStatus.FREE.value
    db.flush()
    return success(_visit_data(v, slot))


def confirm_visit(
    db: Session,
    tenant_id: str,
    visit_id: int,
    approved_by: str,
    *,
    note: str | None = None,
    now: datetime | None = None,
):
    """Staff approval. Only valid from pending_approval; requires a named approver."""
    return _decide(db, tenant_id, visit_id, approved_by, True, note, now)


def reject_visit(
    db: Session,
    tenant_id: str,
    visit_id: int,
    approved_by: str,
    *,
    note: str | None = None,
    now: datetime | None = None,
):
    """Staff rejection. Frees the slot."""
    return _decide(db, tenant_id, visit_id, approved_by, False, note, now)
