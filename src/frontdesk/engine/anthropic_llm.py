"""Claude adapter for the LLM protocol (Anthropic Python SDK).

- structured(): `messages.parse(output_format=<Pydantic model>)` -> validated object.
  Forced tool_choice is rejected by current models, so we do not use it.
- Timeouts/retries: the SDK retries transient errors (max_retries) so we do not.
- Every failure (outage, auth, refusal, truncated/invalid output) becomes LLMError;
  the graph fails closed on it (safe handoff, never an unreviewed draft).
- Two model tiers: a fast/cheap one for extraction and critique, a stronger one
  for the buyer-facing text.
"""

import anthropic
from pydantic import BaseModel, ValidationError

from frontdesk.engine.llm import LLMError, Msg

DEFAULT_FAST = "claude-haiku-5-5"
DEFAULT_STRONG = "claude-sonnet-5-5"


def _prepare(messages: list[Msg]) -> list[dict]:
    """The API needs the first message to be from the user and non-empty content."""
    cleaned = [
        {"role": m["role"], "content": m["content"]} for m in messages if m["content"].strip()
    ]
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
    ) -> None:
        self.fast_model, self.strong_model = fast_model, strong_model
        # With no api_key the SDK resolves ANTHROPIC_API_KEY or an `ant auth login` profile.
        self.client = client or anthropic.Anthropic(
            api_key=api_key or None, timeout=timeout, max_retries=max_retries
        )

    def structured[T: BaseModel](self, schema: type[T], system: str, messages: list[Msg]) -> T:
        try:
            resp = self.client.messages.parse(
                model=self.fast_model,
                max_tokens=4000,  # adaptive thinking tokens count toward this
                system=system,
                messages=_prepare(messages),
                output_format=schema,
            )
        except (anthropic.APIError, TypeError) as e:  # TypeError: no credential configured
            raise LLMError(f"{type(e).__name__}: {e}") from e
        except (ValidationError, ValueError) as e:
            raise LLMError(f"invalid structured output: {e}") from e
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            raise LLMError(f"no usable output (stop_reason={resp.stop_reason})")
        return resp.parsed_output

    def text(self, system: str, messages: list[Msg]) -> str:
        try:
            resp = self.client.messages.create(
                model=self.strong_model,
                max_tokens=4000,
                system=system,
                messages=_prepare(messages),
                output_config={"effort": "low"},
            )
        except (anthropic.APIError, TypeError) as e:  # TypeError: no credential configured
            raise LLMError(f"{type(e).__name__}: {e}") from e
        if resp.stop_reason in ("refusal", "max_tokens"):
            raise LLMError(f"no usable output (stop_reason={resp.stop_reason})")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise LLMError("empty reply")
        return text


def make_llm(settings=None) -> AnthropicLLM:
    from frontdesk.config import get_settings

    s = settings or get_settings()
    return AnthropicLLM(
        fast_model=s.llm_model_fast,
        strong_model=s.llm_model_strong,
        api_key=s.anthropic_api_key or None,
    )
