from pathlib import Path

import gradio as gr
import httpx
import pytest
from streamlit.testing.v1 import AppTest

from frontdesk.ui import staff_app  # noqa: F401  (import must not crash)
from frontdesk.ui.chat_app import _as_chat, build_ui, new_conv_id
from frontdesk.ui.client import ApiError, BuyerClient, StaffClient
from frontdesk.ui.format import budget, inr, when
from tests.test_api import (  # noqa: F401  (fixtures)
    client,
    free_slot_id,
    llm,
    make_client,
    script_booking,
    script_simple,
    tracer,
)
from tests.test_engine import conv  # noqa: F401

T = "demo_builder"
STAFF_APP = str(Path(__file__).parent.parent / "src" / "frontdesk" / "ui" / "staff_app.py")


# ------------------------------------------------------------------- pure helpers
def test_inr_formatting():
    assert inr(8_500_000) == "₹85 lakh"
    assert inr(23_250_000) == "₹2.325 crore"
    assert inr(45_000) == "₹45,000"
    assert inr(None) == "-"
    assert (
        budget({"budget_min_inr": 20_000_000, "budget_max_inr": 28_000_000})
        == "₹2 crore to ₹2.8 crore"
    )
    assert budget({}) == "-"


def test_when_renders_in_ist():
    assert when("2026-12-09T06:00:00+00:00") == "09 Dec, 11:30 AM"
    assert when(None) == "-"


def test_chat_role_mapping_and_conv_ids():
    out = _as_chat([{"role": "buyer", "content": "a"}, {"role": "agent", "content": "b"}])
    assert [m["role"] for m in out] == ["user", "assistant"]
    a, b = new_conv_id(), new_conv_id()
    assert a != b and 16 <= len(a) <= 64


# ------------------------------------------------------- clients against the real API
pytestmark_db = pytest.mark.db


@pytest.mark.db
def test_buyer_client_round_trip_and_errors(client, llm):
    script_simple(llm, reply="Hello there!")
    b = BuyerClient("http://testserver", "dev-site-key-demo_builder", http=client)
    c = new_conv_id()
    assert b.send(c, "hi")["reply"] == "Hello there!"
    page = b.messages(c)
    assert [m["role"] for m in page["messages"]] == ["buyer", "agent"]
    assert b.messages(c, page["next_after"])["messages"] == []

    bad = BuyerClient("http://testserver", "nope", http=client)
    with pytest.raises(ApiError) as e:
        bad.send(c, "hi")
    assert e.value.status == 401 and e.value.code == "invalid_site_key"


@pytest.mark.db
def test_client_reports_rate_limits_and_outages(make_client):
    c = make_client(chat_rate_per_ip=1)
    b = BuyerClient("http://testserver", "dev-site-key-demo_builder", http=c)
    b.messages(new_conv_id())
    with pytest.raises(ApiError) as e:
        b.messages(new_conv_id())
    assert e.value.status == 429 and e.value.retry_after >= 1 and "seconds" in e.value.friendly()

    down = BuyerClient(
        "http://127.0.0.1:9", "k", http=httpx.Client(base_url="http://127.0.0.1:9", timeout=2)
    )
    with pytest.raises(ApiError) as e:
        down.send(new_conv_id(), "hi")
    assert e.value.status == 0 and "Cannot reach" in e.value.friendly()


@pytest.mark.db
def test_staff_client_full_approval_flow(client, llm, engine):
    slot_id = free_slot_id(engine)
    script_booking(llm, slot_id)
    b = BuyerClient("http://testserver", "dev-site-key-demo_builder", http=client)
    cid = new_conv_id()
    assert (
        b.send(cid, "book the earliest visit, I'm Kiran 98765 43210")["status"]
        == "awaiting_approval"
    )

    s = StaffClient("http://testserver", "dev-staff-token-demo_builder-staff_anita", http=client)
    assert s.me()["staff_id"] == "staff_anita"
    mine = next(a for a in s.approvals() if a["lead_name"] == "Kiran")
    out = s.decide(mine["visit_id"], True, "see you there")
    assert out["visit_status"] == "confirmed"
    # the buyer sees the confirmation on their next poll
    assert "confirmed" in b.messages(cid)["messages"][-1]["content"]
    with pytest.raises(ApiError) as e:
        s.decide(mine["visit_id"], False)
    assert e.value.status == 409

    assert s.handoffs() and s.leads() and s.guard_events(5) is not None
    lead = s.leads()[0]["id"]
    assert s.lead(lead)["lead"]["id"] == lead and s.lead_messages(lead) is not None


@pytest.mark.db
def test_staff_client_rejects_bad_token(client):
    with pytest.raises(ApiError) as e:
        StaffClient("http://testserver", "wrong", http=client).leads()
    assert e.value.status == 401


@pytest.mark.db
def test_turn_scores_are_recorded(client, llm, tracer):
    script_simple(llm)
    BuyerClient("http://testserver", "dev-site-key-demo_builder", http=client).send(
        new_conv_id(), "hi"
    )
    assert ("handoff", 0.0) in tracer.scores and ("guard_flags", 0.0) in tracer.scores


# --------------------------------------------------------------------------- Gradio
def test_gradio_page_builds_without_launching():
    ui = build_ui(BuyerClient("http://127.0.0.1:9", "k"))
    assert isinstance(ui, gr.Blocks)


# ------------------------------------------------------------------------- Streamlit
def test_staff_page_shows_sign_in_first():
    at = AppTest.from_file(STAFF_APP, default_timeout=30).run()
    assert not at.exception
    assert at.text_input[0].label == "Staff token" and len(at.tabs) == 0


def test_staff_page_signed_in_renders_all_tabs(monkeypatch):
    monkeypatch.setattr(
        StaffClient,
        "approvals",
        lambda self: [
            {
                "visit_id": 7,
                "lead_id": 1,
                "lead_name": "Kiran",
                "lead_phone": "+919876543210",
                "project": "Skyline",
                "starts_at": "2026-12-10T06:00:00+00:00",
                "decide_by": "2026-12-09T10:00:00+00:00",
            }
        ],
    )
    monkeypatch.setattr(
        StaffClient,
        "handoffs",
        lambda self, status="open": [
            {
                "id": 3,
                "lead_id": 1,
                "reason": "payment",
                "summary": "asked to pay",
                "status": "open",
                "created_at": "2026-12-09T06:00:00+00:00",
                "resolved_by": None,
            }
        ],
    )
    monkeypatch.setattr(StaffClient, "leads", lambda self, status=None: [])
    monkeypatch.setattr(StaffClient, "guard_events", lambda self, limit=50: [])
    at = AppTest.from_file(STAFF_APP, default_timeout=30)
    at.session_state["token"] = "t"
    at.session_state["who"] = {"name": "Anita Desai", "tenant_id": T, "staff_id": "staff_anita"}
    at.run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["Approvals", "Handoffs", "Leads", "Guard events"]
    assert {b.label for b in at.button} >= {"Approve", "Reject", "Mark resolved"}


def test_staff_page_approve_click_calls_the_api_with_the_note(monkeypatch):
    calls = []
    monkeypatch.setattr(
        StaffClient,
        "approvals",
        lambda self: [
            {
                "visit_id": 7,
                "lead_id": 1,
                "lead_name": "Kiran",
                "lead_phone": None,
                "project": "Skyline",
                "starts_at": "2026-12-10T06:00:00+00:00",
                "decide_by": "2026-12-09T10:00:00+00:00",
            }
        ],
    )
    monkeypatch.setattr(
        StaffClient, "decide", lambda self, vid, ok, note=None: calls.append((vid, ok, note)) or {}
    )
    monkeypatch.setattr(StaffClient, "handoffs", lambda self, status="open": [])
    monkeypatch.setattr(StaffClient, "leads", lambda self, status=None: [])
    monkeypatch.setattr(StaffClient, "guard_events", lambda self, limit=50: [])
    at = AppTest.from_file(STAFF_APP, default_timeout=30)
    at.session_state["token"] = "t"
    at.session_state["who"] = {"name": "A", "tenant_id": T, "staff_id": "s"}
    at.run()
    at.text_input(key="note7").set_value("bring ID")
    at.button(key="Approve7").click().run()
    assert calls == [(7, True, "bring ID")]
