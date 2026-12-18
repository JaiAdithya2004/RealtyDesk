"""Prompts and wording are editable files, and what we send the model stays small."""

import json
import re
from types import SimpleNamespace as NS

import pytest

from frontdesk import prompt_files
from frontdesk.engine import model_context, prompts, templates
from frontdesk.engine.anthropic_llm import AnthropicLLM
from frontdesk.engine.schemas import Critique, ToolDecision, Understanding
from frontdesk.spend import cost_usd
from frontdesk.tools import LLM_TOOL_SPECS
from tests.test_anthropic_llm import Stub


def test_every_tool_is_listed_with_its_arguments():
    text = prompts.decide()
    assert "{tools}" not in text
    for name, spec in LLM_TOOL_SPECS.items():
        assert f"- {name}(" in text
        for arg in spec.args_model.model_fields:
            assert arg in spec.signature()
    assert "visit_id:int, slot_id:int" in LLM_TOOL_SPECS["reschedule_visit"].signature()
    assert "bhk?:int 1-6" in LLM_TOOL_SPECS["search_units"].signature()


def test_the_short_tool_list_is_much_smaller_than_the_schemas():
    short = sum(len(s.signature()) for s in LLM_TOOL_SPECS.values())
    full = len(json.dumps([s.schema() for s in LLM_TOOL_SPECS.values()]))
    assert short < full / 2


def test_editing_a_prompt_file_takes_effect_without_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(prompt_files, "FOLDER", tmp_path)
    file = tmp_path / "reply.md"
    file.write_text("Be formal.", encoding="utf-8")
    assert prompts.reply() == "Be formal."
    file.write_text("Be casual and brief.", encoding="utf-8")
    assert prompts.reply() == "Be casual and brief."


def test_every_fixed_reply_has_both_languages_with_the_same_blanks():
    replies = json.loads(prompt_files.read("replies.json"))
    for key, by_lang in replies.items():
        assert set(by_lang) == {"en", "hinglish"}, key
        blanks = [set(re.findall(r"{(\w+)}", t)) for t in by_lang.values()]
        assert blanks[0] == blanks[1], key
    assert "Aarav Skyline" in templates.render("booked", "en", project="Aarav Skyline", when="x")


def test_the_context_drops_what_the_model_does_not_need():
    row = {"unit_id": 1, "price_inr": 8500000, "price_display": "₹85 L", "stale": False,
           "as_of": "2026-01-01", "facing": None}  # fmt: skip
    old = {**row, "stale": True}
    state = {"tool_results": [{"tool": "t", "result": {"ok": True, "data": {"units": [row, old]}}}],
             "slots": {}, "approval": None}  # fmt: skip
    body = model_context.context(state)["content"].removeprefix("CONTEXT ")
    fresh, stale = json.loads(body)["tool_results"][0]["result"]["data"]["units"]
    assert fresh == {"unit_id": 1, "price_display": "₹85 L"}
    assert stale["stale"] is True and stale["as_of"] == "2026-01-01"
    assert "approval" not in body and "slots" not in body


def parsed_call(schema, value, **llm_kw):
    stub = Stub(parse=NS(stop_reason="end_turn", parsed_output=value))
    llm = AnthropicLLM(client=stub, **llm_kw)
    llm.structured(schema, "SYS", [{"role": "user", "content": "hi"}])
    return stub.calls["parse"][0]


@pytest.mark.parametrize(
    "schema,value,thinks",
    [
        (Understanding, Understanding(intent="greeting"), False),
        (Critique, Critique(ok=True), False),
        (ToolDecision, ToolDecision(action="finish"), True),
    ],
)
def test_only_the_simple_checks_run_without_thinking(schema, value, thinks):
    assert ("thinking" not in parsed_call(schema, value)) is thinks


def test_the_savings_can_be_switched_off():
    call = parsed_call(Critique, Critique(ok=True), prompt_cache=False, thinking_on_checks=True)
    assert call["system"] == "SYS" and "thinking" not in call
    bigger = parsed_call(Critique, Critique(ok=True), fast_model="claude-opus-5-5")
    assert "thinking" not in bigger


def test_cached_input_is_billed_at_its_own_rate():
    normal = cost_usd("claude-haiku-5-5", 10_000, 0)
    assert cost_usd("claude-haiku-5-5", 0, 0, cache_read=10_000) == pytest.approx(normal * 0.1)
    assert cost_usd("claude-haiku-5-5", 0, 0, cache_write=10_000) == pytest.approx(normal * 1.25)
