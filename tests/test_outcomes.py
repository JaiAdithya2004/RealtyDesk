"""Sale outcomes: staff record them, the assistant only suggests, and only people's answers count."""

import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db import models as m
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM, LLMError
from frontdesk.followups.runner import _trigger
from frontdesk.observability import RecordingTracer
from frontdesk.outcomes.records import set_outcome, summary
from frontdesk.outcomes.watcher import OutcomeGuess, candidates, check_lead, grounded, run_cycle
from frontdesk.privacy.erase import request_chat
from tests.conftest import NOW
from tests.test_api import OTHER, T, client, llm, make_client, staff_h, tracer  # noqa: F401
from tests.test_privacy import _Same

pytestmark = pytest.mark.db
CFG = Settings(_env_file=None)
LOST_WORDS = "we have decided to buy another flat from a different builder"


def lead_with_chat(db, *buyer_lines, tenant=T, at=NOW, **fields):
    thread = f"{tenant}:conv{uuid.uuid4().hex}"
    lead = m.Lead(tenant_id=tenant, thread_id=thread, name="Asha", **fields)
    db.add(lead)
    db.flush()
    for i, line in enumerate(buyer_lines):
        db.add(
            m.Message(tenant_id=tenant, thread_id=thread, role="buyer", content=line, created_at=at)
        )
        db.add(
            m.Message(
                tenant_id=tenant,
                thread_id=thread,
                role="agent",
                content=f"reply {i}",
                created_at=at,
            )
        )
    db.flush()
    return lead


def guess(outcome="lost", quote=LOST_WORDS, reason="bought elsewhere"):
    return OutcomeGuess(outcome=outcome, quote=quote, reason=reason)


def deps_for(db, model):
    return Deps(lambda: _Same(db), model, lambda: NOW, tracer=RecordingTracer())


# ===================================================== evidence must be the buyer's words
def test_a_quote_must_really_be_something_the_buyer_wrote():
    said = ["Hi, we have decided to buy another flat from a different builder.", "thanks"]
    assert grounded("decided to buy another flat", said)
    assert grounded("  WE HAVE DECIDED   to buy another flat from a different builder ", said)
    assert not grounded("we bought a villa in Goa", said)  # invented
    assert not grounded("buy", said)  # too short to prove anything
    assert not grounded("", said)
    assert not grounded("reply 0", said)  # only what the buyer wrote counts


# ============================================================ recording an outcome
def test_staff_outcome_is_recorded_and_cleared(db):
    lead = lead_with_chat(db, "hello there")
    set_outcome(db, lead, "bought", "staff_anita", "  paid the booking amount  ", NOW)
    assert (lead.outcome, lead.outcome_by, lead.outcome_note, lead.outcome_at) == (
        "bought",
        "staff_anita",
        "paid the booking amount",
        NOW,
    )
    set_outcome(db, lead, None, "staff_anita", "ignored", NOW)  # back to "not known"
    assert (lead.outcome, lead.outcome_by, lead.outcome_note, lead.outcome_at) == (
        None,
        None,
        None,
        None,
    )


def test_a_closed_lead_stops_getting_follow_ups(db):
    lead = lead_with_chat(db, "hello there")
    f = m.FollowUp(
        tenant_id=T, lead_id=lead.id, trigger="quiet", status="pending_approval", body="Hi"
    )
    db.add(f)
    db.flush()
    set_outcome(db, lead, "deciding", "staff_anita", None, NOW)
    assert f.status == "pending_approval"  # still deciding: nothing changes
    set_outcome(db, lead, "lost", "staff_anita", None, NOW)
    assert f.status == "dismissed" and "lost" in f.reason
    assert _trigger(db, lead, [], NOW + timedelta(days=5), CFG) is None


def test_counts_say_how_far_we_are_from_a_model_worth_training(db):
    for outcome, n in (("bought", 3), ("lost", 2), ("deciding", 4), (None, 5)):
        for _ in range(n):
            lead = lead_with_chat(db, "hi there", tenant=OTHER)
            set_outcome(db, lead, outcome, "s", None, NOW)
    s = summary(db, OTHER, Settings(_env_file=None, outcome_labels_needed=5, outcome_min_each=2))
    assert (s["bought"], s["lost"], s["deciding"]) == (3, 2, 4) and s["labelled"] == 5
    assert s["ready_to_learn"] is True  # 5 answers, at least 2 of each
    assert (
        summary(db, OTHER, Settings(_env_file=None, outcome_labels_needed=6))["ready_to_learn"]
        is False
    )
    # "still deciding" and "not known" are never counted as answers
    assert (
        summary(db, OTHER, Settings(_env_file=None, outcome_labels_needed=5, outcome_min_each=3))[
            "ready_to_learn"
        ]
        is False
    )


# ================================================================ who gets looked at
def test_only_leads_with_new_buyer_messages_are_looked_at(db):
    fresh = lead_with_chat(db, "hello there", at=NOW - timedelta(days=1))
    seen = lead_with_chat(db, "hello there", at=NOW - timedelta(days=2))
    seen.outcome_checked_at = NOW - timedelta(days=1)  # looked at after the buyer last wrote
    old = lead_with_chat(db, "hello there", at=NOW - timedelta(days=90))
    done = lead_with_chat(db, "hello there", at=NOW - timedelta(days=1))
    set_outcome(db, done, "bought", "s", None, NOW - timedelta(days=1))
    asked = lead_with_chat(db, "hello there", at=NOW - timedelta(days=1))
    request_chat(db, T, asked.thread_id, "buyer", NOW, CFG)
    deciding = lead_with_chat(db, "hello there", at=NOW - timedelta(days=1))
    set_outcome(db, deciding, "deciding", "s", None, NOW - timedelta(days=3))
    db.flush()
    got = set(candidates(db, NOW, CFG, 100))
    assert fresh.id in got and deciding.id in got
    assert not {seen.id, old.id, done.id, asked.id} & got
    assert len(candidates(db, NOW, CFG, 1)) == 1  # a cost cap per check


# ============================================================ suggesting, never deciding
def test_a_grounded_guess_becomes_a_suggestion_but_never_an_outcome(db):
    lead = lead_with_chat(db, f"Hi. {LOST_WORDS}.")
    fake = FakeLLM().queue(OutcomeGuess, guess())
    assert check_lead(deps_for(db, fake), lead.id, NOW) == "suggested"
    db.refresh(lead)
    assert lead.outcome is None  # only staff can set it
    assert (
        lead.outcome_suggestion["outcome"] == "lost"
        and lead.outcome_suggestion["quote"] == LOST_WORDS
    )
    assert lead.outcome_checked_at == NOW


def test_an_invented_quote_is_thrown_away(db):
    lead = lead_with_chat(db, "I like the 2 BHK, what is the possession date?")
    fake = FakeLLM().queue(OutcomeGuess, guess(quote="we already bought a house in Goa"))
    assert check_lead(deps_for(db, fake), lead.id, NOW) == "nothing"
    db.refresh(lead)
    assert (
        lead.outcome_suggestion is None and lead.outcome_checked_at == NOW
    )  # not asked again until they write


def test_unclear_or_unchanged_answers_suggest_nothing(db):
    a = lead_with_chat(db, f"Hi. {LOST_WORDS}.")
    b = lead_with_chat(db, f"Hi. {LOST_WORDS}.")
    set_outcome(db, b, "deciding", "s", None, NOW - timedelta(days=9))
    c = lead_with_chat(db, f"Hi. {LOST_WORDS}.")
    fake = FakeLLM().queue(
        OutcomeGuess, guess(outcome="unclear"), guess(outcome="deciding", quote=LOST_WORDS), guess()
    )
    d = deps_for(db, fake)
    assert check_lead(d, a.id, NOW) == "nothing"  # the model was not sure
    assert (
        check_lead(d, b.id, NOW) == "nothing"
    )  # it says "deciding" and staff already say deciding
    assert check_lead(d, c.id, NOW) == "suggested"


def test_the_model_only_sees_the_chat_and_the_visits_in_a_bounded_prompt(db):
    lead = lead_with_chat(db, *(f"message number {i} " + "x" * 800 for i in range(60)))
    fake = FakeLLM().queue(OutcomeGuess, guess(outcome="unclear"))
    check_lead(deps_for(db, fake), lead.id, NOW)
    sent = json.loads(fake.calls[0]["messages"][0]["content"].removeprefix("CONTEXT "))
    assert len(sent["chat"]) <= 40 and all(len(x["text"]) <= 500 for x in sent["chat"])
    assert "phone" not in json.dumps(sent).lower() and "asha" not in json.dumps(sent).lower()


def test_a_down_model_is_not_marked_as_looked_at_and_stops_the_cycle(db):
    first = lead_with_chat(db, "hello there", at=NOW - timedelta(hours=1))
    second = lead_with_chat(db, "hello there", at=NOW - timedelta(hours=2))

    class Down(FakeLLM):
        def structured(self, schema, system, messages):
            raise LLMError("model down")

    stats = run_cycle(deps_for(db, Down()), CFG, NOW)
    assert stats["model_unavailable"] == 1 and stats["suggested"] == 0  # stopped at the first
    for lead in (first, second):
        db.refresh(lead)
        assert lead.outcome_checked_at is None  # tried again next time


def test_the_cycle_counts_what_it_did(db):
    lead_with_chat(db, f"Hi. {LOST_WORDS}.")
    lead_with_chat(db, "just browsing, nothing decided")
    fake = FakeLLM().queue(OutcomeGuess, guess(), guess(outcome="unclear"))
    stats = run_cycle(deps_for(db, fake), CFG, NOW)
    assert stats["suggested"] + stats["nothing"] >= 2 and stats["error"] == 0


# ===================================================================== the staff API
def make(engine, **kw):
    with Session(engine) as s, s.begin():
        lead = lead_with_chat(s, "hello there", **kw)
        return lead.id


def test_staff_set_change_and_clear_an_outcome(client, engine):  # noqa: F811
    lid = make(engine)
    r = client.post(
        f"/v1/staff/leads/{lid}/outcome",
        json={"outcome": "bought", "note": "booked 3 BHK"},
        headers=staff_h(),
    )
    assert (
        r.status_code == 200
        and r.json()["outcome"] == "bought"
        and r.json()["outcome_by"] == "staff_anita"
    )
    detail = client.get(f"/v1/staff/leads/{lid}", headers=staff_h()).json()["lead"]
    assert detail["outcome"] == "bought" and detail["outcome_note"] == "booked 3 BHK"
    assert (
        client.post(
            f"/v1/staff/leads/{lid}/outcome", json={"outcome": None}, headers=staff_h()
        ).json()["outcome"]
        is None
    )
    assert (
        client.post(
            f"/v1/staff/leads/{lid}/outcome", json={"outcome": "won"}, headers=staff_h()
        ).status_code
        == 422
    )


def test_another_company_cannot_touch_a_lead(client, engine):  # noqa: F811
    lid = make(engine)
    assert (
        client.post(
            f"/v1/staff/leads/{lid}/outcome", json={"outcome": "lost"}, headers=staff_h(OTHER)
        ).status_code
        == 404
    )
    assert (
        client.post(f"/v1/staff/leads/{lid}/outcome", json={"outcome": "lost"}).status_code == 401
    )
    assert client.get("/v1/staff/outcomes").status_code == 401


def test_accepting_a_suggestion_records_it_and_dismissing_clears_it(client, engine):  # noqa: F811
    sug = {
        "outcome": "lost",
        "quote": LOST_WORDS,
        "reason": "bought elsewhere",
        "suggested_at": NOW.isoformat(),
    }
    a, b = make(engine, outcome_suggestion=sug), make(engine, outcome_suggestion=sug)
    listed = {
        x["id"]: x
        for x in client.get("/v1/staff/leads?limit=200", headers=staff_h()).json()["leads"]
    }
    assert listed[a]["outcome_suggestion"]["quote"] == LOST_WORDS and listed[a]["outcome"] is None

    r = client.post(
        f"/v1/staff/leads/{a}/outcome/suggestion", json={"action": "accept"}, headers=staff_h()
    )
    assert (
        r.json()["outcome"] == "lost"
        and r.json()["outcome_suggestion"] is None
        and r.json()["outcome_by"] == "staff_anita"
    )
    r = client.post(
        f"/v1/staff/leads/{b}/outcome/suggestion", json={"action": "dismiss"}, headers=staff_h()
    )
    assert r.json()["outcome"] is None and r.json()["outcome_suggestion"] is None
    assert (
        client.post(
            f"/v1/staff/leads/{b}/outcome/suggestion", json={"action": "accept"}, headers=staff_h()
        ).status_code
        == 409
    )


def test_the_counts_page_and_the_export_carry_outcomes(client, engine):  # noqa: F811
    lid = make(engine, email="asha-outcome@example.com")
    client.post(
        f"/v1/staff/leads/{lid}/outcome",
        json={"outcome": "lost", "note": "chose another builder"},
        headers=staff_h(),
    )
    s = client.get("/v1/staff/outcomes", headers=staff_h()).json()
    assert s["lost"] >= 1 and s["needed"] == 200 and s["ready_to_learn"] is False
    csv_text = client.get("/v1/staff/export/leads", headers=staff_h()).text
    assert "outcome,outcome_note" in csv_text and "chose another builder" in csv_text
    crm = client.get("/v1/staff/export/leads?format=crm", headers=staff_h()).text
    assert "Lost" in crm
