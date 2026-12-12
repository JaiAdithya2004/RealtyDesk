"""What a signed-in buyer told this company in earlier chats.

Only for signed-in buyers, matched on their account (never on something typed in chat),
and only within one company: what you told one builder is not passed to another.
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.db.models import Lead
from frontdesk.tools.my_visits import ACCOUNT_KEY, list_my_visits

REMEMBERED = ("budget_min_inr", "budget_max_inr", "bhk", "locality_pref", "timeline")
EARLIER_CHATS = 5


def recall(s: Session, tenant_id: str, thread_id: str, account: str | None, now: datetime) -> dict:
    """Empty for visitors and first-time buyers."""
    if not account:
        return {}
    leads = s.scalars(
        select(Lead)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.thread_id != thread_id,
            Lead.facts[ACCOUNT_KEY].astext == account,
        )
        .order_by(Lead.updated_at.desc(), Lead.id.desc())
        .limit(EARLIER_CHATS)
    ).all()
    if not leads:
        return {}
    memory: dict = {}
    for field in REMEMBERED:  # the most recent chat that mentioned it wins
        value = next((v for lead in leads if (v := getattr(lead, field)) is not None), None)
        if value is not None:
            memory[field] = value
    visits = list_my_visits(s, tenant_id, thread_id, account, now=now).data.visits
    if visits:
        memory["upcoming_visits"] = [{"project": v.project_name, "when": v.when} for v in visits]
    return memory
