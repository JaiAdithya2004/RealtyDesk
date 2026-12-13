import json
import logging
import sys

import pytest

from frontdesk.common.logs import JsonFormatter
from tests.test_api import BUYER, client, llm, make_client, new_conv, tracer  # noqa: F401


def record(msg, exc_info=None, **extra):
    r = logging.LogRecord("frontdesk.x", logging.INFO, __file__, 1, msg, None, exc_info)
    r.__dict__.update(extra)
    return r


def test_one_json_object_per_line_with_request_fields():
    line = JsonFormatter().format(record("request", rid="abc", status=200, ms=12))
    assert "\n" not in line
    out = json.loads(line)
    assert (out["msg"], out["level"], out["rid"], out["status"], out["ms"]) == (
        "request",
        "INFO",
        "abc",
        200,
        12,
    )


def test_phones_and_emails_are_masked_including_in_tracebacks():
    try:
        raise ValueError("bad row for kiran@example.com 98765 43210")
    except ValueError:
        line = JsonFormatter().format(record("failed for 9876543210", exc_info=sys.exc_info()))
    assert "kiran@example.com" not in line
    assert "98765" not in line and "9876543210" not in line
    assert "ValueError" in line


@pytest.mark.db
def test_request_log_never_contains_the_conversation_id(client, caplog):  # noqa: F811
    conv = new_conv()
    log = logging.getLogger("frontdesk.api")
    log.addHandler(caplog.handler)
    previous = log.level
    log.setLevel(logging.INFO)
    try:
        assert client.get(f"/v1/chat/{conv}/messages", headers=BUYER).status_code == 200
    finally:
        log.removeHandler(caplog.handler)
        log.setLevel(previous)
    req = next(r for r in caplog.records if r.getMessage() == "request")
    assert req.route == "/v1/chat/{conv_id}/messages" and req.status == 200
    assert conv not in JsonFormatter().format(req)
