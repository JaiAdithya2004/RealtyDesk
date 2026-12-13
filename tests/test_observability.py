import pytest

from frontdesk.config import Settings
from frontdesk.engine.llm import FakeLLM, LLMError
from frontdesk.engine.schemas import Critique
from frontdesk.observability import (
    LangfuseTracer,
    NoopTracer,
    RecordingTracer,
    TracedLLM,
    make_tracer,
    scrub_pii,
)


def test_scrub_masks_phones_and_emails_recursively():
    out = scrub_pii(
        {
            "m": "call me on +91 98765 43210 or 9876543210, mail a.b+x@mail.co.in",
            "nested": [{"t": "phone 98765-43210"}],
            "n": 7,
        }
    )
    blob = str(out)
    assert "98765" not in blob and "@" not in blob and out["n"] == 7
    assert "[phone]" in blob and "[email]" in blob


def test_scrub_leaves_rupee_amounts_alone():
    assert scrub_pii("budget ₹85 lakh, 2.5 crore") == "budget ₹85 lakh, 2.5 crore"


def test_no_keys_means_noop_tracer(monkeypatch):
    # A developer's real keys may be in the environment; the test must not depend on them.
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert isinstance(make_tracer(Settings(_env_file=None)), NoopTracer)
    only_public = Settings(_env_file=None, langfuse_public_key="pk")
    assert isinstance(make_tracer(only_public), NoopTracer)


def test_noop_tracer_is_inert():
    t = NoopTracer()
    with t.trace("x", session_id="s", tenant_id="t") as h:
        h.update(output={"a": 1})
        with t.span("y") as h2:
            h2.update(level="ERROR")
    t.score("n", 1.0)
    t.flush()


def test_recording_tracer_nests_and_scrubs():
    t = RecordingTracer()
    with t.trace("turn", session_id="s", tenant_id="demo", input={"m": "mail me a@b.com"}):
        with t.span("child") as h:
            h.update(output="ok")
    assert t.names() == ["turn", "child"]
    assert [s["depth"] for s in t.spans] == [0, 1]
    assert "a@b.com" not in str(t.traces)


def test_span_records_the_exception_and_reraises():
    t = RecordingTracer()
    with pytest.raises(RuntimeError):
        with t.span("boom"):
            raise RuntimeError("x")
    assert t.spans[0]["error"] == "RuntimeError"


def test_traced_llm_makes_a_generation_span_and_passes_errors_through():
    t = RecordingTracer()
    inner = FakeLLM().queue(Critique, Critique(ok=True)).queue(str, "hello")
    llm = TracedLLM(inner, t)
    assert llm.structured(Critique, "sys", [{"role": "user", "content": "hi"}]).ok
    assert llm.text("sys", [{"role": "user", "content": "hi"}]) == "hello"
    assert [s["kind"] for s in t.spans] == ["generation", "generation"]

    def down(_):
        raise LLMError("outage")

    bad = TracedLLM(FakeLLM().queue(str, down), t)
    with pytest.raises(LLMError):
        bad.text("sys", [])
    assert t.spans[-1]["error"] == "LLMError"


# ---- a Langfuse client that misbehaves must never break the chat turn
class _ExplodingCtx:
    def __enter__(self):
        raise RuntimeError("langfuse is down")

    def __exit__(self, *a):
        return False


class _ExplodingClient:
    def start_as_current_observation(self, **_):
        return _ExplodingCtx()

    def flush(self):
        raise RuntimeError("flush failed")

    def score_current_trace(self, **_):
        raise RuntimeError("score failed")


def test_langfuse_failures_are_swallowed():
    t = LangfuseTracer(_ExplodingClient())
    with t.trace("x", session_id="s", tenant_id="t") as h:
        h.update(output="fine")
        with t.span("y"):
            pass
    t.score("n", 1)
    t.flush()


class _Obs:
    def __init__(self):
        self.updates = []

    def update(self, **kw):
        self.updates.append(kw)


class _Ctx:
    def __init__(self, obs, log, name):
        self.obs, self.log, self.name = obs, log, name

    def __enter__(self):
        self.log.append(("enter", self.name))
        return self.obs

    def __exit__(self, *a):
        self.log.append(("exit", self.name))


class _Client:
    def __init__(self):
        self.log, self.obs, self.kwargs = [], _Obs(), []

    def start_as_current_observation(self, **kw):
        self.kwargs.append(kw)
        return _Ctx(self.obs, self.log, kw["name"])


def test_langfuse_adapter_scrubs_input_and_sets_session():
    c = _Client()
    seen = {}

    def propagate(**kw):
        seen.update(kw)
        return _Ctx(None, c.log, "propagate")

    t = LangfuseTracer(c, propagate)
    with t.trace("chat.turn", session_id="demo:abc", tenant_id="demo", input={"m": "x@y.com"}) as h:
        h.update(output={"status": "ok"}, level="WARNING")
    assert seen == {"session_id": "demo:abc", "tags": ["demo"]}
    assert "x@y.com" not in str(c.kwargs)
    assert c.obs.updates == [{"output": {"status": "ok"}, "level": "WARNING"}]
    assert c.log[-1] == ("exit", "propagate")  # context unwound in reverse order
