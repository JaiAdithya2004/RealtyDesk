"""The LangGraph state graph: wiring only. The steps live in `frontdesk.engine.nodes`.

START -> pre_guards -> understand -> capture_lead -> router
router -> tool_think <-> tool_act   (step-capped loop)   | handoff | post_guards
tool_think decides for every message whether a tool is needed, then goes to compose, or:
  -> submit_approval (if a visit was held or moved) -> compose
                      with auto_confirm_visits: book it -> post_guards (fixed reply)
  -> confirm_cancel (if a visit was cancelled) -> post_guards (fixed reply)
compose -> reflect -> (retry compose once | handoff) -> post_guards -> send
send -> await_approval (interrupt) -> finalize_visit -> post_guards -> send -> END

Every model failure (outage, refusal, invalid structure) fails CLOSED: the buyer
gets a fixed handoff message and a human is notified; an unreviewed draft is
never sent. Fixed templates are marked `draft_trusted` and skip post checks.

The interrupt sits BEFORE confirm_visit. Side effects happen in earlier nodes
(submit_approval) because a node that calls interrupt() re-runs from its top
on resume.
"""

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from frontdesk.engine.deps import Deps
from frontdesk.engine.nodes.intake import IntakeNodes
from frontdesk.engine.nodes.reply import ReplyNodes
from frontdesk.engine.nodes.tools import ToolNodes
from frontdesk.engine.nodes.visits import VisitNodes
from frontdesk.engine.state import AgentState
from frontdesk.engine.tracing import traced


def build_graph(deps: Deps, checkpointer: BaseCheckpointSaver):
    intake, tools, visits, reply = (
        IntakeNodes(deps),
        ToolNodes(deps),
        VisitNodes(deps),
        ReplyNodes(deps),
    )

    g = StateGraph(AgentState)
    steps = {
        "pre_guards": intake.pre_guards,
        "understand": intake.understand,
        "capture_lead": intake.capture_lead,
        "tool_think": tools.tool_think,
        "tool_act": tools.tool_act,
        "submit_approval": visits.submit_approval,
        "confirm_cancel": visits.confirm_cancel,
        "await_approval": visits.await_approval,
        "finalize_visit": visits.finalize_visit,
        "compose": reply.compose,
        "reflect": reply.reflect,
        "handoff": reply.handoff,
        "post_guards": reply.post_guards,
        "send": reply.send,
    }
    for name, fn in steps.items():
        g.add_node(name, traced(deps.tracer, name, fn, deps.progress))

    g.add_edge(START, "pre_guards")
    g.add_conditional_edges(
        "pre_guards", intake.after_pre, ["understand", "handoff", "post_guards"]
    )
    g.add_edge("understand", "capture_lead")
    g.add_conditional_edges("capture_lead", intake.route, ["tool_think", "handoff", "post_guards"])
    g.add_conditional_edges(
        "tool_think",
        tools.after_think,
        ["tool_act", "submit_approval", "confirm_cancel", "compose"],
    )
    g.add_edge("confirm_cancel", "post_guards")
    g.add_edge("tool_act", "tool_think")
    g.add_conditional_edges("submit_approval", visits.after_submit, ["post_guards", "compose"])
    g.add_conditional_edges("compose", reply.after_compose, ["reflect", "post_guards", "handoff"])
    g.add_conditional_edges("reflect", reply.after_reflect, ["post_guards", "compose", "handoff"])
    g.add_edge("handoff", "post_guards")
    g.add_edge("post_guards", "send")
    g.add_conditional_edges("send", reply.after_send, ["await_approval", END])
    g.add_edge("await_approval", "finalize_visit")
    g.add_conditional_edges(
        "finalize_visit", visits.after_finalize, ["post_guards", "await_approval"]
    )
    return g.compile(checkpointer=checkpointer)
