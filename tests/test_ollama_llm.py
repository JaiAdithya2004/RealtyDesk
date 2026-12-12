"""The local-model adapter, against a stand-in server."""

import json

import httpx
import pytest

from frontdesk.config import Settings
from frontdesk.engine.anthropic_llm import AnthropicLLM, make_llm
from frontdesk.engine.llm import LLMError
from frontdesk.engine.ollama_llm import OllamaLLM
from frontdesk.engine.schemas import Understanding

MSG = [{"role": "user", "content": "hi"}]


def llm(answer: str, status: int = 200, seen: list | None = None):
    def handle(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(status, json={"message": {"content": answer}})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    return OllamaLLM(url="http://local", model="m", client=client)


def test_structured_answers_are_validated_and_the_shape_is_requested():
    seen = []
    out = llm('{"intent": "greeting"}', seen=seen).structured(Understanding, "SYS", MSG)
    assert out.intent == "greeting"
    assert seen[0]["messages"][0] == {"role": "system", "content": "SYS"}
    assert "intent" in seen[0]["format"]["properties"]
    assert seen[0]["options"]["num_ctx"] >= 8192


@pytest.mark.parametrize("answer,status", [("not json", 200), ("", 200), ("{}", 404)])
def test_every_failure_becomes_llm_error(answer, status):
    with pytest.raises(LLMError):
        llm(answer, status).structured(Understanding, "SYS", MSG)


def test_the_provider_setting_picks_the_adapter():
    assert isinstance(make_llm(Settings(_env_file=None, llm_provider="ollama")), OllamaLLM)
    default = make_llm(Settings(_env_file=None, anthropic_api_key="test-key"))
    assert isinstance(default, AnthropicLLM)
    with pytest.raises(ValueError):
        make_llm(Settings(_env_file=None, llm_provider="olama"))
