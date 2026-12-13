import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.config import Settings, get_settings
from frontdesk.db.models import StaffUser, Visit
from frontdesk.engine.brief import BriefNarrative
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.service import Engine
from frontdesk.observability import RecordingTracer
from frontdesk.seed.data import staff_token
from tests.conftest import NOW
from tests.test_engine import free_slot_id, script_booking, script_simple

pytestmark = pytest.mark.db
T, OTHER = "aarav_realty", "kestrel_homes"
BUYER = {"X-Site-Key": f"dev-site-key-{T}", "Origin": "http://localhost:3000"}
OTHER_BUYER = {"X-Site-Key": f"dev-site-key-{OTHER}"}


def staff_h(tenant=T, who="staff_anita"):
    return {"Authorization": f"Bearer {staff_token(tenant, who)}"}


def new_conv() -> str:
    return "web" + uuid.uuid4().hex  # 35 chars


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def tracer():
    return RecordingTracer()


@pytest.fixture
def make_client(engine, seeded, llm, tracer):
    savers = []

    def factory(notifier=None, **settings):
        saver = make_checkpointer(get_settings().test_database_url, max_size=2)
        savers.append(saver)
        eng = Engine(Deps(lambda: Session(engine), llm, lambda: NOW, tracer=tracer), saver)
        return TestClient(create_app(eng, Settings(_env_file=None, **settings), notifier=notifier))

    yield factory
    for s in savers:
        close_checkpointer(s)


@pytest.fixture
def client(make_client):
    return make_client()


def say(client, conv, text="hi", headers=BUYER):
    return client.post("/v1/chat", json={"conv_id": conv, "message": text}, headers=headers)


# ------------------------------------------------------------------ ops / shape
def test_health_and_ready(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}


def test_errors_use_one_json_shape_and_carry_a_request_id(client):
    r = client.get("/nope", headers={"X-Request-ID": "abc123"})
    assert r.status_code == 404 and r.headers["x-request-id"] == "abc123"
    assert r.json()["error"]["code"] == "not_found" and r.json()["error"]["request_id"] == "abc123"
    assert client.get("/healthz").headers["cache-control"] == "no-store"


# ------------------------------------------------------------------ buyer auth
def test_chat_requires_a_valid_site_key(client):
    c = new_conv()
    assert say(client, c, headers={}).status_code == 401
    assert say(client, c, headers={"X-Site-Key": "wrong"}).status_code == 401
    assert (
        say(client, c, headers={"X-Site-Key": "wrong"}).json()["error"]["code"]
        == "invalid_site_key"
    )


def test_origin_must_be_on_the_tenants_allow_list(client, llm):
    c = new_conv()
    evil = {**BUYER, "Origin": "https://evil.example"}
    r = say(client, c, headers=evil)
    assert r.status_code == 403 and r.json()["error"]["code"] == "origin_not_allowed"
    assert llm.calls == []  # rejected before any model call
    script_simple(llm)
    assert say(client, c).status_code == 200  # allowed origin
    script_simple(llm)
    no_origin = {"X-Site-Key": BUYER["X-Site-Key"]}
    assert say(client, new_conv(), headers=no_origin).status_code == 200  # server-to-server


def test_a_site_key_only_reaches_its_own_tenant(client, llm):
    script_simple(llm)
    c = new_conv()
    assert say(client, c).status_code == 200
    # the other tenant's key cannot read this conversation, even knowing the conv_id
    r = client.get(f"/v1/chat/{c}/messages", headers=OTHER_BUYER)
    assert r.status_code == 200 and r.json()["messages"] == []


# --------------------------------------------------------------- buyer validation
@pytest.mark.parametrize(
    "conv", ["short", "x" * 65, "has spaces in it here!", "../../etc/passwd/../..", ""]
)
def test_conv_id_must_be_long_and_plain(client, conv):
    r = say(client, conv)
    assert r.status_code == 422
    assert conv not in r.text or conv == ""  # validation errors never echo input back


def test_message_limits(client):
    assert say(client, new_conv(), "x" * 2001).status_code == 413
    assert say(client, new_conv(), "   ").status_code == 400  # blank after trimming
    assert say(client, new_conv(), "").status_code == 422
    assert client.post("/v1/chat", json={"conv_id": new_conv()}, headers=BUYER).status_code == 422


# --------------------------------------------------------------------- chat flow
def test_chat_round_trip_and_outbox_cursor(client, llm):
    script_simple(llm, reply="Hello! How can I help?")
    script_simple(llm, reply="Sure, tell me your budget.")
    c = new_conv()
    r = say(client, c, "hi").json()
    assert r["reply"] == "Hello! How can I help?" and r["status"] == "ok"

    msgs = client.get(f"/v1/chat/{c}/messages", headers=BUYER).json()
    assert [(m["role"], m["content"]) for m in msgs["messages"]] == [
        ("buyer", "hi"),
        ("agent", "Hello! How can I help?"),
    ]
    cursor = msgs["next_after"]
    assert cursor == r["last_message_id"]
    assert (
        client.get(f"/v1/chat/{c}/messages?after={cursor}", headers=BUYER).json()["messages"] == []
    )

    say(client, c, "I need a flat")
    newer = client.get(f"/v1/chat/{c}/messages?after={cursor}", headers=BUYER).json()["messages"]
    assert [m["role"] for m in newer] == ["buyer", "agent"]


def test_card_numbers_never_reach_storage_or_the_trace(client, llm, tracer):
    script_simple(llm)
    c = new_conv()
    say(client, c, "my card is 4111 1111 1111 1111 please book")
    stored = client.get(f"/v1/chat/{c}/messages", headers=BUYER).text
    assert "4111" not in stored
    assert "4111" not in str(tracer.traces) + str(tracer.spans)


def test_a_turn_is_traced_with_node_spans(client, llm, tracer):
    script_simple(llm)
    c = new_conv()
    say(client, c, "hi")
    assert tracer.traces[0]["session_id"] == f"{T}:{c}" and tracer.traces[0]["tenant_id"] == T
    names = tracer.names()
    assert names[0] == "chat.turn" and "node.pre_guards" in names and "node.send" in names


# ------------------------------------------------------------------- rate limits
def test_per_ip_rate_limit_returns_429_with_retry_after(make_client):
    client = make_client(chat_rate_per_ip=3)
    codes = [client.get(f"/v1/chat/{new_conv()}/messages", headers=BUYER) for _ in range(5)]
    assert [r.status_code for r in codes] == [200, 200, 200, 429, 429]
    assert int(codes[3].headers["retry-after"]) >= 1
    assert codes[3].json()["error"]["code"] == "rate_limited"


def test_bad_keys_are_throttled_too(make_client):
    client = make_client(chat_rate_per_ip=2)
    bad = {"X-Site-Key": "guess"}
    codes = [say(client, new_conv(), headers=bad).status_code for _ in range(4)]
    assert codes == [401, 401, 429, 429]


def test_per_conversation_rate_limit(make_client, llm):
    client = make_client(chat_rate_per_conversation=2)
    c = new_conv()
    for _ in range(2):
        script_simple(llm)
    assert [say(client, c).status_code for _ in range(2)] == [200, 200]
    assert say(client, c).status_code == 429
    script_simple(llm)
    assert say(client, new_conv()).status_code == 200  # other conversations unaffected


# ------------------------------------------------------------------- staff auth
def test_staff_routes_need_a_valid_token(client):
    for h in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic abc"}):
        r = client.get("/v1/staff/leads", headers=h)
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert (
        client.get("/v1/staff/leads", headers=BUYER).status_code == 401
    )  # a site key is not a token


def test_disabled_staff_token_stops_working(client, engine):
    assert client.get("/v1/staff/me", headers=staff_h()).json()["staff_id"] == "staff_anita"
    with Session(engine) as s, s.begin():
        s.execute(update(StaffUser).where(StaffUser.staff_id == "staff_rahul").values(active=False))
    try:
        assert client.get("/v1/staff/me", headers=staff_h(who="staff_rahul")).status_code == 401
    finally:
        with Session(engine) as s, s.begin():
            s.execute(
                update(StaffUser).where(StaffUser.staff_id == "staff_rahul").values(active=True)
            )


def test_staff_only_see_their_own_tenant(client, engine):
    mine = client.get("/v1/staff/leads", headers=staff_h()).json()["leads"]
    theirs = client.get("/v1/staff/leads", headers=staff_h(OTHER)).json()["leads"]
    assert mine and theirs and not {x["id"] for x in mine} & {x["id"] for x in theirs}
    foreign = theirs[0]["id"]
    for path in (f"/v1/staff/leads/{foreign}", f"/v1/staff/leads/{foreign}/messages"):
        assert client.get(path, headers=staff_h()).status_code == 404
    assert client.post(f"/v1/staff/leads/{foreign}/brief", headers=staff_h()).status_code == 404


def test_lead_detail_and_status_filter(client):
    leads = client.get("/v1/staff/leads?status=visit_booked", headers=staff_h()).json()["leads"]
    assert leads and all(x["status"] == "visit_booked" for x in leads)
    d = client.get(f"/v1/staff/leads/{leads[0]['id']}", headers=staff_h()).json()
    assert d["lead"]["id"] == leads[0]["id"] and d["visits"] and d["brief"] is None


def test_brief_endpoint_builds_then_reuses(client, llm):
    lead_id = client.get("/v1/staff/leads", headers=staff_h()).json()["leads"][0]["id"]
    llm.queue(BriefNarrative, BriefNarrative(summary="A serious buyer.", next_step="Call them."))
    first = client.post(f"/v1/staff/leads/{lead_id}/brief", headers=staff_h()).json()
    again = client.post(
        f"/v1/staff/leads/{lead_id}/brief", headers=staff_h()
    ).json()  # no model call
    assert first["created"] and first["brief"]["verified"] and not again["created"]
    detail = client.get(f"/v1/staff/leads/{lead_id}", headers=staff_h()).json()
    assert detail["brief"]["body"] == first["brief"]["body"]


# ---------------------------------------------------------------------- handoffs
def test_handoff_resolution(client):
    h = client.get("/v1/staff/handoffs", headers=staff_h()).json()["handoffs"]
    assert h and all(x["status"] == "open" for x in h)
    hid = h[0]["id"]
    assert (
        client.post(f"/v1/staff/handoffs/{hid}/resolve", headers=staff_h(OTHER)).status_code == 404
    )
    r = client.post(f"/v1/staff/handoffs/{hid}/resolve", headers=staff_h(who="staff_rahul"))
    assert r.json() == {"id": hid, "status": "resolved", "resolved_by": "staff_rahul"}
    assert client.post(f"/v1/staff/handoffs/{hid}/resolve", headers=staff_h()).status_code == 409


# --------------------------------------------------------------------- approvals
def test_full_booking_approval_flow_over_http(client, llm, engine):
    slot_id = free_slot_id(engine)
    script_booking(llm, slot_id)
    c = new_conv()
    r = say(client, c, "book the earliest visit, tomorrow, I'm Kiran 98765 43210").json()
    assert r["status"] == "awaiting_approval"

    pending = client.get("/v1/staff/approvals", headers=staff_h()).json()["approvals"]
    mine = next(a for a in pending if a["lead_name"] == "Kiran")
    assert client.get("/v1/staff/approvals", headers=staff_h(OTHER)).json()["approvals"] == []

    vid = mine["visit_id"]
    # another tenant's staff cannot even see it exists
    assert (
        client.post(
            f"/v1/staff/approvals/{vid}", json={"approved": True}, headers=staff_h(OTHER)
        ).status_code
        == 404
    )

    # approver identity is taken from the token; a staff_id in the body is ignored
    r = client.post(
        f"/v1/staff/approvals/{vid}",
        json={"approved": True, "note": "ok", "staff_id": "someone_else"},
        headers=staff_h(who="staff_rahul"),
    )
    assert r.status_code == 200 and r.json()["visit_status"] == "confirmed"
    with Session(engine) as s:
        assert s.get(Visit, vid).approved_by == "staff_rahul"

    # the buyer finds the confirmation in their outbox
    out = client.get(f"/v1/chat/{c}/messages", headers=BUYER).json()["messages"]
    assert out[-1]["role"] == "agent" and "confirmed" in out[-1]["content"]

    # deciding twice is refused
    again = client.post(f"/v1/staff/approvals/{vid}", json={"approved": False}, headers=staff_h())
    assert again.status_code == 409 and again.json()["error"]["code"] == "not_pending"


def test_decision_body_is_validated(client):
    r = client.post("/v1/staff/approvals/1", json={"approved": "maybe"}, headers=staff_h())
    assert r.status_code == 422
    r = client.post(
        "/v1/staff/approvals/1", json={"approved": True, "note": "x" * 501}, headers=staff_h()
    )
    assert r.status_code == 422


def test_guard_events_are_tenant_scoped(client, engine):
    ev = client.get("/v1/staff/guard-events?limit=5", headers=staff_h()).json()["events"]
    assert len(ev) <= 5
    assert client.get("/v1/staff/guard-events?limit=0", headers=staff_h()).status_code == 422
    for e in ev:
        assert e["thread_id"].startswith(f"{T}:")


def test_unexpected_errors_do_not_leak_details(client, engine, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(Engine, "handle_message", boom)
    c = TestClient(client.app, raise_server_exceptions=False)
    r = say(c, new_conv())
    assert r.status_code == 500 and "secret" not in r.text
    assert r.json()["error"]["code"] == "internal_error"


def test_double_submit_on_one_conversation_is_serialised(client, llm):
    """Two threads, same conversation: the per-thread lock makes the second wait,
    so the transcript is never interleaved."""
    import threading

    c = new_conv()
    script_simple(llm, reply="first")
    script_simple(llm, reply="second")
    out = []
    ts = [
        threading.Thread(target=lambda: out.append(say(client, c, "hi").status_code))
        for _ in range(2)
    ]
    [t.start() for t in ts]
    [t.join() for t in ts]
    roles = [
        m["role"] for m in client.get(f"/v1/chat/{c}/messages", headers=BUYER).json()["messages"]
    ]
    assert out == [200, 200] and roles == ["buyer", "agent", "buyer", "agent"]


def test_progress_endpoint_is_empty_when_no_reply_is_being_made(client, llm):
    conv = new_conv()
    assert client.get(f"/v1/chat/{conv}/progress", headers=BUYER).json() == {"stage": None}
    script_simple(llm)
    say(client, conv)  # a finished turn leaves nothing behind
    assert client.get(f"/v1/chat/{conv}/progress", headers=BUYER).json() == {"stage": None}
    assert client.get("/v1/chat/short/progress", headers=BUYER).status_code in (200, 400)
    assert client.get(f"/v1/chat/{conv}/progress").status_code == 401


def test_checking_progress_does_not_use_up_the_chat_allowance(make_client):
    c = make_client(chat_rate_per_ip=5)
    conv = new_conv()
    for _ in range(20):  # far more than 5, as a page waiting on a slow reply would
        assert c.get(f"/v1/chat/{conv}/progress", headers=BUYER).status_code == 200
    assert c.get(f"/v1/chat/{conv}/messages", headers=BUYER).status_code == 200
