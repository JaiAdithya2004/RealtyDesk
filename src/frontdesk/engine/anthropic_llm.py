"""Claude adapter for the LLM protocol (Anthropic Python SDK).

- structured(): `messages.parse(output_format=<Pydantic model>)` -> validated object.
  Forced tool_choice is rejected by current models, so we do not use it.
- Timeouts/retries: the SDK retries transient errors (max_retries) so we do not.
- Every failure (outage, auth, refusal, truncated/invalid output) becomes LLMError;
  the graph fails closed on it (safe handoff, never an unreviewed draft).
- Two model settings: one for extraction and critique, one for the buyer-facing
  text. Both default to the cheapest model; raise the second for better replies.
- With a meter attached, spend is checked before each call and recorded after.
- To save tokens: system prompts are cached by the API (a repeat costs about a tenth),
  effort is low, and the two simple yes/no style steps run without thinking.
"""

import anthropic
from pydantic import BaseModel, ValidationError

from frontdesk.engine.llm import LLMError, Msg
from frontdesk.engine.schemas import Critique, Understanding

DEFAULT_FAST = "claude-haiku-5-5"
DEFAULT_STRONG = "claude-haiku-5-5"
DEFAULT_CONTEXT_CHARS = 24_000  # chat history plus tool results; roughly 6-8k tokens
DEFAULT_OUTPUT_TOKENS = 2000  # includes the model's thinking
NO_THINKING = (Understanding, Critique)  # classify a message, check a draft


def _prepare(messages: list[Msg], max_chars: int = DEFAULT_CONTEXT_CHARS) -> list[dict]:
    """The API needs the first message to be from the user and non-empty content."""
    cleaned = [
        {"role": m["role"], "content": m["content"]} for m in messages if m["content"].strip()
    ]
    # Over the limit, forget the oldest turns first. The last two (the buyer's
    # message and the tool results) are always sent.
    size = sum(len(m["content"]) for m in cleaned)
    while size > max_chars and len(cleaned) > 2:
        size -= len(cleaned.pop(0)["content"])
    while cleaned and cleaned[0]["role"] != "user":
        cleaned.pop(0)
    if not cleaned:
        raise LLMError("no user message to send")
    return cleaned


class AnthropicLLM:
    def __init__(
        self,
        *,
        fast_model: str = DEFAULT_FAST,
        strong_model: str = DEFAULT_STRONG,
        api_key: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 2,
        client: anthropic.Anthropic | None = None,
        meter=None,
        max_context_chars: int = DEFAULT_CONTEXT_CHARS,
        max_output_tokens: int = DEFAULT_OUTPUT_TOKENS,
        prompt_cache: bool = True,
        thinking_on_checks: bool = False,
    ) -> None:
        self.meter = meter
        self.prompt_cache, self.thinking_on_checks = prompt_cache, thinking_on_checks
        self.max_context_chars, self.max_output_tokens = max_context_chars, max_output_tokens
        self.fast_model, self.strong_model = fast_model, strong_model
        # With no api_key the SDK resolves ANTHROPIC_API_KEY or an `ant auth login` profile.
        self.client = client or anthropic.Anthropic(
            api_key=api_key or None, timeout=timeout, max_retries=max_retries
        )

    def _check_budget(self) -> None:
        if self.meter:
            self.meter.check()

    def _record(self, model: str, resp) -> None:
        usage = getattr(resp, "usage", None)
        if self.meter and usage:
            self.meter.record(
                model,
                usage.input_tokens,
                usage.output_tokens,
                cache_write=getattr(usage, "cache_creation_input_tokens", None) or 0,
                cache_read=getattr(usage, "cache_read_input_tokens", None) or 0,
            )

    def _system(self, text: str):
        if not self.prompt_cache:
            return text
        return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]

    def _thinking(self, schema) -> dict:
        # Only Haiku is switched: some larger models do not allow turning thinking off.
        if self.thinking_on_checks or schema not in NO_THINKING:
            return {}
        if not self.fast_model.startswith("claude-haiku-5"):
            return {}
        return {"thinking": {"type": "disabled"}}

    def structured[T: BaseModel](self, schema: type[T], system: str, messages: list[Msg]) -> T:
        self._check_budget()
        try:
            resp = self.client.messages.parse(
                model=self.fast_model,
                max_tokens=self.max_output_tokens,
                system=self._system(system),
                messages=_prepare(messages, self.max_context_chars),
                output_format=schema,
                output_config={"effort": "low"},  # less thinking, fewer tokens
                **self._thinking(schema),
            )
        except (anthropic.APIError, TypeError) as e:  # TypeError: no credential configured
            raise LLMError(f"{type(e).__name__}: {e}") from e
        except (ValidationError, ValueError) as e:
            raise LLMError(f"invalid structured output: {e}") from e
        self._record(self.fast_model, resp)
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            raise LLMError(f"no usable output (stop_reason={resp.stop_reason})")
        return resp.parsed_output

    def text(self, system: str, messages: list[Msg]) -> str:
        self._check_budget()
        try:
            resp = self.client.messages.create(
                model=self.strong_model,
                max_tokens=self.max_output_tokens,
                system=self._system(system),
                messages=_prepare(messages, self.max_context_chars),
                output_config={"effort": "low"},
            )
        except (anthropic.APIError, TypeError) as e:  # TypeError: no credential configured
            raise LLMError(f"{type(e).__name__}: {e}") from e
        self._record(self.strong_model, resp)
        if resp.stop_reason in ("refusal", "max_tokens"):
            raise LLMError(f"no usable output (stop_reason={resp.stop_reason})")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise LLMError("empty reply")
        return text


def make_llm(settings=None, meter=None):
    from frontdesk.config import get_settings
    from frontdesk.engine.ollama_llm import OllamaLLM

    s = settings or get_settings()
    if s.llm_provider == "ollama":
        return OllamaLLM(url=s.ollama_url, model=s.ollama_model)
    if s.llm_provider != "anthropic":
        raise ValueError(f"LLM_PROVIDER must be anthropic or ollama, not {s.llm_provider!r}")
    return AnthropicLLM(
        fast_model=s.llm_model_fast,
        strong_model=s.llm_model_strong,
        api_key=s.anthropic_api_key or None,
        meter=meter,
        max_context_chars=s.llm_max_context_chars,
        max_output_tokens=s.llm_max_output_tokens,
        prompt_cache=s.llm_prompt_cache,
        thinking_on_checks=s.llm_thinking_on_checks,
    )
