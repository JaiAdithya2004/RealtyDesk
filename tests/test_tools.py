from datetime import timedelta

import pytest
from sqlalchemy import select

from frontdesk.common.money import format_inr
from frontdesk.db.models import Handoff, Lead, Slot, Unit, Visit
from frontdesk.tools import (
    LLM_TOOLS,
    confirm_visit,
    find_slots,
    get_unit_fact,
    hold_visit,
    raise_handoff,
    reject_visit,
    save_lead,
    search_units,
    submit_for_approval,
)
from frontdesk.tools.leads import normalise_indian_phone
from tests.conftest import NOW

pytestmark = pytest.mark.db
T, OTHER = "aarav_realty", "kestrel_homes"


def lead_id(db, tenant=T):
    return db.scalar(select(Lead.id).where(Lead.tenant_id == tenant).order_by(Lead.id))


def free_slot(db, tenant=T, project=None):
    q = select(Slot).where(Slot.tenant_id == tenant, Slot.status == "free")
    if project:
        q = q.where(Slot.project_id == project)
    return db.scalars(q.order_by(Slot.starts_at)).first()


# ---------- money ----------
def test_format_inr():
    assert format_inr(8_500_000) == "₹85 lakh"
    assert format_inr(23_200_000) == "₹2.32 crore"
    assert format_inr(10_000_000) == "₹1 crore"
    assert format_inr(45_000) == "₹45,000"


# ---------- search_units ----------
def test_search_respects_filters_and_order(db):
    r = search_units(db, T, city="gurgaon", bhk=3, max_price_inr=40_000_000, limit=10, now=NOW)
    assert r.ok
    units = r.data.units
    assert all(u.city == "Gurgaon" and u.bhk == 3 and u.price_inr <= 40_000_000 for u in units)
    assert all(u.status == "available" for u in units)
    assert [u.price_inr for u in units] == sorted(u.price_inr for u in units)
    assert r.data.total_matches >= len(units)


def test_search_is_tenant_scoped(db):
    mine = search_units(db, T, limit=10, now=NOW).data.units
    theirs = search_units(db, OTHER, limit=10, now=NOW).data.units
    assert {u.city for u in theirs} <= {"Chennai", "Bengaluru"}
    assert not {u.unit_id for u in mine} & {u.unit_id for u in theirs}


def test_search_flags_staleness_and_reports_oldest_as_of(db):
    r = search_units(db, T, limit=10, now=NOW + timedelta(days=5))  # everything ages
    assert r.stale and all(u.stale for u in r.data.units)
    assert r.as_of == min(u.as_of for u in r.data.units)


def test_search_validation(db):
    assert search_units(db, T, bhk=9, now=NOW).error_code == "invalid_argument"
    assert (
        search_units(db, T, min_price_inr=5, max_price_inr=1, now=NOW).error_code
        == "invalid_argument"
    )
    assert search_units(db, T, status="bogus", now=NOW).error_code == "invalid_argument"
    assert search_units(db, "nope", now=NOW).error_code == "unknown_tenant"
    assert len(search_units(db, T, limit=999, now=NOW).data.units) <= 10


def test_search_no_match_is_ok_and_empty(db):
    r = search_units(db, T, city="Atlantis", now=NOW)
    assert r.ok and r.data.units == [] and r.as_of is None and not r.stale


# ---------- get_unit_fact ----------
def test_fact_price_has_display_and_provenance(db):
    u = db.scalars(select(Unit).where(Unit.tenant_id == T)).first()
    r = get_unit_fact(db, T, u.id, "price_inr", now=NOW)
    assert r.ok and r.data.value == u.price_inr and r.data.display == format_inr(u.price_inr)
    assert r.as_of == u.as_of


def test_fact_rera_missing_is_not_on_file(db):
    u = db.scalars(select(Unit).where(Unit.tenant_id == T)).all()
    from frontdesk.db.models import Project

    lake = db.scalar(
        select(Project.id).where(Project.tenant_id == T, Project.name == "Lakeview Residences")
    )
    uid = next(x.id for x in u if x.project_id == lake)
    r = get_unit_fact(db, T, uid, "rera_id", now=NOW)
    assert r.ok and r.data.value is None and r.data.note == "not_on_file"


def test_fact_rejects_unknown_field_and_cross_tenant(db):
    u = db.scalars(select(Unit).where(Unit.tenant_id == T)).first()
    assert get_unit_fact(db, T, u.id, "password", now=NOW).error_code == "unknown_field"
    assert get_unit_fact(db, OTHER, u.id, "price_inr", now=NOW).error_code == "unit_not_found"


# ---------- find_slots ----------
def test_find_slots_free_future_ordered(db):
    r = find_slots(db, T, project_name="skyline", now=NOW)
    assert r.ok and r.data.slots
    starts = [s.starts_at for s in r.data.slots]
    assert starts == sorted(starts) and all(s > NOW for s in starts)
    assert not r.stale


def test_find_slots_stale_project_is_flagged(db):
    r = find_slots(db, T, project_name="Lakeview", now=NOW)
    assert r.ok and r.stale and all(s.stale for s in r.data.slots)


def test_find_slots_errors(db):
    assert find_slots(db, T, now=NOW).error_code == "invalid_argument"
    assert find_slots(db, T, project_name="Palm Terrace", now=NOW).error_code == "project_not_found"


# ---------- hold / approve / reject ----------
def test_full_approval_flow(db):
    slot, lid = free_slot(db), lead_id(db)
    h = hold_visit(db, T, lid, slot.id, now=NOW)
    assert h.ok and h.data.status == "held"
    assert h.data.hold_expires_at == NOW + timedelta(minutes=15)
    assert db.get(Slot, slot.id).status == "held"

    p = submit_for_approval(db, T, h.data.visit_id, now=NOW + timedelta(minutes=5))
    assert p.ok and p.data.status == "pending_approval"
    c = confirm_visit(db, T, h.data.visit_id, "staff_anita", now=NOW + timedelta(minutes=30))
    assert c.ok and c.data.status == "confirmed"
    assert db.get(Slot, slot.id).status == "booked"
    assert db.get(Lead, lid).status == "visit_booked"
    assert db.get(Visit, h.data.visit_id).approved_by == "staff_anita"


def test_cannot_confirm_without_going_through_approval(db):
    slot, lid = free_slot(db), lead_id(db)
    h = hold_visit(db, T, lid, slot.id, now=NOW)
    assert confirm_visit(db, T, h.data.visit_id, "staff", now=NOW).error_code == "invalid_state"


def test_confirm_needs_named_approver(db):
    slot, lid = free_slot(db), lead_id(db)
    h = hold_visit(db, T, lid, slot.id, now=NOW)
    submit_for_approval(db, T, h.data.visit_id, now=NOW)
    for who in ("", "   ", None):
        assert confirm_visit(db, T, h.data.visit_id, who, now=NOW).error_code == "approval_required"


def test_reject_frees_slot(db):
    slot, lid = free_slot(db), lead_id(db)
    h = hold_visit(db, T, lid, slot.id, now=NOW)
    submit_for_approval(db, T, h.data.visit_id, now=NOW)
    r = reject_visit(db, T, h.data.visit_id, "staff", note="unit sold", now=NOW)
    assert r.ok and r.data.status == "rejected" and db.get(Slot, slot.id).status == "free"


def test_double_hold_is_refused(db):
    slot, lid = free_slot(db), lead_id(db)
    assert hold_visit(db, T, lid, slot.id, now=NOW).ok
    assert hold_visit(db, T, lid, slot.id, now=NOW).error_code == "slot_unavailable"


def test_expired_hold_frees_slot_and_blocks_confirm(db):
    slot, lid = free_slot(db), lead_id(db)
    h = hold_visit(db, T, lid, slot.id, now=NOW)
    later = NOW + timedelta(minutes=16)
    assert submit_for_approval(db, T, h.data.visit_id, now=later).error_code == "hold_expired"
    assert db.get(Slot, slot.id).status == "free"
    # and someone else can now take it
    assert hold_visit(db, T, lid, slot.id, now=later).ok


def test_approval_window_expiry(db):
    slot, lid = free_slot(db), lead_id(db)
    h = hold_visit(db, T, lid, slot.id, now=NOW)
    submit_for_approval(db, T, h.data.visit_id, now=NOW)
    r = confirm_visit(db, T, h.data.visit_id, "staff", now=NOW + timedelta(hours=5))
    assert r.error_code == "hold_expired"


def test_hold_rejects_past_slot_cross_tenant_and_bad_unit(db):
    slot, lid = free_slot(db), lead_id(db)
    assert (
        hold_visit(db, T, lid, slot.id, now=slot.starts_at + timedelta(minutes=1)).error_code
        == "slot_in_past"
    )
    assert (
        hold_visit(db, OTHER, lead_id(db, OTHER), slot.id, now=NOW).error_code == "slot_not_found"
    )
    assert hold_visit(db, T, lead_id(db, OTHER), slot.id, now=NOW).error_code == "lead_not_found"
    other_unit = db.scalars(
        select(Unit).where(Unit.tenant_id == T, Unit.project_id != slot.project_id)
    ).first()
    assert (
        hold_visit(db, T, lid, slot.id, unit_id=other_unit.id, now=NOW).error_code
        == "unit_slot_mismatch"
    )


# ---------- leads & handoffs ----------
def test_save_lead_upsert_and_no_overwrite_with_none(db):
    a = save_lead(db, T, "aarav_realty:t1", name="Kiran", phone="98765 43210", bhk=2, now=NOW)
    assert a.ok and a.data.created
    b = save_lead(
        db, T, "aarav_realty:t1", budget_max_inr=9_000_000, name=None, facts={"pets": True}, now=NOW
    )
    assert b.ok and not b.data.created and b.data.lead_id == a.data.lead_id
    lead = db.get(Lead, a.data.lead_id)
    assert (lead.name, lead.phone, lead.bhk) == ("Kiran", "+919876543210", 2)
    assert lead.budget_max_inr == 9_000_000 and lead.facts == {"pets": True}


def test_save_lead_validation(db):
    bad = [
        dict(phone="12345"),
        dict(email="nope"),
        dict(lang="fr"),
        dict(bhk=0),
        dict(budget_min_inr=-1),
        dict(budget_min_inr=9, budget_max_inr=1),
        dict(colour="red"),
    ]
    for kw in bad:
        assert not save_lead(db, T, "aarav_realty:bad", now=NOW, **kw).ok, kw
    assert db.scalar(select(Lead).where(Lead.thread_id == "aarav_realty:bad")) is None


def test_phone_normalisation():
    assert normalise_indian_phone("+91-98765-43210") == "+919876543210"
    assert normalise_indian_phone("09876543210") == "+919876543210"
    assert normalise_indian_phone("5876543210") is None


def test_handoff_is_idempotent_and_flags_lead(db):
    lid = lead_id(db)
    a = raise_handoff(
        db, T, "aarav_realty:h1", "payment", "wants to pay token", lead_id=lid, now=NOW
    )
    b = raise_handoff(db, T, "aarav_realty:h1", "payment", "again", lead_id=lid, now=NOW)
    assert a.data.created and not b.data.created and a.data.handoff_id == b.data.handoff_id
    assert db.get(Lead, lid).status == "handoff"
    assert len(db.scalars(select(Handoff).where(Handoff.thread_id == "aarav_realty:h1")).all()) == 1


def test_handoff_validation(db):
    assert raise_handoff(db, T, "x", "because", now=NOW).error_code == "invalid_argument"
    assert (
        raise_handoff(db, T, "x", "other", lead_id=lead_id(db, OTHER), now=NOW).error_code
        == "lead_not_found"
    )


def test_llm_cannot_call_approval_tools():
    assert "confirm_visit" not in LLM_TOOLS and "reject_visit" not in LLM_TOOLS
    assert "submit_for_approval" not in LLM_TOOLS
