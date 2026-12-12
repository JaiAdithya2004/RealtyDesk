from types import SimpleNamespace

import pytest
from sqlalchemy import select

from frontdesk.db.models import Lead
from frontdesk.engine.brief import (
    BriefNarrative,
    Facts,
    build_brief,
    render_facts,
    verify_narrative,
)
from frontdesk.engine.llm import FakeLLM, LLMError

T = "aarav_realty"
LEAD = SimpleNamespace(budget_min_inr=20_000_000, budget_max_inr=28_000_000, bhk=3)
FACTS = Facts("facts", visit_count=1, handoff_count=0)


# ------------------------------------------------------------ verifier (no DB)
def ok(text):
    return verify_narrative(text, LEAD, FACTS)[0]


def test_verifier_accepts_numbers_that_match_the_record():
    assert ok("Wants a 3 BHK with a budget of ₹2 crore to ₹2.8 crore. Has 1 visit lined up.")
    assert ok("Buyer is comparing options and wants to see the project soon.")  # no numbers at all


@pytest.mark.parametrize(
    "text",
    [
        "Budget is around ₹1.5 crore.",  # amount not in the record
        "Looking for a 4 BHK.",  # wrong BHK
        "Call back on 9876543210.",  # stray digits (phone)
        "Mentioned 5 other projects.",  # count not in the facts
        "Budget up to 2.8 crore, ready by 2027.",  # a year is a number nobody supplied
    ],
)
def test_verifier_rejects_invented_numbers(text):
    assert not ok(text)


def test_verifier_rejects_bhk_when_lead_has_none():
    lead = SimpleNamespace(budget_min_inr=None, budget_max_inr=None, bhk=None)
    assert not verify_narrative("Wants a 2 BHK.", lead, FACTS)[0]


def test_verifier_reports_each_check():
    good, checks = verify_narrative("A 3 BHK at ₹2 crore.", LEAD, FACTS)
    assert good and {c["kind"] for c in checks} == {"money", "bhk"}


# --------------------------------------------------------------- build (DB)
pytestmark_db = pytest.mark.db


def a_lead(db, tenant=T):
    return (
        db.scalars(select(Lead).where(Lead.tenant_id == tenant, Lead.name == "Rohan Mehta")).first()
        or db.scalars(select(Lead).where(Lead.tenant_id == tenant)).first()
    )


GOOD = BriefNarrative(
    summary="Rohan is a serious buyer looking for a family home and has booked a visit.",
    next_step="Call to confirm the visit and ask about financing.",
)


@pytest.mark.db
def test_facts_come_from_the_record(db):
    lead = a_lead(db)
    facts = render_facts(db, lead)
    assert f"Name: {lead.name}" in facts.text
    assert "Budget: ₹2 crore to ₹2.8 crore" in facts.text or "Budget:" in facts.text
    assert render_facts(db, lead).text == facts.text  # deterministic


@pytest.mark.db
def test_good_narrative_is_stored_verified_after_the_facts(db):
    lead = a_lead(db)
    llm = FakeLLM().queue(BriefNarrative, GOOD)
    brief, created = build_brief(db, llm, T, lead.id)
    assert created and brief.verified
    assert brief.body.startswith(render_facts(db, lead).text)
    assert "Suggested next step:" in brief.body


@pytest.mark.db
def test_unchanged_lead_reuses_the_brief_without_calling_the_model(db):
    lead = a_lead(db)
    llm = FakeLLM().queue(BriefNarrative, GOOD)
    first, _ = build_brief(db, llm, T, lead.id)
    again, created = build_brief(db, llm, T, lead.id)  # queue is empty: a model call would fail
    assert not created and again.id == first.id and llm.count("BriefNarrative") == 1


@pytest.mark.db
def test_changed_lead_regenerates(db):
    lead = a_lead(db)
    llm = FakeLLM().queue(BriefNarrative, GOOD, GOOD)
    build_brief(db, llm, T, lead.id)
    lead.timeline = "needs possession next quarter"
    db.flush()
    _, created = build_brief(db, llm, T, lead.id)
    assert created and llm.count("BriefNarrative") == 2


@pytest.mark.db
def test_invented_number_is_retried_then_accepted(db):
    lead = a_lead(db)
    bad = BriefNarrative(summary="Budget is about ₹9 crore.", next_step="Call.")
    llm = FakeLLM().queue(BriefNarrative, bad, GOOD)
    brief, _ = build_brief(db, llm, T, lead.id)
    assert "₹9 crore" not in brief.body and llm.count("BriefNarrative") == 2
    assert "rejected" in llm.calls[1]["messages"][0]["content"]  # the retry says why


@pytest.mark.db
def test_two_bad_attempts_fall_back_to_facts_only(db):
    lead = a_lead(db)
    bad = BriefNarrative(summary="Budget is about ₹9 crore.", next_step="Call.")
    llm = FakeLLM().queue(BriefNarrative, bad, bad)
    brief, _ = build_brief(db, llm, T, lead.id)
    assert brief.body == render_facts(db, lead).text
    assert any(c.get("reason") == "verification_failed" for c in brief.numbers_checked)
    # a verification fallback is deterministic, so it is reused rather than retried forever
    _, created = build_brief(db, llm, T, lead.id)
    assert not created


@pytest.mark.db
def test_model_outage_falls_back_and_is_retried_next_time(db):
    lead = a_lead(db)

    def down(_):
        raise LLMError("outage")

    llm = FakeLLM().queue(BriefNarrative, down, GOOD)
    first, _ = build_brief(db, llm, T, lead.id)
    assert first.body == render_facts(db, lead).text
    second, created = build_brief(db, llm, T, lead.id)
    assert created and "Suggested next step:" in second.body


@pytest.mark.db
def test_lead_from_another_tenant_is_not_found(db):
    other = a_lead(db, "kestrel_homes")
    with pytest.raises(LookupError):
        build_brief(db, FakeLLM(), T, other.id)
