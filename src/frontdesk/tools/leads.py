import re
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.db.enums import HandoffReason, HandoffStatus, Lang, LeadStatus
from frontdesk.db.models import FollowUp, Handoff, Lead
from frontdesk.tools._common import failure, staleness_hours, success, utc

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NO_FOLLOWUPS = "no_followups"  # in Lead.facts once the buyer asked us to stop
_FIELDS = {
    "name", "phone", "email", "lang", "budget_min_inr", "budget_max_inr",
    "bhk", "locality_pref", "timeline",
}  # fmt: skip


def normalise_indian_phone(raw: str) -> str | None:
    """'98765 43210' / '+91-98765-43210' / '09876543210' -> '+919876543210', else None."""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return f"+91{digits}" if re.fullmatch(r"[6-9]\d{9}", digits) else None


class LeadData(BaseModel):
    lead_id: int
    created: bool


def save_lead(
    db: Session,
    tenant_id: str,
    thread_id: str,
    *,
    facts: dict | None = None,
    now: datetime | None = None,
    **fields,
):
    """Create or update the lead for a conversation. None values never overwrite
    what we already know; `facts` is merged into the free-form facts blob."""
    now = utc(now)
    if staleness_hours(db, tenant_id) is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    unknown = set(fields) - _FIELDS
    if unknown:
        return failure("invalid_argument", f"unknown fields: {sorted(unknown)}")
    fields = {k: v for k, v in fields.items() if v is not None}

    if "phone" in fields:
        phone = normalise_indian_phone(fields["phone"])
        if phone is None:
            return failure("invalid_phone", "Not a valid Indian mobile number")
        fields["phone"] = phone
    if "email" in fields and not _EMAIL.match(fields["email"]):
        return failure("invalid_email", "Not a valid email address")
    if "lang" in fields and fields["lang"] not in {x.value for x in Lang}:
        return failure("invalid_argument", "lang must be en, hinglish or hi-deva")
    if "bhk" in fields and not 1 <= fields["bhk"] <= 6:
        return failure("invalid_argument", "bhk must be between 1 and 6")
    for k in ("budget_min_inr", "budget_max_inr"):
        if k in fields and fields[k] <= 0:
            return failure("invalid_argument", f"{k} must be positive")

    lead = db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.thread_id == thread_id))
    created = lead is None
    if created:
        lead = Lead(tenant_id=tenant_id, thread_id=thread_id, status=LeadStatus.NEW.value)
        db.add(lead)
    lo = fields.get("budget_min_inr", lead.budget_min_inr)
    hi = fields.get("budget_max_inr", lead.budget_max_inr)
    if lo is not None and hi is not None and lo > hi:
        if created:
            db.expunge(lead)
        return failure("invalid_argument", "budget_min_inr is greater than budget_max_inr")
    for k, v in fields.items():
        setattr(lead, k, v)
    if facts:
        lead.facts = {**(lead.facts or {}), **facts}
    lead.updated_at = now
    db.flush()
    return success(LeadData(lead_id=lead.id, created=created))


class HandoffData(BaseModel):
    handoff_id: int
    created: bool


def raise_handoff(
    db: Session,
    tenant_id: str,
    thread_id: str,
    reason: str,
    summary: str | None = None,
    *,
    lead_id: int | None = None,
    now: datetime | None = None,
):
    """Escalate to a human. Idempotent per (thread, reason) while one is open."""
    now = utc(now)
    if staleness_hours(db, tenant_id) is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    if reason not in {r.value for r in HandoffReason}:
        return failure(
            "invalid_argument", f"reason must be one of {[r.value for r in HandoffReason]}"
        )
    if lead_id is not None and not db.scalar(
        select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
    ):
        return failure("lead_not_found", f"No lead {lead_id} for this tenant")

    existing = db.scalar(
        select(Handoff).where(
            Handoff.tenant_id == tenant_id,
            Handoff.thread_id == thread_id,
            Handoff.reason == reason,
            Handoff.status == HandoffStatus.OPEN.value,
        )
    )
    if existing:
        return success(HandoffData(handoff_id=existing.id, created=False))
    h = Handoff(
        tenant_id=tenant_id, thread_id=thread_id, reason=reason, summary=summary, lead_id=lead_id
    )
    db.add(h)
    if lead_id is not None:
        lead = db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
        lead.status, lead.updated_at = LeadStatus.HANDOFF.value, now
    db.flush()
    return success(HandoffData(handoff_id=h.id, created=True))


class StopData(BaseModel):
    stopped: bool


def stop_followups(
    db: Session,
    tenant_id: str,
    thread_id: str,
    lead_id: int | None = None,
    now: datetime | None = None,
):
    """The buyer asked not to be contacted again. Only ever reduces contact: it marks the
    lead and drops any follow-up still waiting to go out."""
    lead = db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.thread_id == thread_id))
    if lead is not None:
        lead.facts = {**(lead.facts or {}), NO_FOLLOWUPS: True}
        for f in db.scalars(
            select(FollowUp).where(
                FollowUp.tenant_id == tenant_id,
                FollowUp.lead_id == lead.id,
                FollowUp.status == "pending_approval",
            )
        ):
            f.status, f.reason = "dismissed", "buyer asked us to stop"
        db.flush()
    return success(StopData(stopped=True))
