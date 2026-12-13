"""Visits booked straight from the calendar, with no approval step."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.config import Settings, get_settings
from frontdesk.db import models as m
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import MAX_UPCOMING_VISITS, Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.service import Engine
from frontdesk.importer.inventory import top_up_visit_slots
from tests.conftest import NOW
from tests.test_api import OTHER, new_conv, say, staff_h
from tests.test_engine import T, free_slot_id, script_booking
from tests.test_notify import Recorder

pytestmark = pytest.mark.db


@pytest.fixture
def setup(engine, seeded):
    llm, mail = FakeLLM(), Recorder()
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    eng = Engine(Deps(lambda: Session(engine), llm, lambda: NOW, auto_confirm_visits=True), saver)
    cfg = Settings(_env_file=None, dashboard_url="https://desk.example")
    yield TestClient(create_app(eng, cfg, notifier=mail)), llm, mail
    close_checkpointer(saver)


def book(client, llm, engine, conv=None):
    slot = free_slot_id(engine)
    script_booking(llm, slot)
    return say(client, conv or new_conv(), "Book it for tomorrow. I'm Kiran, 98765 43210"), slot


def visit_in(engine, slot_id):
    with Session(engine) as s:
        return s.scalars(
            select(m.Visit).where(m.Visit.slot_id == slot_id).order_by(m.Visit.id.desc())
        ).first()


def slot_status(engine, slot_id):
    with Session(engine) as s:
        return s.scalar(select(m.Slot.status).where(m.Slot.id == slot_id))


def test_a_free_time_is_booked_at_once(setup, engine):
    client, llm, mail = setup
    r, slot = book(client, llm, engine)
    assert r.json()["status"] == "ok" and "is booked for" in r.json()["reply"]
    visit = visit_in(engine, slot)
    assert visit.status == "confirmed" and visit.approved_by == "auto"
    assert slot_status(engine, slot) == "booked"


def test_a_booking_is_recorded_for_the_ranking_model(setup, engine):
    client, llm, _ = setup
    conv = new_conv()
    book(client, llm, engine, conv)
    with Session(engine) as s:
        kinds = s.scalars(
            select(m.UnitEvent.kind).where(m.UnitEvent.thread_id == f"{T}:{conv}")
        ).all()
    assert "booked" in kinds


def test_the_company_is_told_without_buyer_details(setup, engine):
    client, llm, mail = setup
    book(client, llm, engine)
    assert len(mail.sent) == 1
    to, subject, body = mail.sent[0]
    assert to == "sales@aaravrealty.example" and "Site visit booked" in subject
    assert "https://desk.example/staff/visits" in body
    assert "Kiran" not in subject + body and "98765" not in subject + body


def test_the_booking_shows_on_the_staff_screens(setup, engine):
    client, llm, _ = setup
    _, slot = book(client, llm, engine)
    vid = visit_in(engine, slot).id
    home = client.get("/v1/staff/overview", headers=staff_h(T)).json()
    assert vid in [v["visit_id"] for v in home["booked_last_day"]]
    visits = client.get("/v1/staff/visits", headers=staff_h(T)).json()["visits"]
    assert next(v for v in visits if v["visit_id"] == vid)["lead_name"] == "Kiran"


def test_one_buyer_cannot_fill_the_calendar(setup, engine):
    client, llm, _ = setup
    conv = new_conv()
    for _ in range(MAX_UPCOMING_VISITS):
        r, _slot = book(client, llm, engine, conv)
        assert "is booked for" in r.json()["reply"]
    r, slot = book(client, llm, engine, conv)
    assert "haven't booked another" in r.json()["reply"]
    assert slot_status(engine, slot) == "free"


def test_staff_can_cancel_and_the_buyer_is_told(setup, engine):
    client, llm, _ = setup
    conv = new_conv()
    _, slot = book(client, llm, engine, conv)
    vid = visit_in(engine, slot).id
    url = f"/v1/staff/visits/{vid}/cancel"
    assert client.post(url, json={}, headers=staff_h(OTHER)).status_code == 404
    assert client.post(url, json={}).status_code == 401
    assert client.post(url, json={}, headers=staff_h(T)).status_code == 200
    assert visit_in(engine, slot).status == "cancelled" and slot_status(engine, slot) == "free"
    with Session(engine) as s:
        last = s.scalars(
            select(m.Message)
            .where(m.Message.thread_id == f"{T}:{conv}")
            .order_by(m.Message.id.desc())
        ).first()
    assert last.role == "staff" and "cancel" in last.content
    assert client.post(url, json={}, headers=staff_h(T)).status_code == 409


def test_the_calendar_stays_open_two_weeks_ahead(db):
    later = NOW + timedelta(days=30)
    assert top_up_visit_slots(db, T, later) > 0
    assert top_up_visit_slots(db, T, later) == 0  # nothing is added twice
