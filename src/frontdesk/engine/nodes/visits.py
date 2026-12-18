"""Visit booking steps: confirm, wait for staff, finalise, and cancel."""

from langgraph.types import interrupt
from sqlalchemy import func, select

from frontdesk.db.models import Project, Slot, Visit
from frontdesk.engine import templates
from frontdesk.engine.deps import AUTO_APPROVER, MOVED_NOTE
from frontdesk.engine.nodes.base import NodeBase
from frontdesk.engine.state import AgentState
from frontdesk.tools import (
    confirm_visit,
    reject_visit,
    submit_for_approval,
)
from frontdesk.tools.my_visits import release_visit


class VisitNodes(NodeBase):
    def confirm_cancel(self, state: AgentState) -> dict:
        """Fixed wording, so the model cannot misreport what was cancelled."""
        return {
            "draft": templates.render("cancelled_by_you", state.get("lang"), **state["cancelled"]),
            "draft_trusted": True,
        }

    def book(self, state: AgentState) -> dict:
        """Confirm the held time straight away. The reply is fixed wording, so the model
        can neither claim a booking that failed nor misstate the time."""
        tenant, visit_id, now = state["tenant_id"], state["visit_id"], self.deps.clock()
        s, tx = self.session()
        with s, tx:
            lead_id, starts, project = s.execute(
                select(Visit.lead_id, Slot.starts_at, Project.name)
                .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
                .join(
                    Project,
                    (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id),
                )
                .where(Visit.tenant_id == tenant, Visit.id == visit_id)
            ).one()
            upcoming = s.scalar(
                select(func.count())
                .select_from(Visit)
                .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
                .where(
                    Visit.tenant_id == tenant,
                    Visit.lead_id == lead_id,
                    Visit.status == "confirmed",
                    Slot.starts_at > now,
                )
            )
            res = submit_for_approval(s, tenant, visit_id, now=now)
            moving = state.get("replaces_visit_id")
            full = not moving and upcoming >= self.deps.max_upcoming_visits
            if res.ok:
                decide = reject_visit if full else confirm_visit
                res = decide(s, tenant, visit_id, AUTO_APPROVER, now=now)
            if res.ok and moving:
                release_visit(s, tenant, moving, MOVED_NOTE)
        if not res.ok:
            entry = {"tool": "book_visit", "args": {}, "result": res.model_dump(mode="json")}
            return {
                "approval": None,
                "visit_id": None,
                "tool_results": state.get("tool_results", []) + [entry],
            }
        key = "too_many_visits" if full else "moved" if moving else "booked"
        return {
            "approval": "decided",
            "status": "ok",
            "draft_trusted": True,
            "draft": templates.render(
                key, state.get("lang"), when=templates.when(starts), project=project
            ),
        }

    def submit_approval(self, state: AgentState) -> dict:
        if self.deps.auto_confirm_visits:
            return self.book(state)
        s, tx = self.session()
        with s, tx:
            res = submit_for_approval(
                s, state["tenant_id"], state["visit_id"], now=self.deps.clock()
            )
        if res.ok:
            return {"approval": "pending", "status": "awaiting_approval"}
        entry = {"tool": "submit_for_approval", "args": {}, "result": res.model_dump(mode="json")}
        return {
            "approval": None,
            "visit_id": None,
            "tool_results": state.get("tool_results", []) + [entry],
        }

    def after_submit(self, state: AgentState) -> str:
        return "post_guards" if state.get("approval") == "decided" else "compose"

    def await_approval(self, state: AgentState) -> dict:
        decision = interrupt(
            {
                "kind": "visit_approval",
                "tenant_id": state["tenant_id"],
                "thread_id": state["thread_id"],
                "visit_id": state["visit_id"],
                "lead_id": state.get("lead_id"),
            }
        )
        return {"decision": decision if isinstance(decision, dict) else {}}

    def finalize_visit(self, state: AgentState) -> dict:
        dec = state.get("decision") or {}
        staff_id = (dec.get("staff_id") or "").strip()
        if not staff_id or not isinstance(dec.get("approved"), bool):
            return {"decision": None}  # not a valid staff decision; stay pending
        lang = state.get("lang")
        s, tx = self.session()
        with s, tx:
            run = confirm_visit if dec["approved"] else reject_visit
            res = run(
                s,
                state["tenant_id"],
                state["visit_id"],
                staff_id,
                note=dec.get("note"),
                now=self.deps.clock(),
            )
            if res.ok and dec["approved"] and state.get("replaces_visit_id"):
                release_visit(s, state["tenant_id"], state["replaces_visit_id"], MOVED_NOTE)
            slot_start = s.scalar(
                select(Slot.starts_at)
                .join(Visit, (Visit.tenant_id == Slot.tenant_id) & (Visit.slot_id == Slot.id))
                .where(Visit.tenant_id == state["tenant_id"], Visit.id == state["visit_id"])
            )
        if not res.ok and res.error_code == "hold_expired":
            key = "expired"
        elif not res.ok:
            return {"decision": None}
        else:
            key = "confirmed" if dec["approved"] else "rejected"
        return {
            "approval": "decided",
            "status": "ok",
            "draft_trusted": True,
            "draft": templates.render(key, lang, when=templates.when(slot_start)),
        }

    def after_finalize(self, state: AgentState) -> str:
        return "post_guards" if state.get("approval") == "decided" else "await_approval"
