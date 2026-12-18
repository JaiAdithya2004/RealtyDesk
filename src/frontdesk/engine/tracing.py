"""Wraps a graph node so each run is a tracing span and updates the progress indicator."""

from langgraph.errors import GraphInterrupt

from frontdesk.engine.progress import STAGES, Progress
from frontdesk.observability import Tracer

# Only these keys of a node's output are copied into a trace: no free text, no PII.
TRACE_KEYS = ("intent", "lang", "guard_action", "guard_flags", "status", "approval", "llm_failed")


def traced(tracer: Tracer, name: str, fn, progress: Progress | None = None):
    def run(state):
        if progress is not None and name in STAGES:
            progress.set(state.get("thread_id"), STAGES[name])
        with tracer.span(f"node.{name}") as h:
            try:
                out = fn(state)
            except GraphInterrupt:
                h.update(note="interrupted: waiting for staff")
                raise
            if isinstance(out, dict):
                h.update(output={k: out[k] for k in TRACE_KEYS if k in out})
            return out

    return run
