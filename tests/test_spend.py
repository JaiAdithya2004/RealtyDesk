from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db.models import LlmUsage
from frontdesk.engine.anthropic_llm import AnthropicLLM, _prepare
from frontdesk.engine.llm import LLMError
from frontdesk.engine.schemas import Understanding
from frontdesk.spend import SpendMeter, cost_usd
from tests.conftest import NOW
from tests.test_anthropic_llm import Stub

MSG = [{"role": "user", "content": "hi"}]


def test_prices():
    assert cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.60)
    assert cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000) == pytest.approx(12.00)
    # an unlisted model is priced high rather than free
    assert cost_usd("claude-new", 1_000_000, 0) >= 10


def test_the_cheap_model_and_a_small_budget_are_the_defaults():
    cfg = Settings(_env_file=None)
    assert cfg.llm_model_fast == cfg.llm_model_strong == "claude-haiku-5-5"
    assert 0 < cfg.llm_daily_budget_usd <= cfg.llm_total_budget_usd < 5


@pytest.fixture
def meter(engine):
    def make(daily=1.0, total=2.0, clock=lambda: NOW):
        return SpendMeter(lambda: Session(engine), daily, total, clock)

    yield make
    with Session(engine) as s:
        s.execute(delete(LlmUsage))
        s.commit()


@pytest.mark.db
def test_spend_adds_up_per_day_and_in_total(meter):
    m = meter()
    m.record("claude-sonnet-5-5", 100_000, 10_000)  # $0.30
    m.record("claude-sonnet-5-5", 100_000, 10_000)
    meter(clock=lambda: NOW - timedelta(days=1)).record("claude-haiku-5-5", 1_000_000, 0)  # $0.10
    today, ever = m.spent()
    assert today == pytest.approx(0.60) and ever == pytest.approx(0.70)


@pytest.mark.db
def test_the_daily_cap_blocks_and_resets_next_day(meter):
    m = meter(daily=0.25)
    m.check()
    m.record("claude-sonnet-5-5", 100_000, 10_000)
    with pytest.raises(LLMError, match="daily"):
        m.check()
    meter(daily=0.25, clock=lambda: NOW + timedelta(days=1)).check()


@pytest.mark.db
def test_the_total_cap_does_not_reset(meter):
    meter(total=0.25).record("claude-sonnet-5-5", 100_000, 10_000)
    with pytest.raises(LLMError, match="total"):
        meter(total=0.25, clock=lambda: NOW + timedelta(days=30)).check()


def test_unreadable_spend_refuses_the_call():
    def broken():
        raise RuntimeError("db down")

    with pytest.raises(LLMError, match="unavailable"):
        SpendMeter(broken, 1, 1).check()


class Meter:
    def __init__(self, blocked=False):
        self.blocked, self.records = blocked, []

    def check(self):
        if self.blocked:
            raise LLMError("daily model budget reached")

    def record(self, *a, **cache):
        self.records.append(a)


def test_a_blocked_budget_means_no_request_is_sent():
    stub = Stub()
    llm = AnthropicLLM(client=stub, meter=Meter(blocked=True))
    with pytest.raises(LLMError):
        llm.text("s", MSG)
    with pytest.raises(LLMError):
        llm.structured(Understanding, "s", MSG)
    assert stub.calls == {"parse": [], "create": []}


def test_every_billed_response_is_recorded_even_unusable_ones():
    usage = NS(input_tokens=120, output_tokens=30)
    stub = Stub(
        parse=NS(
            stop_reason="end_turn", parsed_output=Understanding(intent="greeting"), usage=usage
        ),
        create=NS(stop_reason="max_tokens", content=[], usage=usage),
    )
    m = Meter()
    llm = AnthropicLLM(client=stub, meter=m, fast_model="fast-x", strong_model="strong-y")
    llm.structured(Understanding, "s", MSG)
    with pytest.raises(LLMError):
        llm.text("s", MSG)
    assert m.records == [("fast-x", 120, 30), ("strong-y", 120, 30)]
    assert stub.calls["parse"][0]["output_config"] == {"effort": "low"}


def test_old_turns_are_dropped_when_the_context_is_too_big():
    history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"{i}" + "x" * 99}
        for i in range(9)
    ]
    sent = _prepare(history, max_chars=350)
    assert [m["content"][0] for m in sent] == ["6", "7", "8"]
    assert sum(len(m["content"]) for m in sent) <= 350


def test_the_latest_messages_are_sent_even_if_they_alone_exceed_the_limit():
    msgs = [{"role": "user", "content": "q" * 500}, {"role": "user", "content": "r" * 500}]
    assert len(_prepare(msgs, max_chars=10)) == 2


def test_the_output_limit_is_applied_to_requests():
    stub = Stub(create=NS(stop_reason="end_turn", content=[NS(type="text", text="ok")]))
    AnthropicLLM(client=stub, max_output_tokens=321).text("s", MSG)
    assert stub.calls["create"][0]["max_tokens"] == 321
