"""Tracing seam. The engine only knows `Tracer`; Langfuse is one implementation.

    NoopTracer       default, and what you get without Langfuse keys
    RecordingTracer  tests: keeps every span in memory
    LangfuseTracer   real traces (Langfuse SDK v5, OpenTelemetry based)

Rules:
  * Tracing must never break or slow a chat turn: every Langfuse call is wrapped,
    and a failure just disables nothing and logs nothing sensitive.
  * Payloads are scrubbed (phones, emails) before leaving the process. Card/UPI/
    Aadhaar/PAN are already redacted by the engine before anything is stored.
  * session_id = conversation thread id, tags = [tenant], so one buyer's whole
    conversation is one session in Langfuse.
"""

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol

from pydantic import BaseModel

log = logging.getLogger("frontdesk.observability")

_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub_pii(obj: Any) -> Any:
    """Recursively mask phone numbers and emails in anything JSON-like."""
    if isinstance(obj, str):
        return _EMAIL.sub("[email]", _PHONE.sub("[phone]", obj))
    if isinstance(obj, dict):
        return {k: scrub_pii(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [scrub_pii(v) for v in obj]
    if isinstance(obj, BaseModel):
        return scrub_pii(obj.model_dump())
    return obj


class SpanHandle(Protocol):
    def update(self, *, output: Any = None, level: str | None = None, note: str | None = None): ...


class Tracer(Protocol):
    def trace(
        self, name: str, *, session_id: str, tenant_id: str, input: Any = None
    ) -> Any: ...  # context manager -> SpanHandle

    def span(self, name: str, *, input: Any = None, kind: str = "span") -> Any: ...

    def score(self, name: str, value: float, comment: str | None = None) -> None: ...

    def flush(self) -> None: ...


# ---------------------------------------------------------------------- no-op
class _NullHandle:
    def update(self, **_: Any) -> None:
        pass


class NoopTracer:
    @contextmanager
    def trace(self, name: str, **_: Any) -> Iterator[_NullHandle]:
        yield _NullHandle()

    @contextmanager
    def span(self, name: str, **_: Any) -> Iterator[_NullHandle]:
        yield _NullHandle()

    def score(self, *_: Any, **__: Any) -> None:
        pass

    def flush(self) -> None:
        pass


# ------------------------------------------------------------------ recording
class _RecHandle:
    def __init__(self, rec: dict) -> None:
        self._rec = rec

    def update(self, *, output: Any = None, level: str | None = None, note: str | None = None):
        if output is not None:
            self._rec["output"] = scrub_pii(output)
        if level:
            self._rec["level"] = level
        if note:
            self._rec["note"] = note


class RecordingTracer:
    """Keeps spans as dicts: {name, kind, depth, input, output, level, error}."""

    def __init__(self) -> None:
        self.spans: list[dict] = []
        self.scores: list[tuple[str, float]] = []
        self.traces: list[dict] = []
        self._depth = 0

    @contextmanager
    def trace(self, name: str, *, session_id: str, tenant_id: str, input: Any = None):
        self.traces.append(
            {
                "name": name,
                "session_id": session_id,
                "tenant_id": tenant_id,
                "input": scrub_pii(input),
            }
        )
        with self.span(name, input=input, kind="trace") as h:
            yield h

    @contextmanager
    def span(self, name: str, *, input: Any = None, kind: str = "span"):
        rec = {
            "name": name,
            "kind": kind,
            "depth": self._depth,
            "input": scrub_pii(input),
            "output": None,
            "level": None,
            "error": None,
        }
        self.spans.append(rec)
        self._depth += 1
        try:
            yield _RecHandle(rec)
        except BaseException as e:
            rec["error"] = type(e).__name__
            raise
        finally:
            self._depth -= 1

    def score(self, name: str, value: float, comment: str | None = None) -> None:
        self.scores.append((name, value))

    def flush(self) -> None:
        pass

    def names(self) -> list[str]:
        return [s["name"] for s in self.spans]


# ------------------------------------------------------------------- Langfuse
class _LfHandle:
    def __init__(self, obs: Any) -> None:
        self._obs = obs

    def update(self, *, output: Any = None, level: str | None = None, note: str | None = None):
        try:
            kw: dict[str, Any] = {}
            if output is not None:
                kw["output"] = scrub_pii(output)
            if level:
                kw["level"] = level
            if note:
                kw["status_message"] = note
            if kw:
                self._obs.update(**kw)
        except Exception:  # tracing must never break a turn
            log.debug("langfuse update failed", exc_info=True)


class LangfuseTracer:
    def __init__(self, client: Any, propagate: Any = None) -> None:
        self._lf = client
        self._propagate = propagate

    @contextmanager
    def trace(self, name: str, *, session_id: str, tenant_id: str, input: Any = None):
        with self._observe(name, "span", input, session_id=session_id, tenant_id=tenant_id) as h:
            yield h

    @contextmanager
    def span(self, name: str, *, input: Any = None, kind: str = "span"):
        with self._observe(name, kind, input) as h:
            yield h

    @contextmanager
    def _observe(self, name: str, kind: str, input: Any, **attrs: str):
        # Entering the context can fail (misconfigured SDK); degrade to a no-op for this span.
        try:
            stack = []
            if attrs and self._propagate:
                cm = self._propagate(session_id=attrs["session_id"], tags=[attrs["tenant_id"]])
                cm.__enter__()
                stack.append(cm)
            obs_cm = self._lf.start_as_current_observation(
                name=name, as_type=kind, input=scrub_pii(input)
            )
            obs = obs_cm.__enter__()
            stack.append(obs_cm)
        except Exception:
            log.debug("langfuse span start failed", exc_info=True)
            yield _NullHandle()
            return
        try:
            yield _LfHandle(obs)
        except BaseException as e:
            try:
                obs.update(level="ERROR", status_message=type(e).__name__)
            except Exception:
                log.debug("langfuse error update failed", exc_info=True)
            raise
        finally:
            for cm in reversed(stack):
                try:
                    cm.__exit__(None, None, None)
                except Exception:
                    log.debug("langfuse span end failed", exc_info=True)

    def score(self, name: str, value: float, comment: str | None = None) -> None:
        try:
            self._lf.score_current_trace(name=name, value=value, comment=comment)
        except Exception:
            log.debug("langfuse score failed", exc_info=True)

    def flush(self) -> None:
        try:
            self._lf.flush()
        except Exception:
            log.debug("langfuse flush failed", exc_info=True)


def make_tracer(settings: Any = None) -> Tracer:
    """Langfuse when both keys are set (and the SDK imports), otherwise no-op."""
    from frontdesk.config import get_settings

    s = settings or get_settings()
    if not (s.langfuse_public_key and s.langfuse_secret_key):
        return NoopTracer()
    try:
        import langfuse

        client = langfuse.Langfuse(
            public_key=s.langfuse_public_key,
            secret_key=s.langfuse_secret_key,
            host=s.langfuse_host,
            environment=s.environment,
        )
        return LangfuseTracer(client, getattr(langfuse, "propagate_attributes", None))
    except Exception:
        log.warning("Langfuse unavailable; tracing disabled", exc_info=True)
        return NoopTracer()


# --------------------------------------------------------------------- LLM wrap
class TracedLLM:
    """Wraps any LLM so each call is a 'generation' span."""

    def __init__(self, inner: Any, tracer: Tracer) -> None:
        self._inner, self._tracer = inner, tracer

    def structured(self, schema, system, messages):
        name = f"llm.{getattr(schema, '__name__', 'structured')}"
        with self._tracer.span(name, input={"messages": messages}, kind="generation") as h:
            out = self._inner.structured(schema, system, messages)
            h.update(output=out)
            return out

    def text(self, system, messages):
        with self._tracer.span("llm.text", input={"messages": messages}, kind="generation") as h:
            out = self._inner.text(system, messages)
            h.update(output=out)
            return out
