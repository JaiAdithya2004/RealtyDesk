"""Engine service: the one seam both UIs and the API call.

    handle_message(tenant, conv_id, text) -> TurnResult   (buyer chat)
    resume_approval(tenant, thread_id, approved, staff_id) -> TurnResult   (staff)

A conversation = one LangGraph thread, id "<tenant>:<conv_id>". When the graph
is paused for staff approval, new buyer messages do NOT restart the graph (that
would orphan the pending approval); they get a fixed status reply instead.
"""

import logging
import re
import threading
import zlib
from dataclasses import dataclass, field

from langgraph.types import Command
from sqlalchemy import select

from frontdesk.db.models import Tenant
from frontdesk.engine import guards, templates
from frontdesk.engine.deps import Deps
from frontdesk.engine.graph import build_graph
from frontdesk.engine.store import add_message
from frontdesk.scoring import refresh_score

log = logging.getLogger("frontdesk.engine")
_CONV_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass
class TurnResult:
    thread_id: str
    reply: str
    status: str  # ok | awaiting_approval | handoff
    lang: str | None = None
    flags: list[str] = field(default_factory=list)


class Engine:
    _LOCK_STRIPES = 64

    def __init__(self, deps: Deps, checkpointer):
        self.deps = deps
        self.checkpointer = checkpointer  # kept so a deleted chat's saved state can be erased
        self.graph = build_graph(deps, checkpointer)
        # Two requests on the same conversation (double-click, retry) must not run
        # the graph concurrently. A fixed pool of striped locks keeps memory bounded.
        self._locks = [threading.Lock() for _ in range(self._LOCK_STRIPES)]

    def _lock(self, thread_id: str) -> threading.Lock:
        return self._locks[zlib.crc32(thread_id.encode()) % self._LOCK_STRIPES]

    # ------------------------------------------------------------ helpers
    @staticmethod
    def thread_id(tenant_id: str, conv_id: str) -> str:
        if not _CONV_ID.match(conv_id):
            raise ValueError("conv_id must be 1-64 chars of letters, digits, '_' or '-'")
        return f"{tenant_id}:{conv_id}"

    @staticmethod
    def _cfg(thread_id: str) -> dict:
        return {"configurable": {"thread_id": thread_id}}

    def _require_tenant(self, tenant_id: str) -> None:
        with self.deps.session_factory() as s:
            if s.scalar(select(Tenant.tenant_id).where(Tenant.tenant_id == tenant_id)) is None:
                raise ValueError(f"unknown tenant {tenant_id!r}")

    def _rescore(self, tenant_id: str, thread_id: str) -> None:
        """Keep the lead's score current. Never lets a scoring problem break the chat."""
        try:
            with self.deps.session_factory() as s, s.begin():
                refresh_score(s, tenant_id, thread_id)
        except Exception:
            log.warning("could not update lead score", exc_info=True)

    def pending_interrupt(self, thread_id: str) -> dict | None:
        snap = self.graph.get_state(self._cfg(thread_id))
        for task in snap.tasks:
            for itr in task.interrupts:
                return itr.value
        return None

    def _result(self, thread_id: str) -> TurnResult:
        v = self.graph.get_state(self._cfg(thread_id)).values
        return TurnResult(
            thread_id,
            v.get("reply", ""),
            v.get("status", "ok"),
            v.get("lang"),
            v.get("guard_flags", []),
        )

    # ------------------------------------------------------------ buyer
    def handle_message(
        self, tenant_id: str, conv_id: str, text: str, *, contact: dict | None = None
    ) -> TurnResult:
        self._require_tenant(tenant_id)
        tid = self.thread_id(tenant_id, conv_id)
        text = (text or "").strip()
        if not text:
            raise ValueError("empty message")

        # Card/UPI/Aadhaar/PAN never reach storage, the checkpoint, a model, or a trace.
        clean, sensitive = guards.redact(text)
        try:
            return self._handle(tenant_id, tid, clean, sensitive, text, contact)
        finally:
            self.deps.progress.clear(tid)

    def _handle(self, tenant_id, tid, clean, sensitive, text, contact) -> TurnResult:
        with (
            self._lock(tid),
            self.deps.tracer.trace(
                "chat.turn", session_id=tid, tenant_id=tenant_id, input={"message": clean}
            ) as h,
        ):
            if self.pending_interrupt(tid) is not None:
                result = self._while_pending(tenant_id, tid, text)
            else:
                self.graph.invoke(
                    {
                        "tenant_id": tenant_id,
                        "thread_id": tid,
                        "user_text": clean,
                        "sensitive": sensitive,
                        "contact": contact or {},
                    },
                    self._cfg(tid),
                )
                result = self._result(tid)
            h.update(output={"status": result.status, "flags": result.flags})
            self._rescore(tenant_id, tid)
            # Scores make turns filterable in Langfuse (e.g. every handoff or guard hit).
            self.deps.tracer.score("handoff", 1.0 if result.status == "handoff" else 0.0)
            self.deps.tracer.score("guard_flags", float(len(result.flags)))
            return result

    def _while_pending(self, tenant_id: str, tid: str, text: str) -> TurnResult:
        lang = self.graph.get_state(self._cfg(tid)).values.get("lang")
        text, sensitive = guards.redact(text)
        verdict = guards.pre_check(text, sensitive)
        reply = templates.render("still_pending", lang)
        with self.deps.session_factory() as s, s.begin():
            add_message(s, tenant_id, tid, "buyer", text)
            add_message(
                s,
                tenant_id,
                tid,
                "agent",
                reply,
                lang,
                {"status": "awaiting_approval", "flags": verdict.flags},
            )
        return TurnResult(tid, reply, "awaiting_approval", lang, verdict.flags)

    # ------------------------------------------------------------ staff
    def resume_approval(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        approved: bool,
        staff_id: str,
        note: str | None = None,
    ) -> TurnResult:
        if not thread_id.startswith(f"{tenant_id}:"):
            raise PermissionError("thread does not belong to this tenant")
        with (
            self._lock(thread_id),
            self.deps.tracer.trace(
                "staff.decision", session_id=thread_id, tenant_id=tenant_id,
                input={"approved": approved},
            ) as h,
        ):  # fmt: skip
            if self.pending_interrupt(thread_id) is None:
                raise LookupError("no approval is pending on this thread")
            decision = {"approved": approved, "staff_id": staff_id, "note": note}
            self.graph.invoke(Command(resume=decision), self._cfg(thread_id))
            result = self._result(thread_id)
            h.update(output={"status": result.status})
            self._rescore(tenant_id, thread_id)
            return result
