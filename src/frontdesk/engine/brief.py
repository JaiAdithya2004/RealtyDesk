"""Lead brief for the human who takes over.

A brief has two parts:
  * FACTS     rendered by code straight from the database (contact, requirements,
              budget, visits, handoffs, guard flags). Cannot be wrong.
  * NARRATIVE written by the model (what the buyer wants, tone, suggested next step).

The narrative is machine-checked before it is stored: any rupee amount must equal
one of the lead's recorded budget figures, any "N BHK" must equal the lead's BHK,
and no other digits are allowed except small counts that appear in the facts.
One retry with the issues listed; if it still fails, or the model is down, the brief
is the facts block alone. A brief never blocks or breaks a chat.
"""

import re
from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.common.money import format_inr, parse_amounts
from frontdesk.common.timeutil import IST
from frontdesk.db.models import GuardEvent, Handoff, Lead, LeadBrief, Message, Project, Slot, Visit
from frontdesk.engine.llm import LLM, LLMError, Msg

TRANSCRIPT_TURNS = 16
_LANG = {"en": "English", "hinglish": "Hinglish", "hi-deva": "Hindi (Devanagari)"}


class BriefNarrative(BaseModel):
    summary: str = Field(description="2-4 sentences: who the buyer is and what they want")
    next_step: str = Field(description="One sentence: the best next action for the human")


SYSTEM = """You write a short handover note for a real-estate sales person who is about to
take over a chat from an AI front-desk agent. Use ONLY the facts block and transcript you are given.

Hard rules:
- Write in English.
- Do NOT write any numbers, prices, dates, times, phone numbers or unit numbers. They are shown
  separately in the facts block. (You may write "3 BHK" only if the facts block says that BHK.)
- Do not invent preferences, promises or commitments that are not in the transcript.
- Do not comment on the buyer's religion, caste, community or nationality.
- Say what is still unknown (for example: no phone number yet) when it matters.
"""


# ------------------------------------------------------------------ facts
@dataclass
class Facts:
    text: str
    visit_count: int
    handoff_count: int


def _when(dt: datetime) -> str:
    return dt.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")


def render_facts(s: Session, lead: Lead) -> Facts:
    t, lid = lead.tenant_id, lead.id
    lines = [f"Name: {lead.name or 'not given'}"]
    lines.append(f"Phone: {lead.phone or 'not given'}")
    if lead.email:
        lines.append(f"Email: {lead.email}")
    lines.append(f"Language: {_LANG.get(lead.lang, lead.lang)}")
    want = []
    if lead.bhk:
        want.append(f"{lead.bhk} BHK")
    if lead.locality_pref:
        want.append(f"in {lead.locality_pref}")
    lines.append("Looking for: " + (" ".join(want) if want else "not stated"))
    if lead.budget_min_inr or lead.budget_max_inr:
        lo, hi = lead.budget_min_inr, lead.budget_max_inr
        if lo and hi:
            lines.append(f"Budget: {format_inr(lo)} to {format_inr(hi)}")
        else:
            lines.append(f"Budget: {'up to ' + format_inr(hi) if hi else 'from ' + format_inr(lo)}")
    else:
        lines.append("Budget: not stated")
    lines.append(f"Timeline: {lead.timeline or 'not stated'}")
    lines.append(f"Status: {lead.status}")

    visits = s.execute(
        select(Visit.status, Slot.starts_at, Project.name)
        .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
        .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
        .where(Visit.tenant_id == t, Visit.lead_id == lid)
        .order_by(Visit.created_at, Visit.id)
    ).all()
    if visits:
        lines.append("Visits:")
        lines += [f"  - {v.status}: {v.name}, {_when(v.starts_at)}" for v in visits]
    else:
        lines.append("Visits: none")

    handoffs = s.execute(
        select(Handoff.reason, Handoff.status)
        .where(Handoff.tenant_id == t, Handoff.lead_id == lid)
        .order_by(Handoff.id)
    ).all()
    if handoffs:
        lines.append("Handoffs: " + "; ".join(f"{h.reason} ({h.status})" for h in handoffs))

    flags = s.execute(
        select(GuardEvent.guard, func.count())
        .where(GuardEvent.tenant_id == t, GuardEvent.thread_id == lead.thread_id)
        .group_by(GuardEvent.guard)
        .order_by(GuardEvent.guard)
    ).all()
    if flags:
        lines.append("Safety flags: " + ", ".join(f"{g} x{n}" for g, n in flags))
    return Facts("\n".join(lines), len(visits), len(handoffs))


# ------------------------------------------------------------------ verifier
_BHK = re.compile(r"(\d+)\s*-?\s*bhk", re.I)
_DIGITS = re.compile(r"\d+")


def verify_narrative(text: str, lead: Lead, facts: Facts) -> tuple[bool, list[dict]]:
    """Every number in `text` must be traceable to the lead record. Returns (ok, checks)."""
    checks: list[dict] = []
    budgets = [b for b in (lead.budget_min_inr, lead.budget_max_inr) if b]
    scrubbed = text

    for a in parse_amounts(text):
        ok = any(abs(a.value - b) <= a.tol + 0.5 for b in budgets)
        checks.append({"kind": "money", "text": a.text, "value": a.value, "ok": ok})
        scrubbed = scrubbed.replace(a.text, " ", 1)

    for m in _BHK.finditer(text):
        ok = lead.bhk is not None and int(m.group(1)) == lead.bhk
        checks.append({"kind": "bhk", "text": m.group(0), "ok": ok})
    scrubbed = _BHK.sub(" ", scrubbed)

    counts = {facts.visit_count, facts.handoff_count}
    for m in _DIGITS.finditer(scrubbed):
        ok = int(m.group(0)) in counts and len(m.group(0)) == 1
        checks.append({"kind": "number", "text": m.group(0), "ok": ok})

    return all(c["ok"] for c in checks), checks


# ------------------------------------------------------------------ build
def _transcript(s: Session, lead: Lead) -> str:
    rows = s.scalars(
        select(Message)
        .where(Message.tenant_id == lead.tenant_id, Message.thread_id == lead.thread_id)
        .order_by(Message.id.desc())
        .limit(TRANSCRIPT_TURNS)
    ).all()[::-1]
    return "\n".join(f"{m.role}: {m.content}" for m in rows) or "(no messages)"


def _generate(llm: LLM, facts: Facts, transcript: str, lead: Lead) -> tuple[str | None, list[dict]]:
    """Up to two attempts. Returns (narrative or None, checks of the last attempt)."""
    issues: list[str] = []
    checks: list[dict] = []
    for _ in range(2):
        prompt = f"FACTS\n{facts.text}\n\nTRANSCRIPT\n{transcript}"
        if issues:
            prompt += "\n\nYour previous attempt was rejected: " + "; ".join(issues)
        try:
            n = llm.structured(BriefNarrative, SYSTEM, [Msg(role="user", content=prompt)])
        except LLMError:
            return None, [{"kind": "fallback", "reason": "llm_error", "ok": True}]
        text = f"{n.summary.strip()}\n\nSuggested next step: {n.next_step.strip()}"
        ok, checks = verify_narrative(text, lead, facts)
        if ok:
            return text, checks
        issues = [
            f"'{c['text']}' ({c['kind']}) is not supported by the record"
            for c in checks
            if not c["ok"]
        ]
    return None, checks + [{"kind": "fallback", "reason": "verification_failed", "ok": True}]


def latest_brief(s: Session, tenant_id: str, lead_id: int) -> LeadBrief | None:
    return s.scalars(
        select(LeadBrief)
        .where(LeadBrief.tenant_id == tenant_id, LeadBrief.lead_id == lead_id)
        .order_by(LeadBrief.id.desc())
        .limit(1)
    ).first()


def build_brief(s: Session, llm: LLM, tenant_id: str, lead_id: int) -> tuple[LeadBrief, bool]:
    """Create (or reuse) the brief for a lead. Returns (brief, created).

    A stored brief is reused while its facts block is identical to the current one,
    so the model is only called when something about the lead actually changed.
    Raises LookupError for a lead that is not in this tenant."""
    lead = s.scalars(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id)).first()
    if lead is None:
        raise LookupError("lead not found")
    facts = render_facts(s, lead)

    prev = latest_brief(s, tenant_id, lead_id)
    if prev is not None and (prev.body == facts.text or prev.body.startswith(facts.text + "\n\n")):
        # A brief that fell back because the model was down is retried next time.
        outage = any(c.get("reason") == "llm_error" for c in prev.numbers_checked)
        if not outage:
            return prev, False

    narrative, checks = _generate(llm, facts, _transcript(s, lead), lead)
    body = facts.text if narrative is None else f"{facts.text}\n\n{narrative}"
    brief = LeadBrief(
        tenant_id=tenant_id, lead_id=lead_id, body=body, numbers_checked=checks, verified=True
    )
    s.add(brief)
    s.flush()
    return brief, True
