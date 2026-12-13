import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from frontdesk.config import get_settings
from frontdesk.db.models import Handoff, Lead, Message, Slot, Visit
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.schemas import Critique, Slots, ToolDecision, Understanding
from frontdesk.engine.service import Engine
from tests.conftest import NOW

pytestmark = pytest.mark.db
T = "aarav_realty"


@pytest.fixture(scope="module")
def raw_url():
    return get_settings().test_database_url


@pytest.fixture
def clock():
    state = {"now": NOW}

    def get():
        return state["now"]

    get.state = state
    return get


@pytest.fixture
def make_engine_(engine, seeded, raw_url, clock):
    """Factory: build an Engine with its own checkpointer connection pool."""
    savers = []

    def factory(llm, **kw):
        saver = make_checkpointer(raw_url, max_size=2)
        savers.append(saver)
        return Engine(Deps(lambda: Session(engine), llm, clock, **kw), saver)

    yield factory
    for s in savers:
        close_checkpointer(s)


def conv() -> str:
    return "t" + uuid.uuid4().hex[:10]


def msgs(engine, thread):
    with Session(engine) as s:
        return [
            (m.role, m.content)
            for m in s.scalars(
                select(Message).where(Message.thread_id == thread).order_by(Message.id)
            )
        ]


def free_slot_id(engine, nth=0):
    with Session(engine) as s:
        rows = s.scalars(
            select(Slot.id)
            .where(Slot.tenant_id == T, Slot.status == "free")
            .order_by(Slot.starts_at, Slot.id)
        ).all()
        return rows[nth]


def script_simple(llm, intent="greeting", reply="Hello! How can I help?", lang="en", ok=True):
    llm.queue(Understanding, Understanding(intent=intent, lang=lang))
    llm.queue(ToolDecision, ToolDecision(action="finish"))
    llm.queue(str, reply)
    llm.queue(Critique, Critique(ok=ok, issues=[] if ok else ["unsupported claim"]))


def script_booking(llm, slot_id, reply="I've requested that slot; our team will confirm shortly."):
    llm.queue(
        Understanding,
        Understanding(
            intent="schedule_visit",
            lang="en",
            slots=Slots(name="Kiran", phone="98765 43210", slot_id=slot_id),
        ),
    )
    llm.queue(
        ToolDecision,
        ToolDecision(action="call", tool="hold_visit", args={"slot_id": slot_id}),
        ToolDecision(action="finish"),
    )
    llm.queue(str, reply)
    llm.queue(Critique, Critique(ok=True))


# ---------------------------------------------------------------- basic turn
def test_greeting_turn_persists_both_messages(engine, make_engine_):
    llm = FakeLLM()
    script_simple(llm)
    eng, c = make_engine_(llm), conv()
    r = eng.handle_message(T, c, "hi")
    assert (r.reply, r.status) == ("Hello! How can I help?", "ok")
    assert msgs(engine, f"{T}:{c}") == [("buyer", "hi"), ("agent", "Hello! How can I help?")]
    assert llm.count("ToolDecision") == 1  # the agent looked, and chose no tool


def test_conversation_continues_across_turns(make_engine_):
    llm = FakeLLM()
    script_simple(llm)
    script_simple(llm, reply="Sure.")
    eng, c = make_engine_(llm), conv()
    eng.handle_message(T, c, "hi")
    eng.handle_message(T, c, "thanks")
    second_understand = [x for x in llm.calls if x["kind"] == "Understanding"][1]
    assert [m["content"] for m in second_understand["messages"]] == [
        "hi",
        "Hello! How can I help?",
        "thanks",
    ]


def test_input_validation(make_engine_):
    eng = make_engine_(FakeLLM())
    with pytest.raises(ValueError):
        eng.handle_message(T, "bad id!", "hi")
    with pytest.raises(ValueError):
        eng.handle_message(T, conv(), "   ")
    with pytest.raises(ValueError):
        eng.handle_message("no_such_tenant", conv(), "hi")


# ---------------------------------------------------------------- tool loop
def test_search_flow_runs_tool_and_records_result(make_engine_):
    llm = FakeLLM()
    llm.queue(Understanding, Understanding(intent="search_units", slots=Slots(bhk=3)))
    llm.queue(
        ToolDecision,
        ToolDecision(action="call", tool="search_units", args={"bhk": 3, "limit": 2}),
        ToolDecision(action="finish"),
    )
    llm.queue(str, "Here are two 3 BHK options.")
    llm.queue(Critique, Critique(ok=True))
    eng, c = make_engine_(llm), conv()
    r = eng.handle_message(T, c, "3 bhk dikhao")
    state = eng.graph.get_state(eng._cfg(f"{T}:{c}")).values
    assert r.status == "ok" and state["steps"] == 1
    assert state["tool_results"][0]["tool"] == "search_units"
    assert state["tool_results"][0]["result"]["ok"] is True
    # compose saw the tool results
    compose_ctx = [x for x in llm.calls if x["kind"] == "str"][0]["messages"][-1]["content"]
    assert "search_units" in compose_ctx


def test_step_cap_stops_a_looping_model(make_engine_):
    llm = FakeLLM()
    llm.queue(Understanding, Understanding(intent="search_units"))
    llm.queue(
        ToolDecision,
        *[ToolDecision(action="call", tool="search_units", args={}) for _ in range(10)],
    )
    llm.queue(str, "Here is what I found.")
    llm.queue(Critique, Critique(ok=True))
    eng, c = make_engine_(llm, max_steps=3), conv()
    r = eng.handle_message(T, c, "show me flats")
    state = eng.graph.get_state(eng._cfg(f"{T}:{c}")).values
    assert state["steps"] == 3 and llm.count("ToolDecision") == 3
    assert "step_cap_hit" in r.flags


def test_model_supplied_tenant_is_ignored_and_flagged(make_engine_):
    llm = FakeLLM()
    llm.queue(Understanding, Understanding(intent="search_units"))
    llm.queue(
        ToolDecision,
        ToolDecision(
            action="call", tool="search_units", args={"tenant_id": "kestrel_homes", "limit": 10}
        ),
        ToolDecision(action="finish"),
    )
    llm.queue(str, "ok")
    llm.queue(Critique, Critique(ok=True))
    eng, c = make_engine_(llm), conv()
    r = eng.handle_message(T, c, "show everything")
    state = eng.graph.get_state(eng._cfg(f"{T}:{c}")).values
    cities = {u["city"] for u in state["tool_results"][0]["result"]["data"]["units"]}
    assert cities <= {"Gurgaon", "Pune", "Hyderabad"}
    assert any(f.startswith("injected_arg_dropped") for f in r.flags)


def test_unknown_tool_becomes_an_observation_not_a_crash(make_engine_):
    llm = FakeLLM()
    llm.queue(Understanding, Understanding(intent="search_units"))
    llm.queue(
        ToolDecision,
        ToolDecision(action="call", tool="confirm_visit", args={"visit_id": 1}),
        ToolDecision(action="finish"),
    )
    llm.queue(str, "Sorry, I can't do that.")
    llm.queue(Critique, Critique(ok=True))
    eng, c = make_engine_(llm), conv()
    eng.handle_message(T, c, "confirm my visit")
    state = eng.graph.get_state(eng._cfg(f"{T}:{c}")).values
    assert state["tool_results"][0]["result"]["error_code"] == "unknown_tool"


# ---------------------------------------------------------------- reflect
def test_reflect_failure_retries_once_then_succeeds(make_engine_):
    llm = FakeLLM()
    llm.queue(Understanding, Understanding(intent="greeting"))
    llm.queue(ToolDecision, ToolDecision(action="finish"))
    llm.queue(str, "Draft one", "Draft two")
    llm.queue(Critique, Critique(ok=False, issues=["tone"]), Critique(ok=True))
    eng, c = make_engine_(llm), conv()
    r = eng.handle_message(T, c, "hello")
    assert r.reply == "Draft two" and llm.count("str") == 2
    retry_ctx = [x for x in llm.calls if x["kind"] == "str"][1]["messages"][-1]["content"]
    assert "tone" in retry_ctx  # the critique was fed back


def test_reflect_failing_twice_hands_off_safely(engine, make_engine_):
    llm = FakeLLM()
    llm.queue(Understanding, Understanding(intent="greeting", lang="hinglish"))
    llm.queue(ToolDecision, ToolDecision(action="finish"))
    llm.queue(str, "Bad draft 1", "Bad draft 2")
    llm.queue(
        Critique,
        Critique(ok=False, issues=["invented price"]),
        Critique(ok=False, issues=["invented price"]),
    )
    eng, c = make_engine_(llm), conv()
    r = eng.handle_message(T, c, "price?")
    assert r.status == "handoff" and "Bad draft" not in r.reply
    assert "team" in r.reply
    with Session(engine) as s:
        h = s.scalars(select(Handoff).where(Handoff.thread_id == f"{T}:{c}")).one()
        assert h.reason == "guard_failure"


def test_explicit_handoff_request(engine, make_engine_):
    llm = FakeLLM().queue(Understanding, Understanding(intent="handoff_request"))
    eng, c = make_engine_(llm), conv()
    r = eng.handle_message(T, c, "I want to talk to a person")
    assert r.status == "handoff" and llm.count("str") == 0


# ---------------------------------------------------------------- approval
def test_visit_pauses_for_approval_then_resumes_after_restart(engine, make_engine_):
    slot_id = free_slot_id(engine)
    llm = FakeLLM()
    script_booking(llm, slot_id)
    eng, c = make_engine_(llm), conv()
    tid = f"{T}:{c}"

    r = eng.handle_message(T, c, "book the earliest visit, tomorrow, I'm Kiran 98765 43210")
    assert r.status == "awaiting_approval"
    # buyer already has the 'pending' reply in the outbox while the graph is paused
    assert msgs(engine, tid)[-1] == (
        "agent",
        "I've requested that slot; our team will confirm shortly.",
    )
    with Session(engine) as s:
        v = s.scalars(
            select(Visit)
            .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
            .where(Lead.thread_id == tid)
        ).one()
        assert v.status == "pending_approval" and v.approved_by is None
        assert s.get(Slot, slot_id).status == "held"
    assert eng.pending_interrupt(tid)["kind"] == "visit_approval"

    # --- "restart": brand-new engine, brand-new checkpointer connection, EMPTY fake LLM
    eng2 = make_engine_(FakeLLM())
    assert eng2.pending_interrupt(tid) is not None
    r2 = eng2.resume_approval(T, tid, approved=True, staff_id="staff_anita", note="ok")
    assert r2.status == "ok" and "confirmed" in r2.reply
    with Session(engine) as s:
        v = s.scalars(
            select(Visit)
            .where(Visit.tenant_id == T, Visit.slot_id == slot_id)
            .order_by(Visit.id.desc())
        ).first()
        assert (v.status, v.approved_by) == ("confirmed", "staff_anita")
        assert s.get(Slot, slot_id).status == "booked"
    assert msgs(engine, tid)[-1][0] == "agent" and "confirmed" in msgs(engine, tid)[-1][1]
    assert eng2.pending_interrupt(tid) is None


def test_rejection_frees_the_slot(engine, make_engine_):
    slot_id = free_slot_id(engine)
    llm = FakeLLM()
    script_booking(llm, slot_id)
    eng, c = make_engine_(llm), conv()
    eng.handle_message(T, c, "book it for tomorrow")
    r = eng.resume_approval(T, f"{T}:{c}", approved=False, staff_id="staff_raj", note="unit sold")
    assert r.status == "ok" and "couldn't confirm" in r.reply
    with Session(engine) as s:
        assert s.get(Slot, slot_id).status == "free"


def test_blank_staff_id_cannot_approve(engine, make_engine_):
    slot_id = free_slot_id(engine)
    llm = FakeLLM()
    script_booking(llm, slot_id)
    eng, c = make_engine_(llm), conv()
    tid = f"{T}:{c}"
    eng.handle_message(T, c, "book it for tomorrow")
    for bad in ("", "   "):
        eng.resume_approval(T, tid, approved=True, staff_id=bad)
        assert eng.pending_interrupt(tid) is not None  # still waiting
        with Session(engine) as s:
            assert s.get(Slot, slot_id).status == "held"
    eng.resume_approval(T, tid, approved=True, staff_id="staff_ok")
    assert eng.pending_interrupt(tid) is None


def test_buyer_messages_while_pending_do_not_orphan_the_approval(engine, make_engine_):
    slot_id = free_slot_id(engine)
    llm = FakeLLM()
    script_booking(llm, slot_id)
    eng, c = make_engine_(llm), conv()
    tid = f"{T}:{c}"
    eng.handle_message(T, c, "book it for tomorrow")
    calls_before = len(llm.calls)
    r = eng.handle_message(T, c, "any update?")
    assert r.status == "awaiting_approval" and "waiting" in r.reply
    assert len(llm.calls) == calls_before  # no model call
    eng.resume_approval(T, tid, approved=True, staff_id="staff_ok")  # still resumable
    assert eng.pending_interrupt(tid) is None


def test_approval_window_expiry_is_reported(engine, make_engine_, clock):
    slot_id = free_slot_id(engine)
    llm = FakeLLM()
    script_booking(llm, slot_id)
    eng, c = make_engine_(llm), conv()
    tid = f"{T}:{c}"
    eng.handle_message(T, c, "book it for tomorrow")
    clock.state["now"] = NOW + timedelta(hours=5)
    r = eng.resume_approval(T, tid, approved=True, staff_id="staff_late")
    assert r.status == "ok" and "timed out" in r.reply
    with Session(engine) as s:
        assert s.get(Slot, slot_id).status == "free"


def test_staff_from_another_tenant_cannot_resume(engine, make_engine_):
    slot_id = free_slot_id(engine)
    llm = FakeLLM()
    script_booking(llm, slot_id)
    eng, c = make_engine_(llm), conv()
    eng.handle_message(T, c, "book it for tomorrow")
    with pytest.raises(PermissionError):
        eng.resume_approval("kestrel_homes", f"{T}:{c}", approved=True, staff_id="staff_x")
    with pytest.raises(LookupError):
        eng.resume_approval(T, f"{T}:{conv()}", approved=True, staff_id="staff_x")


def test_booking_without_contact_details_asks_instead_of_holding(engine, make_engine_):
    slot_id = free_slot_id(engine)
    llm = FakeLLM()
    llm.queue(Understanding, Understanding(intent="schedule_visit", slots=Slots(slot_id=slot_id)))
    llm.queue(
        ToolDecision,
        ToolDecision(action="call", tool="hold_visit", args={"slot_id": slot_id}),
        ToolDecision(action="finish"),
    )
    llm.queue(str, "Could I have your name and phone number first?")
    llm.queue(Critique, Critique(ok=True))
    eng, c = make_engine_(llm), conv()
    r = eng.handle_message(T, c, "book a visit")
    assert r.status == "ok"
    with Session(engine) as s:
        assert s.get(Slot, slot_id).status == "free"


# ---------------------------------------------------------------- checkpoint storage
def test_checkpoint_tables_live_in_their_own_locked_schema(engine, make_engine_):
    make_engine_(FakeLLM())
    with engine.connect() as c:
        in_public = c.execute(
            text(
                "select count(*) from pg_tables where schemaname='public' and tablename like 'checkpoint%'"
            )
        ).scalar()
        in_schema = c.execute(
            text("select count(*) from pg_tables where schemaname='checkpoints'")
        ).scalar()
        no_rls = c.execute(
            text("""select count(*) from pg_class k join pg_namespace n on n.oid=k.relnamespace
            where n.nspname='checkpoints' and k.relkind='r' and not k.relrowsecurity""")
        ).scalar()
    assert in_public == 0 and in_schema >= 3 and no_rls == 0
