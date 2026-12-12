"""AnthropicLLM against a stub client (no network, no key). Verifies request shape,
message cleaning, and that EVERY failure mode becomes LLMError."""

from types import SimpleNamespace as NS

import anthropic
import httpx2 as httpx
import pytest
from pydantic import BaseModel, ValidationError

from frontdesk.engine.anthropic_llm import AnthropicLLM, _prepare
from frontdesk.engine.llm import LLMError
from frontdesk.engine.schemas import Understanding


class Stub:
    def __init__(self, parse=None, create=None):
        self.calls = {"parse": [], "create": []}
        outer = self

        class Messages:
            def parse(self, **kw):
                outer.calls["parse"].append(kw)
                if isinstance(parse, Exception):
                    raise parse
                return parse

            def create(self, **kw):
                outer.calls["create"].append(kw)
                if isinstance(create, Exception):
                    raise create
                return create

        self.messages = Messages()


def llm(stub):
    return AnthropicLLM(client=stub, fast_model="fast-x", strong_model="strong-y")


def test_structured_request_shape_and_result():
    parsed = Understanding(intent="greeting")
    stub = Stub(parse=NS(stop_reason="end_turn", parsed_output=parsed))
    out = llm(stub).structured(Understanding, "SYS", [{"role": "user", "content": "hi"}])
    assert out is parsed
    call = stub.calls["parse"][0]
    assert (
        call["model"] == "fast-x"
        and call["system"][0]["text"] == "SYS"
        and call["system"][0]["cache_control"] == {"type": "ephemeral"}
        and call["output_format"] is Understanding
    )
    assert "tool_choice" not in call and "temperature" not in call  # rejected by current models


def test_text_uses_the_strong_model_and_joins_text_blocks():
    resp = NS(
        stop_reason="end_turn",
        content=[
            NS(type="thinking", text=""),
            NS(type="text", text=" Hello "),
            NS(type="text", text="there"),
        ],
    )
    stub = Stub(create=resp)
    assert llm(stub).text("SYS", [{"role": "user", "content": "hi"}]) == "Hello there"
    assert stub.calls["create"][0]["model"] == "strong-y"


def test_messages_are_cleaned_for_the_api():
    msgs = [
        {"role": "assistant", "content": "orphan reply"},
        {"role": "user", "content": "  "},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "CONTEXT {}"},
    ]
    assert _prepare(msgs) == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "CONTEXT {}"},
    ]
    with pytest.raises(LLMError):
        _prepare([{"role": "assistant", "content": "only me"}])


@pytest.mark.parametrize(
    "stub",
    [
        Stub(parse=anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))),
        Stub(parse=NS(stop_reason="refusal", parsed_output=None)),
        Stub(parse=NS(stop_reason="max_tokens", parsed_output=None)),
        Stub(parse=ValueError("bad json")),
        Stub(parse=TypeError("Could not resolve authentication method")),
    ],
)
def test_structured_failures_become_llm_error(stub):
    with pytest.raises(LLMError):
        llm(stub).structured(Understanding, "SYS", [{"role": "user", "content": "hi"}])


def test_invalid_structured_output_becomes_llm_error():
    class M(BaseModel):
        n: int

    try:
        M(n="not a number")
    except ValidationError as e:
        stub = Stub(parse=e)
    with pytest.raises(LLMError):
        llm(stub).structured(M, "SYS", [{"role": "user", "content": "hi"}])


@pytest.mark.parametrize(
    "stub",
    [
        Stub(create=anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))),
        Stub(create=NS(stop_reason="refusal", content=[])),
        Stub(create=TypeError("Could not resolve authentication method")),
        Stub(create=NS(stop_reason="max_tokens", content=[NS(type="text", text="cut off")])),
        Stub(create=NS(stop_reason="end_turn", content=[NS(type="thinking", text="")])),
    ],
)
def test_text_failures_become_llm_error(stub):
    with pytest.raises(LLMError):
        llm(stub).text("SYS", [{"role": "user", "content": "hi"}])
