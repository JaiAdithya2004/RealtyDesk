"""The agent changing bookings, choosing tools on its own, and remembering buyers."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.common.timeutil import IST
from frontdesk.config import Settings, get_settings
from frontdesk.db import models as m
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.memory import recall
from frontdesk.engine.schemas import Critique, Slots, ToolDecision, Understanding
from frontdesk.engine.service import Engine
from tests.conftest import NOW
from tests.test_api import new_conv
from tests.test_engine import T, free_slot_id
from tests.test_notify import Recorder

pytestmark = pytest.mark.db


@pytest.fixture
def setup(engine, seeded):
    llm, mail = FakeLLM(), Recorder()
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    eng = Engine(Deps(lambda: Session(engine), llm, lambda: NOW, auto_confirm_visits=True), saver)
    create_app(eng, Settings(_env_file=None), notifier=mail)
    yield eng, llm
    close_checkpointer(saver)


def buyer(n: str) -> dict:
    return {"name": f"Buyer {n}", "phone": "9876543210", "email": f"{n}-{new_conv()}@example.com"}


def turn(
    eng, llm, conv, calls=(), *, contact=None, intent="other", reply="Okay.", slots=None,
    text="message for tomorrow",
):  # fmt: skip
    """Script one buyer message: the tools the agent picks, then its reply."""
    llm.queue(Understanding, Understanding(intent=intent, slots=slots or Slots()))
    llm.queue(
        ToolDecision,
        *[ToolDecision(action="call", tool=tool, args=args) for tool, args in calls],
        ToolDecision(action="finish"),
    )
    llm.queue(str, reply)
    llm.queue(Critique, Critique(ok=True))
    result = eng.handle_message(T, conv, text, contact=contact)
    for q in llm._queues.values():  # fixed replies skip the model; drop what was not used
        q.clear()
    return result


def book(eng, llm, engine, conv, contact):
    slot = free_slot_id(engine)
    r = turn(eng, llm, conv, [("hold_visit", {"slot_id": slot})], contact=contact)
    assert "is booked for" in r.reply
    with Session(engine) as s:
        return s.scalars(
            select(m.Visit).where(m.Visit.slot_id == slot).order_by(m.Visit.id.desc())
        ).first()


def status(engine, visit_id):
    with Session(engine) as s:
        v = s.get(m.Visit, visit_id)
        return v.status, s.get(m.Slot, v.slot_id).status


def last_tool_result(eng, conv):
    return eng.graph.get_state(eng._cfg(f"{T}:{conv}")).values["tool_results"][-1]["result"]


# ------------------------------------------------------------ changing a booking
def test_a_buyer_can_cancel_their_visit(setup, engine):
    eng, llm = setup
    conv, me = new_conv(), buyer("a")
    visit = book(eng, llm, engine, conv, me)
    r = turn(eng, llm, conv, [("cancel_visit", {"visit_id": visit.id})], contact=me)
    assert "cancelled your visit" in r.reply
    assert status(engine, visit.id) == ("cancelled", "free")


def test_a_buyer_can_move_their_visit(setup, engine):
    eng, llm = setup
    conv, me = new_conv(), buyer("b")
    old = book(eng, llm, engine, conv, me)
    new_slot = free_slot_id(engine, 3)
    r = turn(
        eng, llm, conv,
        [("reschedule_visit", {"visit_id": old.id, "slot_id": new_slot})],
        contact=me,
    )  # fmt: skip
    assert "moved your visit" in r.reply
    assert status(engine, old.id) == ("cancelled", "free")
    with Session(engine) as s:
        new = s.scalars(select(m.Visit).where(m.Visit.slot_id == new_slot)).one()
    assert status(engine, new.id) == ("confirmed", "booked")


def test_if_the_new_time_is_taken_the_old_visit_stays(setup, engine):
    eng, llm = setup
    conv, me = new_conv(), buyer("c")
    mine = book(eng, llm, engine, conv, me)
    theirs = book(eng, llm, engine, new_conv(), buyer("d"))
    turn(
        eng, llm, conv,
        [("reschedule_visit", {"visit_id": mine.id, "slot_id": theirs.slot_id})],
        contact=me,
    )  # fmt: skip
    assert last_tool_result(eng, conv)["error_code"] == "slot_unavailable"
    assert status(engine, mine.id) == ("confirmed", "booked")


def test_nobody_can_touch_someone_elses_visit(setup, engine):
    eng, llm = setup
    victim = buyer("e")
    visit = book(eng, llm, engine, new_conv(), victim)
    attacker, conv = buyer("f"), new_conv()
    # asking by id, claiming the victim's email in chat, and passing it as an argument
    turn(eng, llm, conv, [("cancel_visit", {"visit_id": visit.id})], contact=attacker)
    assert last_tool_result(eng, conv)["error_code"] == "visit_not_found"
    turn(
        eng, llm, conv, [("cancel_visit", {"visit_id": visit.id})],
        contact=None, slots=Slots(email=victim["email"]),
    )  # fmt: skip
    assert last_tool_result(eng, conv)["error_code"] == "visit_not_found"
    turn(
        eng, llm, conv,
        [("cancel_visit", {"visit_id": visit.id, "account": victim["email"]})],
    )  # fmt: skip
    assert last_tool_result(eng, conv)["error_code"] == "visit_not_found"
    assert status(engine, visit.id) == ("confirmed", "booked")


def test_a_signed_in_buyer_can_cancel_from_a_new_chat(setup, engine):
    eng, llm = setup
    me = buyer("g")
    visit = book(eng, llm, engine, new_conv(), me)
    later = new_conv()
    turn(eng, llm, later, [("list_my_visits", {})], contact=me, reply="Your visit is booked.")
    assert [v["visit_id"] for v in last_tool_result(eng, later)["data"]["visits"]] == [visit.id]
    turn(eng, llm, later, [("cancel_visit", {"visit_id": visit.id})], contact=me)
    assert status(engine, visit.id)[0] == "cancelled"


def test_saying_an_existing_visit_is_booked_is_allowed(setup, engine):
    eng, llm = setup
    conv, me = new_conv(), buyer("h")
    book(eng, llm, engine, conv, me)
    said = "Yes, your visit is booked."
    r = turn(eng, llm, conv, [("list_my_visits", {})], contact=me, reply=said)
    assert r.reply == said


def test_claiming_a_booking_that_does_not_exist_is_still_blocked(setup, engine):
    eng, llm = setup
    r = turn(eng, llm, new_conv(), [("list_my_visits", {})], reply="Your visit is booked.")
    assert r.status == "handoff" and "unconfirmed_visit_claim" in r.flags


# ------------------------------------------------------------ deciding for itself
@pytest.mark.parametrize("intent", ["greeting", "smalltalk", "other"])
def test_the_agent_can_use_a_tool_whatever_the_message_looks_like(setup, intent):
    eng, llm = setup
    conv = new_conv()
    turn(eng, llm, conv, [("search_units", {"bhk": 2})], intent=intent)
    assert last_tool_result(eng, conv)["ok"]


# ------------------------------------------------------------------- remembering
def context_shown_to_model(llm):
    last = [c for c in llm.calls if c["kind"] == "ToolDecision"][-1]["messages"][-1]["content"]
    return json.loads(last.removeprefix("CONTEXT "))


def memory_shown_to_model(llm):
    return context_shown_to_model(llm).get("returning_buyer")


def test_a_returning_buyer_is_remembered(setup, engine):
    eng, llm = setup
    me = buyer("i")
    wants = Slots(bhk=3, budget_max_inr=12_000_000, locality="Gachibowli")
    turn(eng, llm, new_conv(), contact=me, slots=wants)
    turn(eng, llm, new_conv(), contact=me)
    memory = memory_shown_to_model(llm)
    assert memory["bhk"] == 3 and memory["budget_max_inr"] == 12_000_000
    assert memory["locality_pref"] == "Gachibowli"
    # repeating their own budget back is not treated as an invented price
    r = turn(eng, llm, new_conv(), contact=me, reply="Still looking under ₹1.2 crore?")
    assert r.status == "ok"


def test_memory_is_private_to_the_account_and_the_company(setup, engine):
    eng, llm = setup
    me = buyer("j")
    turn(eng, llm, new_conv(), contact=me, slots=Slots(bhk=3))
    turn(eng, llm, new_conv(), contact=buyer("k"))
    assert memory_shown_to_model(llm) is None
    turn(eng, llm, new_conv(), contact=None, slots=Slots(email=me["email"]))
    assert memory_shown_to_model(llm) is None
    with Session(engine) as s:
        assert recall(s, "kestrel_homes", "kestrel_homes:x", me["email"], NOW) == {}
        assert recall(s, T, f"{T}:x", me["email"], NOW)["bhk"] == 3


# ------------------------------------------------------------------- the company
def test_the_company_hears_about_a_cancellation(engine, seeded):
    llm, mail = FakeLLM(), Recorder()
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    eng = Engine(Deps(lambda: Session(engine), llm, lambda: NOW, auto_confirm_visits=True), saver)
    client = TestClient(create_app(eng, Settings(_env_file=None), notifier=mail))
    try:
        from tests.test_api import say
        from tests.test_auto_booking import book as book_over_http
        from tests.test_auto_booking import visit_in

        conv = new_conv()
        _, slot = book_over_http(client, llm, engine, conv)
        visit = visit_in(engine, slot)
        llm.queue(Understanding, Understanding(intent="schedule_visit"))
        llm.queue(
            ToolDecision,
            ToolDecision(action="call", tool="cancel_visit", args={"visit_id": visit.id}),
            ToolDecision(action="finish"),
        )
        assert "cancelled your visit" in say(client, conv, "cancel it").json()["reply"]
        _, subject, body = mail.sent[-1]
        assert "Site visit cancelled" in subject and "Kiran" not in subject + body
    finally:
        close_checkpointer(saver)


# ------------------------------------------------------------------ saving tokens
def test_small_talk_skips_the_second_check_but_facts_do_not(engine, seeded):
    llm = FakeLLM()
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    eng = Engine(Deps(lambda: Session(engine), llm, lambda: NOW, review="smart"), saver)
    try:
        turn(eng, llm, new_conv(), intent="greeting", reply="Hello! How can I help?")
        assert llm.count("Critique") == 0
        turn(eng, llm, new_conv(), [("search_units", {"bhk": 2})], reply="Here are some homes.")
        assert llm.count("Critique") == 1
        turn(eng, llm, new_conv(), reply="It costs 50 lakh.")
        assert llm.count("Critique") == 2
    finally:
        close_checkpointer(saver)


# ------------------------------------------------------------------ progress while replying
def test_progress_remembers_the_step_and_forgets_it():
    from frontdesk.engine.progress import Progress

    now = [0.0]
    p = Progress(clock=lambda: now[0])
    assert p.get("t") is None
    p.set("t", "lookup")
    assert p.get("t") == "lookup"
    p.set(None, "lookup")  # no chat id: ignored
    p.clear("t")
    assert p.get("t") is None
    p.set("t", "writing")
    now[0] = 1000.0  # long ago: not shown
    assert p.get("t") is None


def test_each_model_step_reports_where_the_chat_is():
    from frontdesk.engine.graph import _traced
    from frontdesk.engine.progress import STAGES, Progress
    from frontdesk.observability import NoopTracer

    seen = {}
    p = Progress()
    for node, stage in STAGES.items():
        _traced(NoopTracer(), node, lambda state: {}, p)({"thread_id": "t1"})
        seen[node] = p.get("t1")
        assert seen[node] == stage
    _traced(NoopTracer(), "send", lambda state: {}, p)({"thread_id": "t1"})  # not a visible step
    assert p.get("t1") == STAGES["reflect"]


def test_visit_times_reach_the_models_already_in_indian_time():
    from frontdesk.engine.graph import _slim

    out = _slim(
        {"data": [{"slot_id": 7, "starts_at": "2026-12-14T08:30:00+00:00", "stale": False}]}
    )
    row = out["data"][0]
    assert row == {"slot_id": 7, "starts": "Mon 14 Dec, 2:00 PM IST"}
    # Anything that is not a time is left alone.
    assert _slim({"starts_at": "soon"}) == {"starts_at": "soon"}
    assert _slim({"starts_at": "2026-12-14T05:30:00"}) == {"starts": "Mon 14 Dec, 11:00 AM IST"}


# ------------------------------------------------------------------ the buyer chooses the time
def test_the_agent_cannot_pick_a_time_the_buyer_never_chose(setup, engine):
    """A message that names no time cannot lead to a held visit, whatever the model decides."""
    eng, llm = setup
    conv, slot = new_conv(), free_slot_id(engine)
    r = turn(
        eng, llm, conv, [("hold_visit", {"slot_id": slot})], contact=buyer("a"),
        text="A-2103, the south facing one",
    )  # fmt: skip
    assert "booked" not in r.reply
    assert last_tool_result(eng, conv)["error_code"] == "not_chosen"
    with Session(engine) as s:
        assert (
            s.scalars(
                select(m.Visit).where(
                    m.Visit.slot_id == slot, m.Visit.status.in_(("confirmed", "pending_approval"))
                )
            ).first()
            is None
        )


def test_a_time_shown_earlier_can_be_chosen_with_a_plain_yes(setup, engine):
    eng, llm = setup
    conv, who = new_conv(), buyer("b")
    turn(
        eng, llm, conv, [("find_slots", {"project_name": "Lakeview Residences"})], contact=who,
        text="I want to see Lakeview",
    )  # fmt: skip
    shown = eng.graph.get_state(eng._cfg(f"{T}:{conv}")).values["offered_slots"]
    assert shown
    r = turn(
        eng,
        llm,
        conv,
        [("hold_visit", {"slot_id": shown[0]})],
        contact=who,
        text="yes the first one",
    )
    assert "is booked for" in r.reply


def test_the_held_time_must_be_the_time_the_buyer_named(setup, engine):
    eng, llm = setup
    conv, slot = new_conv(), free_slot_id(engine)
    with Session(engine) as s:
        local = s.get(m.Slot, slot).starts_at.astimezone(IST)
    wrong = f"tomorrow at {(local.hour + 3) % 24}:{local.minute:02d}"
    r = turn(eng, llm, conv, [("hold_visit", {"slot_id": slot})], contact=buyer("c"), text=wrong)
    assert "booked" not in r.reply
    assert last_tool_result(eng, conv)["error_code"] == "time_mismatch"
    right = f"tomorrow at {local.hour}:{local.minute:02d}"
    r = turn(
        eng, llm, new_conv(), [("hold_visit", {"slot_id": slot})], contact=buyer("d"), text=right
    )
    assert "is booked for" in r.reply


def test_clock_times_are_read_in_english_and_hinglish():
    from frontdesk.engine.graph import _clock_times

    assert _clock_times("tomorrow 2 pm works") == {(14, 0)}
    assert _clock_times("4:30 PM please") == {(16, 30)}
    assert _clock_times("11 am") == {(11, 0)}
    assert _clock_times("kal 2 baje") == {(2, 0), (14, 0)}
    assert _clock_times("16:30") == {(16, 30)}
    assert _clock_times("A-2103, floor 21, 600 sq ft, 62 lakh") == set()


def test_slots_hint_only_when_project_known_and_no_slots_yet():
    from frontdesk.engine.graph import _slots_hint

    assert _slots_hint({"slots": {}}) is None
    base = {"slots": {"project_name": "Kestrel Heights"}, "intent": "unit_question"}
    assert "find_slots" in _slots_hint(base)
    assert _slots_hint({**base, "offered_slots": ["s1"]}) is None
    assert _slots_hint({**base, "visit_id": "v1"}) is None
    assert _slots_hint({**base, "tool_results": [{"tool": "find_slots"}]}) is None
    assert _slots_hint({**base, "intent": "handoff_request"}) is None
