import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk import scoring
from frontdesk.api.app import create_app
from frontdesk.config import Settings, get_settings
from frontdesk.db import models as m
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.service import Engine
from frontdesk.observability import RecordingTracer
from frontdesk.scoring import band, refresh_score, score_lead
from tests.conftest import NOW
from tests.test_api import T, new_conv, say, staff_h
from tests.test_engine import free_slot_id, script_booking

pytestmark = pytest.mark.db


def lead(db, **fields) -> m.Lead:
    ld = m.Lead(tenant_id=T, thread_id=f"{T}:{uuid.uuid4().hex}", **fields)
    db.add(ld)
    db.flush()
    return ld


def visit(db, ld, status):
    slot = db.scalars(select(m.Slot).where(m.Slot.tenant_id == T, m.Slot.status == "free")).first()
    db.add(m.Visit(tenant_id=T, lead_id=ld.id, slot_id=slot.id, status=status))
    db.flush()


def points(db, ld) -> dict[str, int]:
    return {r["label"]: r["points"] for r in score_lead(db, ld).reasons}


def test_a_lead_we_know_nothing_about_scores_zero(db):
    s = score_lead(db, lead(db))
    assert s.score == 0 and s.reasons == []


def test_contact_and_wishes_make_a_warm_lead_but_not_a_hot_one(db):
    ld = lead(
        db, name="Asha", phone="+919876543210", email="a@x.test",
        budget_max_inr=9_000_000, bhk=2, locality_pref="Hinjewadi",
    )  # fmt: skip
    s = score_lead(db, ld)
    assert s.score == 45 and band(s.score) == "warm"


def test_a_booked_visit_makes_it_hot(db):
    ld = lead(
        db, name="Asha", phone="+919876543210", email="a@x.test",
        budget_max_inr=9_000_000, bhk=2, locality_pref="Hinjewadi",
    )  # fmt: skip
    visit(db, ld, "confirmed")
    s = score_lead(db, ld)
    assert s.score == 70 and band(s.score) == "hot"
    assert {"label": "Has a booked visit", "points": 25} in s.reasons


def test_waiting_for_approval_counts_less_than_booked(db):
    ld = lead(db)
    visit(db, ld, "pending_approval")
    assert score_lead(db, ld).score == 15


def test_a_cancelled_visit_costs_points_but_never_below_zero(db):
    ld = lead(db)
    visit(db, ld, "cancelled")
    assert score_lead(db, ld).score == 0
    ld.phone = "+919876543210"
    assert score_lead(db, ld).score == 5  # 15 for the phone, minus 10


def test_a_cancelled_visit_is_forgiven_when_another_is_booked(db):
    ld = lead(db)
    visit(db, ld, "cancelled")
    visit(db, ld, "confirmed")  # cancelled visits do not hold the slot, so this fits
    got = points(db, ld)
    assert "Cancelled their visit" not in got and got["Has a booked visit"] == 25


@pytest.mark.parametrize(
    "timeline,soon",
    [
        ("immediately", True), ("this month", True), ("Abhi chahiye", True),
        ("next year", False), ("I know a place", False), ("no rush", False),
    ],
)  # fmt: skip
def test_buying_soon_is_matched_on_whole_words(db, timeline, soon):
    got = points(db, lead(db, timeline=timeline))
    assert ("Plans to buy soon" in got) is soon
    assert got["Gave a buying timeline"] == 5


def test_asking_about_homes_adds_points(db):
    ld = lead(db)
    for unit in (1, 2, 3):
        db.add(m.UnitEvent(tenant_id=T, thread_id=ld.thread_id, kind="asked", unit_id=unit))
    db.flush()
    got = points(db, ld)
    assert got["Asked about a specific home"] == 10 and got["Asked about several homes"] == 5


def test_the_score_never_goes_over_100(db, monkeypatch):
    rules = scoring.rules()
    rules["rules"]["phone"]["points"] = 500
    monkeypatch.setattr(scoring, "rules", lambda: rules)
    assert score_lead(db, lead(db, phone="+919876543210")).score == 100


def test_the_points_can_be_changed_without_touching_code(db, monkeypatch):
    ld = lead(db, phone="+919876543210")
    assert score_lead(db, ld).score == 15
    rules = scoring.rules()
    rules["rules"]["phone"] = {"points": 40, "label": "Phone number"}
    monkeypatch.setattr(scoring, "rules", lambda: rules)
    s = score_lead(db, ld)
    assert s.score == 40 and s.reasons == [{"label": "Phone number", "points": 40}]


def test_bands():
    assert [band(x) for x in (None, 0, 39, 40, 69, 70, 100)] == [
        None, "cold", "cold", "warm", "warm", "hot", "hot",
    ]  # fmt: skip


def test_refresh_stores_the_score_and_the_reasons(db):
    ld = lead(db, phone="+919876543210")
    refresh_score(db, T, ld.thread_id)
    assert ld.score == 15 and ld.score_reasons == [{"label": "Shared a phone number", "points": 15}]


def test_refresh_for_a_chat_with_no_lead_does_nothing(db):
    refresh_score(db, T, f"{T}:nobody")


def test_seeded_leads_have_scores(db):
    scores = db.scalars(select(m.Lead.score).where(m.Lead.tenant_id == T)).all()
    assert scores and all(x is not None for x in scores)


# ------------------------------------------------------------------- the staff API
@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def client(engine, seeded, llm):
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    deps = Deps(lambda: Session(engine), llm, lambda: NOW, tracer=RecordingTracer())
    yield TestClient(create_app(Engine(deps, saver), Settings(_env_file=None)))
    close_checkpointer(saver)


def test_staff_see_the_score_and_the_reasons(client):
    leads = client.get("/v1/staff/leads?sort=score", headers=staff_h()).json()["leads"]
    scores = [x["score"] for x in leads]
    assert scores == sorted(scores, reverse=True)
    top = leads[0]
    assert top["band"] in ("hot", "warm", "cold") and top["score_reasons"]
    detail = client.get(f"/v1/staff/leads/{top['id']}", headers=staff_h()).json()["lead"]
    assert detail["score"] == top["score"]


def test_a_bad_sort_is_rejected(client):
    r = client.get("/v1/staff/leads?sort=drop_table", headers=staff_h())
    assert r.status_code == 422


def test_the_score_follows_the_conversation(client, llm, engine):
    script_booking(llm, free_slot_id(engine))
    c = new_conv()
    assert (
        say(client, c, "book the earliest visit, tomorrow, I'm Kiran 98765 43210").status_code
        == 200
    )

    def kiran():
        rows = client.get("/v1/staff/leads", headers=staff_h()).json()["leads"]
        return next(x for x in rows if x["name"] == "Kiran")

    waiting = {r["label"] for r in kiran()["score_reasons"]}
    assert {"Shared a phone number", "Gave a name", "Visit waiting for approval"} <= waiting

    vid = client.get("/v1/staff/approvals", headers=staff_h()).json()["approvals"][0]["visit_id"]
    client.post(f"/v1/staff/approvals/{vid}", json={"approved": True}, headers=staff_h())
    booked = {r["label"] for r in kiran()["score_reasons"]}
    assert "Has a booked visit" in booked and "Visit waiting for approval" not in booked
