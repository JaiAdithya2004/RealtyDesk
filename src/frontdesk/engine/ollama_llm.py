"""Local models through Ollama, for trying the assistant without spending API credits.

Set ``LLM_PROVIDER=ollama``. Everything else (prompts, tools, safety checks) is the same,
but a small local model chooses less well than Claude, so treat its behaviour as a rough
check, not as how the live assistant will behave.
"""

import httpx
from pydantic import BaseModel, ValidationError

from frontdesk.engine.llm import LLMError, Msg


class OllamaLLM:
    def __init__(
        self,
        *,
        url: str,
        model: str,
        context_tokens: int = 8192,
        timeout: float = 600.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.url, self.model = url.rstrip("/"), model
        # Ollama's default window is small and silently cuts the start off long prompts.
        self.context_tokens = context_tokens
        self.client = client or httpx.Client(timeout=timeout)

    def _chat(self, system: str, messages: list[Msg], schema: dict | None = None) -> str:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "options": {"num_ctx": self.context_tokens, "temperature": 0},
        }
        if "qwen3" in self.model:
            payload["think"] = False  # skip the long "thinking" text; far too slow per step
        if schema:
            payload["format"] = schema  # Ollama constrains the answer to this shape
        try:
            r = self.client.post(f"{self.url}/api/chat", json=payload)
            r.raise_for_status()
            text = r.json()["message"]["content"].strip()
        except httpx.HTTPStatusError as e:
            detail = f"Ollama returned {e.response.status_code}: {e.response.text[:200]}"
            raise LLMError(detail) from e
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            raise LLMError(f"cannot get a reply from Ollama: {type(e).__name__}: {e}") from e
        if not text:
            raise LLMError("empty reply")
        return text

    def structured[T: BaseModel](self, schema: type[T], system: str, messages: list[Msg]) -> T:
        text = self._chat(system, messages, schema.model_json_schema())
        try:
            return schema.model_validate_json(text)
        except ValidationError as e:
            raise LLMError(f"invalid structured output: {e}") from e

    def text(self, system: str, messages: list[Msg]) -> str:
        return self._chat(system, messages)
