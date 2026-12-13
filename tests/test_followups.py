import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.config import Settings, get_settings
from frontdesk.db import models as m
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM, LLMError
from frontdesk.engine.service import Engine
from frontdesk.followups.agent import FollowupStep, decide, tool_lines
from frontdesk.followups.runner import FollowupError, approve, run_cycle, settle_decision
from frontdesk.notifications.notify import NoopNotifier
from frontdesk.observability import RecordingTracer
from frontdesk.tools import call_tool
from tests.conftest import NOW
from tests.test_api import OTHER, T, staff_h

pytestmark = pytest.mark.db
CFG = Settings(_env_file=None)


class Mailbox:
    enabled = True

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, tenant_id=None):
        self.sent.append((to, subject, body))
        return True


def call(tool, **args):
    import json

    return FollowupStep(action="call", tool=tool, args_json=json.dumps(args))


def send(text, reason="worth a nudge"):
    return FollowupStep(action="send", message=text, reason=reason)


def wait(days=3, reason="too soon"):
    return FollowupStep(action="wait", wait_days=days, reason=reason)


def flag(reason="needs a person"):
    return FollowupStep(action="flag_staff", reason=reason)


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def deps(engine, llm):
    return Deps(lambda: Session(engine), llm, lambda: NOW, tracer=RecordingTracer())


@pytest.fixture
def world(engine, seeded):
    """Real committed rows for the agent to find, removed afterwards. Sample leads are parked
    as 'closed' so only the ones a test makes are eligible."""
    made = {"leads": [], "slots": [], "visits": []}
    with Session(engine) as s, s.begin():
        parked = dict(s.execute(select(m.Lead.id, m.Lead.status)).all())
        s.execute(update(m.Lead).values(status="closed"))
        modes = dict(s.execute(select(m.Tenant.tenant_id, m.Tenant.followup_mode)).all())
    n = 0

    def lead(
        *, silent_days=3, email="asha@x.test", name="Asha Rao", lang="en", status="qualified",
        buyer_said=("I want a 2 BHK in Hinjewadi under 90 lakh",), facts=None, visit=None,
        bhk=2, budget=9_000_000,
    ):  # fmt: skip
        nonlocal n
        n += 1
        with Session(engine) as s, s.begin():
            ld = m.Lead(
                tenant_id=T, thread_id=f"{T}:fu{uuid.uuid4().hex}", name=name, email=email,
                phone="+919876543210", lang=lang, status=status, bhk=bhk,
                budget_max_inr=budget, facts=facts or {}, score=60,
            )  # fmt: skip
            s.add(ld)
            s.flush()
            for text in buyer_said:
                s.add(
                    m.Message(
                        tenant_id=T, thread_id=ld.thread_id, role="buyer", content=text,
                        created_at=NOW - timedelta(days=silent_days),
                    )
                )  # fmt: skip
            if visit is not None:  # hours from NOW that the visit starts (negative = past)
                project = s.scalars(select(m.Project).where(m.Project.tenant_id == T)).first()
                starts = NOW + timedelta(hours=visit, minutes=n)
                slot = m.Slot(
                    tenant_id=T, project_id=project.id, starts_at=starts,
                    ends_at=starts + timedelta(minutes=30), status="booked", as_of=NOW,
                )  # fmt: skip
                s.add(slot)
                s.flush()
                v = m.Visit(tenant_id=T, lead_id=ld.id, slot_id=slot.id, status="confirmed")
                s.add(v)
                s.flush()
                made["slots"].append(slot.id)
                made["visits"].append(v.id)
            made["leads"].append(ld.id)
            return ld.id, ld.thread_id

    def mode(value, tenant=T):
        with Session(engine) as s, s.begin():
            s.execute(
                update(m.Tenant).where(m.Tenant.tenant_id == tenant).values(followup_mode=value)
            )

    def rows(lead_id=None):
        with Session(engine) as s:
            q = select(m.FollowUp).where(m.FollowUp.tenant_id == T).order_by(m.FollowUp.id)
            if lead_id:
                q = q.where(m.FollowUp.lead_id == lead_id)
            return list(s.scalars(q))

    def chat(thread):
        with Session(engine) as s:
            return list(
                s.scalars(
                    select(m.Message).where(m.Message.thread_id == thread).order_by(m.Message.id)
                )
            )

    yield lead, mode, rows, chat
    with Session(engine) as s, s.begin():
        ids = made["leads"]
        s.execute(delete(m.FollowUp).where(m.FollowUp.lead_id.in_(ids)))
        s.execute(delete(m.Handoff).where(m.Handoff.lead_id.in_(ids)))
        s.execute(delete(m.Visit).where(m.Visit.id.in_(made["visits"])))
        s.execute(delete(m.Slot).where(m.Slot.id.in_(made["slots"])))
        s.execute(
            delete(m.Message).where(
                m.Message.thread_id.in_(select(m.Lead.thread_id).where(m.Lead.id.in_(ids)))
            )
        )
        s.execute(delete(m.Lead).where(m.Lead.id.in_(ids)))
        for lid, status in parked.items():
            s.execute(update(m.Lead).where(m.Lead.id == lid).values(status=status))
        for tid, value in modes.items():
            s.execute(update(m.Tenant).where(m.Tenant.tenant_id == tid).values(followup_mode=value))


def cycle(deps, notifier=None, cfg=CFG, now=NOW):
    return run_cycle(deps, notifier or NoopNotifier(), cfg, now)


GOOD = "Hi Asha, you were looking at 2 BHKs in Hinjewadi. Would you like to see a few this weekend?"


# =========================================================== the agent decides, with tools
def test_the_agent_looks_before_it_decides(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead()
    llm.queue(
        FollowupStep,
        call("lead_overview"),
        call("recent_chat", limit=4),
        send(GOOD, "they asked for 2 BHK and went quiet"),
    )
    cycle(deps)
    (f,) = rows(lid)
    assert f.status == "pending_approval" and f.body == GOOD
    assert f.steps == [{"tool": "lead_overview", "ok": True}, {"tool": "recent_chat", "ok": True}]
    assert llm.count("FollowupStep") == 3
    # what it saw first reached the model, and the buyer's own words did too
    seen = llm.calls[2]["messages"][0]["content"]
    assert "Asha" in seen and "Hinjewadi" in seen and "email_on_file" in seen


def test_the_agent_can_look_up_homes_to_mention(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead()
    llm.queue(
        FollowupStep,
        call("lead_overview"),
        call("recommend_units", bhk=2, budget_max_inr=9_000_000, locality="Hinjewadi", limit=2),
        send(
            "Hi Asha, a couple of 2 BHKs in Hinjewadi fit your budget. I will confirm the "
            "latest availability with the team first. Shall I share them?"
        ),
    )
    cycle(deps)
    (f,) = rows(lid)
    assert [s["tool"] for s in f.steps] == ["lead_overview", "recommend_units"]
    assert f.status == "pending_approval", f.reason


def test_the_agent_can_choose_to_wait_or_to_call_a_person(deps, llm, world):
    lead, mode, rows, chat = world
    a, _ = lead()
    b, _ = lead(name="Ravi")
    llm.queue(FollowupStep, wait(5, "they only asked once"), flag("asked about a complaint"))
    stats = cycle(deps)
    (fa,), (fb,) = rows(a), rows(b)
    assert (fa.status, fb.status) == ("waited", "flagged")
    assert fa.not_before == NOW + timedelta(days=5) and fb.reason == "asked about a complaint"
    assert stats["waited"] == 1 and stats["flagged"] == 1
    # a waiting lead is left alone until the date, a flagged one until staff handle it
    assert cycle(deps)["waited"] == 0 and len(rows(a)) == 1


def test_it_can_only_look_never_act(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead()
    assert "hold_visit" not in tool_lines() and "cancel_visit" not in tool_lines()
    llm.queue(
        FollowupStep,
        call("hold_visit", slot_id=1),
        call("cancel_visit", visit_id=1),
        wait(1),
    )
    cycle(deps)
    (f,) = rows(lid)
    assert f.steps == [{"tool": "hold_visit", "ok": False}, {"tool": "cancel_visit", "ok": False}]


def test_the_agent_gives_up_after_its_step_limit(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead()
    llm.queue(FollowupStep, *[call("lead_overview")] * 10)
    cycle(deps, cfg=Settings(_env_file=None, followup_max_steps=2))
    (f,) = rows(lid)
    assert f.status == "waited" and "step limit" in f.reason
    assert llm.count("FollowupStep") == 3  # two looks, then forced to decide


# ====================================================================== the safety net
@pytest.mark.parametrize(
    "text,why",
    [
        ("Hi Asha, the 2 BHK is only ₹55 lakh, shall we book?", "price_not_from_tools"),
        ("Hi, pay the token amount by UPI to hold it", "payment_solicitation"),
        ("Hi, see it at https://evil.example/x", "contains_link"),
        ("Hi, call me on 98765 43210 today", "contains_phone_number"),
        ("This will double your money, guaranteed returns", "return_promise"),
        ("Hi " + "so long " * 200, "too_long"),
    ],
)
def test_an_unsafe_draft_is_never_sent_and_goes_to_a_person(deps, llm, world, text, why):
    lead, mode, rows, chat = world
    mode("auto")
    lid, thread = lead()
    llm.queue(FollowupStep, send(text))
    mailbox = Mailbox()
    cycle(deps, mailbox)
    (f,) = rows(lid)
    assert f.status == "flagged" and why in f.reason and f.body is None
    assert not mailbox.sent and not [x for x in chat(thread) if x.role == "agent"]


def test_a_price_the_buyer_said_themselves_is_fine(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead()
    llm.queue(
        FollowupStep, send("Hi Asha, still looking under ₹90 lakh? I can send a few options.")
    )
    cycle(deps)
    assert rows(lid)[0].status == "pending_approval"


def test_it_cannot_send_where_there_is_no_email(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead(email=None)
    llm.queue(FollowupStep, send(GOOD))
    cycle(deps)
    (f,) = rows(lid)
    assert f.status == "flagged" and "No email" in f.reason


def test_what_the_company_hides_stays_hidden_from_the_agent(deps, llm, world, engine):
    lead, mode, rows, chat = world
    lid, _ = lead()
    with Session(engine) as s, s.begin():
        s.execute(update(m.Tenant).where(m.Tenant.tenant_id == T).values(hidden_fields=["price"]))
    try:
        llm.queue(FollowupStep, call("recommend_units", bhk=2, budget_max_inr=9_000_000), wait(1))
        cycle(deps)
        seen = llm.calls[1]["messages"][0]["content"]
        assert "price_display" not in seen and "price_inr" not in seen.replace("budget_max_inr", "")
    finally:
        with Session(engine) as s, s.begin():
            s.execute(update(m.Tenant).where(m.Tenant.tenant_id == T).values(hidden_fields=[]))


# ================================================================ who gets looked at at all
def test_nobody_is_looked_at_when_the_company_has_it_off(deps, llm, world):
    lead, mode, rows, chat = world
    mode("off")
    lead()
    assert cycle(deps) == {} and llm.calls == []


def test_nothing_happens_at_night(deps, llm, world):
    lead, mode, rows, chat = world
    lead()
    night = NOW.replace(hour=0)  # 05:30 IST
    assert cycle(deps, now=night) == {} and llm.calls == []


def test_the_switch_for_the_whole_system(deps, llm, world):
    lead, mode, rows, chat = world
    lead()
    assert cycle(deps, cfg=Settings(_env_file=None, followups_enabled=False)) == {}
    assert llm.calls == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"silent_days": 1},  # only just wrote
        {"silent_days": 30},  # too long ago to chase
        {"status": "closed"},
        {"status": "handoff"},
        {"facts": {"no_followups": True}},  # asked us to stop
        {"visit": 24},  # has an upcoming visit
    ],
)
def test_leads_that_should_be_left_alone_are_not_looked_at(deps, llm, world, kwargs):
    lead, mode, rows, chat = world
    lead(**kwargs)
    cycle(deps)
    assert llm.calls == []


def test_a_lead_with_a_person_already_on_it_is_left_alone(deps, llm, world, engine):
    lead, mode, rows, chat = world
    lid, thread = lead()
    with Session(engine) as s, s.begin():
        s.add(m.Handoff(tenant_id=T, lead_id=lid, thread_id=thread, reason="other"))
    cycle(deps)
    assert llm.calls == []


def test_a_visit_that_just_happened_is_the_reason_to_look(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead(silent_days=0, visit=-5)  # wrote today, but visited 5 hours ago
    llm.queue(FollowupStep, call("lead_overview"), wait(1))
    cycle(deps)
    (f,) = rows(lid)
    assert f.trigger == "after_visit"
    assert "visit took place" in llm.calls[0]["messages"][0]["content"]
    seen = llm.calls[1]["messages"][0]["content"]
    assert '"happened":true' in seen


def test_each_check_only_looks_at_so_many_leads(deps, llm, world):
    lead, mode, rows, chat = world
    for i in range(3):
        lead(name=f"Buyer {i}")
    llm.queue(FollowupStep, wait(), wait(), wait())
    cycle(deps, cfg=Settings(_env_file=None, followup_max_per_cycle=2))
    assert llm.count("FollowupStep") == 2


def test_a_lead_is_not_chased_more_than_twice_or_too_often(deps, llm, world, engine):
    lead, mode, rows, chat = world
    old, _ = lead()
    recent, _ = lead(name="Ravi")
    with Session(engine) as s, s.begin():
        for _ in range(2):  # two already sent, long ago
            s.add(
                m.FollowUp(
                    tenant_id=T,
                    lead_id=old,
                    trigger="quiet",
                    status="sent",
                    created_at=NOW - timedelta(days=9),
                )  # fmt: skip
            )
        s.add(  # one sent a day ago
            m.FollowUp(
                tenant_id=T,
                lead_id=recent,
                trigger="quiet",
                status="sent",
                created_at=NOW - timedelta(days=1),
            )  # fmt: skip
        )
    cycle(deps)
    assert llm.calls == []


def test_the_model_being_down_stops_the_check_and_leaves_no_trace(deps, world):
    lead, mode, rows, chat = world
    lid, _ = lead()

    class Down:
        def structured(self, *a, **k):
            raise LLMError("no credit")

    deps.llm = Down()
    assert cycle(deps)["model_unavailable"] == 1
    assert rows(lid) == []  # nothing marked, so it is tried again next time


def test_a_lead_already_being_drafted_is_skipped_and_a_dead_draft_is_cleared(
    deps, llm, world, engine
):
    lead, mode, rows, chat = world
    busy, _ = lead()
    dead, _ = lead(name="Ravi")
    with Session(engine) as s, s.begin():
        s.add(m.FollowUp(tenant_id=T, lead_id=busy, trigger="quiet", status="drafting",
                         created_at=NOW + timedelta(minutes=5)))  # fmt: skip
        s.add(m.FollowUp(tenant_id=T, lead_id=dead, trigger="quiet", status="drafting",
                         created_at=NOW - timedelta(hours=1)))  # fmt: skip
    llm.queue(FollowupStep, wait())
    cycle(deps)
    assert [f.status for f in rows(busy)] == ["drafting"]
    assert [f.status for f in rows(dead)] == ["waited"]


# ===================================================================== sending and approval
def test_in_approval_mode_nothing_goes_out_until_staff_say_so(deps, llm, world):
    lead, mode, rows, chat = world
    mode("approval")
    lid, thread = lead()
    llm.queue(FollowupStep, send(GOOD))
    mailbox = Mailbox()
    cycle(deps, mailbox)
    (f,) = rows(lid)
    assert f.status == "pending_approval"
    assert not mailbox.sent and not [x for x in chat(thread) if x.role == "agent"]

    sent = approve(deps, mailbox, CFG, T, f.id, "staff_anita", None, NOW)
    assert sent.status == "sent" and sent.decided_by == "staff_anita" and sent.emailed
    (msg,) = [x for x in chat(thread) if x.role == "agent"]
    assert msg.content == GOOD and msg.meta == {"followup": f.id}
    (to, subject, body) = mailbox.sent[0]
    assert to == "asha@x.test" and "A note about your home search" in subject
    assert body.startswith(GOOD) and f"/c/{T}" in body and "stop messages" in body


def test_staff_can_edit_before_sending(deps, llm, world):
    lead, mode, rows, chat = world
    lid, thread = lead()
    llm.queue(FollowupStep, send(GOOD))
    cycle(deps)
    (f,) = rows(lid)
    approve(deps, Mailbox(), CFG, T, f.id, "staff_anita", "Hi Asha, how is the search going?", NOW)
    assert [x.content for x in chat(thread) if x.role == "agent"] == [
        "Hi Asha, how is the search going?"
    ]
    assert rows(lid)[0].body == "Hi Asha, how is the search going?"


def test_an_edited_message_must_still_be_a_sensible_length(deps, llm, world):
    lead, mode, rows, chat = world
    lid, _ = lead()
    llm.queue(FollowupStep, send(GOOD))
    cycle(deps)
    (f,) = rows(lid)
    for bad in ("   ", "x" * 601):
        with pytest.raises(FollowupError) as e:
            approve(deps, Mailbox(), CFG, T, f.id, "staff_anita", bad, NOW)
        assert e.value.code == "bad_text"


def test_in_automatic_mode_it_sends_within_the_limits(deps, llm, world):
    lead, mode, rows, chat = world
    mode("auto")
    lid, thread = lead()
    llm.queue(FollowupStep, send(GOOD))
    mailbox = Mailbox()
    stats = cycle(deps, mailbox)
    (f,) = rows(lid)
    assert stats["sent"] == 1 and f.status == "sent" and f.decided_by == "agent" and f.emailed
    assert [x.content for x in chat(thread) if x.role == "agent"] == [GOOD]
    # and it does not message again the next time round
    cycle(deps, mailbox)
    assert len(mailbox.sent) == 1 and len(rows(lid)) == 1


def test_a_chat_only_buyer_still_gets_the_message_in_their_chat(deps, llm, world):
    lead, mode, rows, chat = world
    mode("auto")
    lid, thread = lead()
    llm.queue(FollowupStep, send(GOOD))
    cycle(deps, NoopNotifier())  # email switched off
    assert rows(lid)[0].status == "sent" and not rows(lid)[0].emailed
    assert len([x for x in chat(thread) if x.role == "agent"]) == 1


def test_a_draft_cannot_be_sent_twice(deps, llm, world):
    lead, mode, rows, chat = world
    lid, thread = lead()
    llm.queue(FollowupStep, send(GOOD))
    cycle(deps)
    (f,) = rows(lid)
    approve(deps, Mailbox(), CFG, T, f.id, "a", None, NOW)
    with pytest.raises(FollowupError) as e:
        approve(deps, Mailbox(), CFG, T, f.id, "b", None, NOW)
    assert e.value.code == "not_pending"
    assert len([x for x in chat(thread) if x.role == "agent"]) == 1


def test_if_the_buyer_wrote_in_the_meantime_the_draft_is_dropped(deps, llm, world, engine):
    lead, mode, rows, chat = world
    lid, thread = lead()
    llm.queue(FollowupStep, send(GOOD))
    cycle(deps)
    (f,) = rows(lid)
    with Session(engine) as s, s.begin():
        s.add(m.Message(tenant_id=T, thread_id=thread, role="buyer", content="Hello again"))
    with pytest.raises(FollowupError) as e:
        approve(deps, Mailbox(), CFG, T, f.id, "a", None, NOW)
    assert e.value.code == "buyer_replied" and rows(lid)[0].status == "dismissed"


def test_staff_can_reject_a_draft_and_dismiss_a_flag(deps, llm, world):
    lead, mode, rows, chat = world
    a, _ = lead()
    b, _ = lead(name="Ravi")
    llm.queue(FollowupStep, send(GOOD), flag())
    cycle(deps)
    fa, fb = rows(a)[0], rows(b)[0]
    settle_decision(deps, T, fa.id, "rejected", "staff_anita", NOW)
    settle_decision(deps, T, fb.id, "dismissed", "staff_anita", NOW)
    assert rows(a)[0].status == "rejected" and rows(b)[0].status == "dismissed"
    with pytest.raises(FollowupError):
        settle_decision(deps, T, fa.id, "rejected", "staff_anita", NOW)  # already decided


# ============================================================== the buyer can say stop
def test_asking_to_stop_ends_follow_ups_and_drops_a_waiting_draft(deps, llm, world, engine):
    lead, mode, rows, chat = world
    lid, thread = lead()
    llm.queue(FollowupStep, send(GOOD))
    cycle(deps)
    (f,) = rows(lid)
    with Session(engine) as s, s.begin():
        res, _ = call_tool(
            "stop_followups", {}, db=s, tenant_id=T, now=NOW,
            ctx={"thread_id": thread, "lead_id": lid},
        )  # fmt: skip
        assert res.ok and res.data.stopped
    assert rows(lid)[0].status == "dismissed"
    with Session(engine) as s:
        assert s.get(m.Lead, lid).facts["no_followups"] is True
    cycle(deps)  # and the agent never looks at them again
    assert llm.count("FollowupStep") == 1


def test_a_model_cannot_stop_someone_elses_follow_ups(db):
    other = m.Lead(tenant_id=T, thread_id=f"{T}:other1", name="X")
    mine = m.Lead(tenant_id=T, thread_id=f"{T}:mine1", name="Y")
    db.add_all([other, mine])
    db.flush()
    # lead_id / thread_id are filled in by the engine; a model-supplied one is dropped
    res, dropped = call_tool(
        "stop_followups", {"thread_id": other.thread_id, "lead_id": other.id}, db=db, tenant_id=T,
        now=NOW, ctx={"thread_id": mine.thread_id, "lead_id": mine.id},
    )  # fmt: skip
    assert dropped == ["lead_id", "thread_id"] and res.ok
    db.refresh(other)
    db.refresh(mine)
    assert not other.facts.get("no_followups") and mine.facts["no_followups"] is True


# ====================================================================== the staff API
@pytest.fixture
def client(engine, seeded, llm):
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    d = Deps(lambda: Session(engine), llm, lambda: NOW, tracer=RecordingTracer())
    yield TestClient(create_app(Engine(d, saver), Settings(_env_file=None)))
    close_checkpointer(saver)


def test_staff_review_drafts_over_http(client, deps, llm, world):
    lead, mode, rows, chat = world
    a, thread = lead()
    b, _ = lead(name="Ravi")
    llm.queue(FollowupStep, call("lead_overview"), send(GOOD), flag("wants a callback"))
    cycle(deps)

    open_ = client.get("/v1/staff/followups", headers=staff_h()).json()["followups"]
    mine = {x["lead"]["id"]: x for x in open_}
    assert mine[a]["status"] == "pending_approval" and mine[a]["body"] == GOOD
    assert mine[a]["looked_at"] == ["lead_overview"] and mine[a]["lead"]["band"] == "warm"
    assert mine[b]["status"] == "flagged" and mine[b]["reason"] == "wants a callback"
    # another company's staff see none of it, and cannot touch it
    assert client.get("/v1/staff/followups", headers=staff_h(OTHER)).json()["followups"] == []
    fid = mine[a]["id"]
    assert (
        client.post(
            f"/v1/staff/followups/{fid}/approve", json={}, headers=staff_h(OTHER)
        ).status_code
        == 404
    )

    r = client.post(
        f"/v1/staff/followups/{fid}/approve",
        json={"body": "Hi Asha, still searching?"},
        headers=staff_h(who="staff_rahul"),
    )
    assert r.status_code == 200 and r.json()["status"] == "sent"
    assert chat(thread)[-1].content == "Hi Asha, still searching?"
    again = client.post(f"/v1/staff/followups/{fid}/approve", json={}, headers=staff_h())
    assert again.status_code == 409 and again.json()["error"]["code"] == "not_pending"

    assert (
        client.post(f"/v1/staff/followups/{mine[b]['id']}/dismiss", headers=staff_h()).status_code
        == 200
    )
    history = client.get("/v1/staff/followups?view=history", headers=staff_h()).json()["followups"]
    assert {x["status"] for x in history if x["lead"]["id"] in (a, b)} == {"sent", "dismissed"}
    assert client.get("/v1/staff/followups?view=nope", headers=staff_h()).status_code == 422


def test_a_company_chooses_how_much_the_agent_may_do(client, world):
    first = client.get("/v1/staff/company", headers=staff_h()).json()
    assert first["followup_mode"] == "approval"
    body = {"name": first["name"], "followup_mode": "auto"}
    assert (
        client.post("/v1/staff/company", json=body, headers=staff_h()).json()["followup_mode"]
        == "auto"
    )
    assert (
        client.post(
            "/v1/staff/company", json={**body, "followup_mode": "yolo"}, headers=staff_h()
        ).status_code
        == 422
    )
    # leaving it out changes nothing
    keep = client.post("/v1/staff/company", json={"name": first["name"]}, headers=staff_h()).json()
    assert keep["followup_mode"] == "auto"


def test_the_agent_prompt_lists_only_looking_tools(deps, llm, world):
    lead, mode, rows, chat = world
    lead()
    llm.queue(FollowupStep, wait())
    cycle(deps)
    system = llm.calls[0]["system"]
    for name in ("lead_overview", "recent_chat", "recommend_units", "find_slots"):
        assert name in system
    for name in ("hold_visit", "cancel_visit", "raise_handoff", "save_lead", "stop_followups"):
        assert name not in system


def test_decide_is_a_plain_function_of_the_model_and_the_lead(deps, llm, world, engine):
    lead, mode, rows, chat = world
    lid, _ = lead()
    llm.queue(FollowupStep, send(GOOD))
    with Session(engine) as s:
        tenant = s.get(m.Tenant, T)
        s.expunge(tenant)
    out = decide(deps, CFG, tenant, lid, "quiet", 3, NOW)
    assert out.action == "send" and out.message == GOOD
