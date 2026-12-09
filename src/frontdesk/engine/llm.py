"""LLM seam. The graph only knows this protocol, so providers are swappable and
tests use a scripted fake (deterministic, free, no network)."""

from collections import deque
from collections.abc import Callable
from typing import Any, Protocol, TypedDict

from pydantic import BaseModel


class LLMError(Exception):
    """The model call failed or returned unusable output (refusal, invalid structure, outage)."""


class Msg(TypedDict):
    role: str  # "user" | "assistant"
    content: str


class LLM(Protocol):
    def structured[T: BaseModel](self, schema: type[T], system: str, messages: list[Msg]) -> T: ...

    def text(self, system: str, messages: list[Msg]) -> str: ...


class FakeLLM:
    """Scripted responses, consumed FIFO per output type. Each item is either a
    ready value or a callable(messages) -> value. An unscripted call fails loudly,
    so a test can assert 'the model was NOT called'."""

    def __init__(self) -> None:
        self._queues: dict[Any, deque] = {}
        self.calls: list[dict] = []

    def queue(self, schema: Any, *items: Any) -> "FakeLLM":
        self._queues.setdefault(schema, deque()).extend(items)
        return self

    def _next(self, key: Any, system: str, messages: list[Msg]) -> Any:
        self.calls.append(
            {"kind": getattr(key, "__name__", str(key)), "system": system, "messages": messages}
        )
        q = self._queues.get(key)
        if not q:
            raise AssertionError(
                f"FakeLLM: no scripted response for {getattr(key, '__name__', key)}"
            )
        item = q.popleft()
        return (
            item(messages)
            if isinstance(item, Callable) and not isinstance(item, BaseModel)
            else item
        )

    def structured(self, schema, system, messages):
        return self._next(schema, system, messages)

    def text(self, system, messages):
        return self._next(str, system, messages)

    def count(self, kind: str) -> int:
        return sum(1 for c in self.calls if c["kind"] == kind)
