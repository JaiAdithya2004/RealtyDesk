import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.config import Settings, get_settings
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.schemas import Understanding
from frontdesk.engine.service import Engine
from frontdesk.notifications.notify import (
    COMPOSIO_URL,
    ComposioNotifier,
    NoopNotifier,
    get_notifier,
)
from tests.conftest import NOW
from tests.test_api import BUYER, new_conv, say
from tests.test_engine import free_slot_id, script_booking, script_simple


# ---------------------------------------------------------------- the provider
def composio(handler, account=""):
    return ComposioNotifier(
        "test-key", "desk", account, client=httpx.Client(transport=httpx.MockTransport(handler))
    )


def test_sends_the_documented_request():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"successful": True, "data": {}})

    assert composio(handler, "ca_123").send("desk@x.test", "Subject", "Body") is True
    req = seen[0]
    assert str(req.url) == COMPOSIO_URL and req.headers["x-api-key"] == "test-key"
    assert json.loads(req.content) == {
        "user_id": "desk",
        "connected_account_id": "ca_123",
        "arguments": {"recipient_email": "desk@x.test", "subject": "Subject", "body": "Body"},
    }


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"successful": False, "error": "no connection"}),
        httpx.Response(401, json={"error": "bad key for desk@x.test"}),
        httpx.Response(500, text="oops"),
        httpx.Response(200, text="not json"),
    ],
)
def test_a_failed_send_returns_false_and_logs_no_address(response, caplog):
    with caplog.at_level(logging.WARNING, logger="frontdesk.notifications.notify"):
        assert composio(lambda _: response).send("desk@x.test", "s", "b") is False
    assert "email not sent" in caplog.text
    assert "desk@x.test" not in caplog.text and "test-key" not in caplog.text


def test_a_network_error_does_not_raise():
    def handler(req):
        raise httpx.ConnectTimeout("timeout", request=req)

    assert composio(handler).send("desk@x.test", "s", "b") is False


def test_without_keys_email_is_off():
    assert isinstance(get_notifier(Settings(_env_file=None)), NoopNotifier)
    on = get_notifier(Settings(_env_file=None, composio_api_key="k", composio_user_id="u"))
    assert isinstance(on, ComposioNotifier)


# ------------------------------------------------------------- when it fires
class Recorder:
    enabled = True

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, tenant_id=None):
        self.sent.append((to, subject, body))
        return True


@pytest.fixture
def setup(engine, seeded):
    llm, mail = FakeLLM(), Recorder()
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    eng = Engine(Deps(lambda: Session(engine), llm, lambda: NOW), saver)
    cfg = Settings(_env_file=None, dashboard_url="https://desk.example/")
    yield TestClient(create_app(eng, cfg, notifier=mail)), llm, mail
    close_checkpointer(saver)


@pytest.mark.db
def test_an_ordinary_turn_sends_nothing(setup):
    client, llm, mail = setup
    script_simple(llm)
    assert say(client, new_conv()).status_code == 200
    assert mail.sent == []


@pytest.mark.db
def test_a_visit_request_emails_the_sales_desk_once(setup, engine):
    client, llm, mail = setup
    conv = new_conv()
    script_booking(llm, free_slot_id(engine))
    r = say(client, conv, "Book it for tomorrow. I'm Kiran, 98765 43210")
    assert r.json()["status"] == "awaiting_approval"
    assert len(mail.sent) == 1
    to, subject, body = mail.sent[0]
    assert to == "sales@aaravrealty.example" and "needs approval" in subject
    assert "https://desk.example/staff/approvals" in body
    # no buyer-supplied text or personal data leaves in the email
    assert "Kiran" not in subject + body and "98765" not in subject + body

    say(client, conv, "any update?", headers=BUYER)  # still pending: not a new request
    assert len(mail.sent) == 1


@pytest.mark.db
def test_a_handoff_emails_the_sales_desk(setup):
    client, llm, mail = setup
    llm.queue(Understanding, Understanding(intent="handoff_request", lang="en"))
    r = say(client, new_conv(), "I want to talk about my case")
    assert r.json()["status"] == "handoff"
    assert [s for _, s, _ in mail.sent if "needs a person" in s]
    assert all("my case" not in b for _, _, b in mail.sent)


@pytest.mark.db
def test_a_mail_failure_never_breaks_the_chat(setup, engine):
    client, llm, mail = setup
    mail.send = lambda *a: False
    script_booking(llm, free_slot_id(engine))
    r = say(client, new_conv(), "Book it for tomorrow. I'm Kiran, 98765 43210")
    assert r.status_code == 200 and r.json()["status"] == "awaiting_approval"
