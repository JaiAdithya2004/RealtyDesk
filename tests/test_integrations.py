"""A company connecting its own Gmail and Google Calendar (Composio calls are faked)."""

import json
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from frontdesk.db import models as m
from frontdesk.notifications import integrations as ig
from frontdesk.notifications.notify import ComposioNotifier
from tests import test_api
from tests.conftest import NOW
from tests.test_api import OTHER, T, staff_h

client = test_api.client  # the API fixtures, reused here
make_client = test_api.make_client
llm = test_api.llm
tracer = test_api.tracer

ON = {
    "composio_api_key": "k",
    "composio_gmail_auth_config_id": "ac_gmail",
    "composio_calendar_auth_config_id": "ac_cal",
}


def api(handler) -> ig.Composio:
    return ig.Composio("k", client=httpx.Client(transport=httpx.MockTransport(handler)))


# ------------------------------------------------------------------ provider calls
def test_link_status_and_delete_use_the_documented_requests():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, json.loads(req.content or b"{}")))
        if req.url.path.endswith("/link"):
            return httpx.Response(
                200, json={"redirect_url": "https://g/x", "connected_account_id": "ca_1"}
            )
        return httpx.Response(200, json={"status": "ACTIVE"})

    c = api(handler)
    assert c.link("ac_gmail", "company-x", "https://app/cb") == ("https://g/x", "ca_1")
    assert seen[0][2] == {
        "auth_config_id": "ac_gmail", "user_id": "company-x", "callback_url": "https://app/cb",
    }  # fmt: skip
    assert c.status("ca_1") == "ACTIVE"
    c.delete("ca_1")
    assert [s[0] for s in seen] == ["POST", "GET", "DELETE"]


def test_a_failed_link_gives_a_plain_message_not_the_provider_error():
    c = api(lambda r: httpx.Response(500, text="secret internals"))
    with pytest.raises(ig.IntegrationError) as e:
        c.link("a", "u", "https://app/cb")
    assert "secret" not in str(e.value)


def test_event_id_is_found_in_the_shapes_composio_uses():
    assert ig._event_id({"id": "a"}) == "a"
    assert ig._event_id({"response_data": {"id": "b"}}) == "b"
    assert ig._event_id({"data": {"response_data": {"id": "c"}}}) == "c"
    assert ig._event_id({}) is None


# ---------------------------------------------------------------- the company's Gmail
def test_mail_goes_from_the_companys_own_gmail_when_connected_else_the_shared_one():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"successful": True})

    mine = {"acme": ("company-acme", "ca_own")}
    n = ComposioNotifier(
        "k", "shared", "ca_shared", client=httpx.Client(transport=httpx.MockTransport(handler)),
        own_mailbox=mine.get,
    )  # fmt: skip
    assert n.send("a@x.test", "s", "b", tenant_id="acme")
    assert n.send("a@x.test", "s", "b", tenant_id="other")
    assert n.send("a@x.test", "s", "b")
    assert [(p["user_id"], p["connected_account_id"]) for p in seen] == [
        ("company-acme", "ca_own"), ("shared", "ca_shared"), ("shared", "ca_shared"),
    ]  # fmt: skip


def test_a_broken_mailbox_lookup_falls_back_instead_of_failing():
    def boom(_):
        raise RuntimeError("db down")

    n = ComposioNotifier(
        "k", "shared", "ca_shared",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"successful": True}))
        ),
        own_mailbox=boom,
    )  # fmt: skip
    assert n.send("a@x.test", "s", "b", tenant_id="acme") is True


# ------------------------------------------------------------------ connection rows
@pytest.fixture
def clean(engine, seeded):
    yield
    with Session(engine) as s, s.begin():
        s.execute(delete(m.TenantConnection))
        s.execute(m.Visit.__table__.update().values(gcal_event_id=None))


@pytest.mark.db
def test_connect_becomes_active_only_once_composio_says_so(engine, clean):
    cfg = type("C", (), ON)()
    state = {"status": "INITIATED"}
    c = api(
        lambda r: httpx.Response(
            200,
            json={"redirect_url": "u", "connected_account_id": "ca_9"}
            if r.url.path.endswith("/link")
            else {"status": state["status"]},
        )
    )
    with Session(engine) as s, s.begin():
        assert ig.start_connect(s, c, cfg, T, "gmail", "https://app/cb") == "u"
    with Session(engine) as s, s.begin():
        assert ig.refresh(s, c, T, NOW) == {"gmail": "pending"}
        assert ig.active_connection(s, T, "gmail") is None
    state["status"] = "ACTIVE"
    with Session(engine) as s, s.begin():
        assert ig.refresh(s, c, T, NOW) == {"gmail": "active"}
    with Session(engine) as s:
        assert ig.active_connection(s, T, "gmail") == (f"company-{T}", "ca_9")
        assert ig.active_connection(s, OTHER, "gmail") is None  # another company is untouched


# ---------------------------------------------------------------------- the calendar
def _confirmed_visit(engine, name="Asha Rao") -> int:
    with Session(engine) as s, s.begin():
        project = s.scalars(select(m.Project).where(m.Project.tenant_id == T)).first()
        starts = NOW + timedelta(days=1, minutes=uuid.uuid4().int % 50)
        slot = m.Slot(
            tenant_id=T, project_id=project.id, starts_at=starts,
            ends_at=starts + timedelta(minutes=30), status="booked", as_of=NOW,
        )  # fmt: skip
        lead = m.Lead(tenant_id=T, thread_id=f"{T}:cal{uuid.uuid4().hex}", name=name)
        s.add_all([slot, lead])
        s.flush()
        v = m.Visit(tenant_id=T, lead_id=lead.id, slot_id=slot.id, status="confirmed")
        s.add(v)
        s.flush()
        return v.id


def _connect_calendar(engine):
    with Session(engine) as s, s.begin():
        s.merge(
            m.TenantConnection(
                tenant_id=T, kind="calendar", composio_user_id=f"company-{T}",
                composio_account_id="ca_cal", status="active", connected_at=NOW,
            )
        )  # fmt: skip


@pytest.mark.db
def test_confirmed_visits_become_events_and_cancelled_ones_are_removed(engine, clean):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append((req.url.path.rsplit("/", 1)[-1], body))
        data = {"response_data": {"id": f"ev{len(calls)}"}} if "CREATE" in req.url.path else {}
        return httpx.Response(200, json={"successful": True, "data": data})

    c = api(handler)
    vid = _confirmed_visit(engine)
    with Session(engine) as s, s.begin():  # not connected: nothing happens
        assert ig.sync_calendar(s, c, T, NOW) == {"added": 0, "removed": 0}
    assert calls == []

    _connect_calendar(engine)
    with Session(engine) as s, s.begin():
        assert ig.sync_calendar(s, c, T, NOW)["added"] >= 1
    creates = [x for x in calls if x[0] == "GOOGLECALENDAR_CREATE_EVENT"]
    body = next(b for _, b in creates if "Asha" in b["arguments"]["description"])
    assert body["connected_account_id"] == "ca_cal" and body["user_id"] == f"company-{T}"
    args = body["arguments"]
    assert args["timezone"] == "Asia/Kolkata" and args["send_updates"] == "none"
    assert "Rao" not in args["description"]  # first name only
    with Session(engine) as s:
        event = s.get(m.Visit, vid).gcal_event_id
        assert event

    creates = sum(1 for x in calls if x[0] == "GOOGLECALENDAR_CREATE_EVENT")
    with Session(engine) as s, s.begin():  # repeating does not add it twice
        ig.sync_calendar(s, c, T, NOW)
        assert s.get(m.Visit, vid).gcal_event_id == event
    assert sum(1 for x in calls if x[0] == "GOOGLECALENDAR_CREATE_EVENT") == creates

    with Session(engine) as s, s.begin():  # the buyer cancels
        s.get(m.Visit, vid).status = "cancelled"
    with Session(engine) as s, s.begin():
        assert ig.sync_calendar(s, c, T, NOW)["removed"] == 1
    assert (
        calls[-1][0] == "GOOGLECALENDAR_DELETE_EVENT"
        and calls[-1][1]["arguments"]["event_id"] == event
    )
    with Session(engine) as s:
        assert s.get(m.Visit, vid).gcal_event_id is None


@pytest.mark.db
def test_a_failing_calendar_never_breaks_the_sync(engine, clean):
    c = api(lambda r: httpx.Response(500))
    vid = _confirmed_visit(engine)
    _connect_calendar(engine)
    with Session(engine) as s, s.begin():
        assert ig.sync_calendar(s, c, T, NOW)["added"] == 0
    with Session(engine) as s:
        assert s.get(m.Visit, vid).gcal_event_id is None  # tried again on the next sync


# -------------------------------------------------------------------------- the API
def test_overview_hides_buttons_that_the_server_cannot_offer(client):
    r = client.get("/v1/staff/integrations", headers=staff_h()).json()
    assert r["integrations"]["gmail"]["available"] is False
    assert r["integrations"]["gmail"]["status"] == "not_connected"


def test_connect_needs_an_admin_and_the_server_being_set_up(make_client, monkeypatch):
    c = make_client(**ON)
    monkeypatch.setattr(ig.Composio, "link", lambda self, *a: ("https://google/consent", "ca_7"))
    monkeypatch.setattr(ig.Composio, "status", lambda self, i: "ACTIVE")
    monkeypatch.setattr(ig.Composio, "delete", lambda self, i: None)
    r = c.post("/v1/staff/integrations/gmail/connect", headers=staff_h())
    assert r.status_code == 200 and r.json()["url"] == "https://google/consent"
    # opening the overview afterwards notices Composio finished
    ov = c.get("/v1/staff/integrations", headers=staff_h()).json()
    assert ov["integrations"]["gmail"]["status"] == "active"
    assert c.post("/v1/staff/integrations/nope/connect", headers=staff_h()).status_code == 404
    assert c.post("/v1/staff/integrations/gmail/disconnect", headers=staff_h()).status_code == 200
    ov = c.get("/v1/staff/integrations", headers=staff_h()).json()
    assert ov["integrations"]["gmail"]["status"] == "not_connected"


def test_connect_is_refused_when_not_switched_on(client):
    r = client.post("/v1/staff/integrations/gmail/connect", headers=staff_h())
    assert r.status_code == 409
