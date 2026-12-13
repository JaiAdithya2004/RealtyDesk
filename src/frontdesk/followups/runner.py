"""Who the follow-up agent looks at, what happens to its decision, and how a message goes out.

The agent (agent.py) decides *what* to do. This file decides *whether it is allowed to*:

- only leads that went quiet or just visited, never one that asked us to stop, has an open
  handoff, already has an upcoming visit, or was contacted recently;
- at most `followup_max_per_lead` messages per lead, `followup_min_gap_hours` apart, and
  `followup_max_per_cycle` leads per check (a cost cap), only in daytime hours (IST);
- the company's switch: off, draft for staff to approve (default), or send automatically.

Delivery is done here, by code: the message goes into the buyer's chat, and by email if we
have an address, using a fixed wrapper (replies.json). Nothing else is ever sent.
"""

import logging
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from frontdesk.common.timeutil import IST
from frontdesk.config import Settings
from frontdesk.db.models import FollowUp, Handoff, Lead, Message, Slot, Tenant, Visit
from frontdesk.engine import templates
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import LLMError
from frontdesk.engine.store import add_message
from frontdesk.followups.agent import Outcome, decide
from frontdesk.notifications.notify import Notifier
from frontdesk.privacy.consent import followups_ok
from frontdesk.tools.leads import NO_FOLLOWUPS

log = logging.getLogger("frontdesk.followups")
STALE_DRAFTING = timedelta(minutes=15)
AFTER_VISIT_LOOKBACK = timedelta(days=7)


class FollowupError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def in_window(now: datetime, cfg: Settings) -> bool:
    return cfg.followup_window_start_hour <= now.astimezone(IST).hour < cfg.followup_window_end_hour


# ------------------------------------------------------------------ who to look at
def _trigger(db: Session, lead: Lead, rows: list[FollowUp], now: datetime, cfg: Settings):
    """("quiet" | "after_visit", whole days) or None when this lead should be left alone."""
    if (lead.facts or {}).get(NO_FOLLOWUPS):
        return None
    if lead.outcome in ("bought", "lost"):  # the story is over
        return None
    if not followups_ok(db, lead, cfg):  # no agreement to follow-ups, or asked to be deleted
        return None
    if db.scalar(
        select(func.count()).where(
            Handoff.tenant_id == lead.tenant_id,
            Handoff.thread_id == lead.thread_id,
            Handoff.status == "open",
        )
    ):
        return None  # a person is already on it
    if any(r.status in ("drafting", "pending_approval", "flagged") for r in rows):
        return None
    if any(r.status == "waited" and r.not_before and r.not_before > now for r in rows):
        return None
    if sum(1 for r in rows if r.status == "sent") >= cfg.followup_max_per_lead:
        return None
    gap = now - timedelta(hours=cfg.followup_min_gap_hours)
    if any(r.status in ("sent", "rejected", "dismissed") and r.created_at > gap for r in rows):
        return None

    visits = db.execute(
        select(Slot.starts_at, Slot.ends_at)
        .join(Visit, (Visit.tenant_id == Slot.tenant_id) & (Visit.slot_id == Slot.id))
        .where(
            Visit.tenant_id == lead.tenant_id,
            Visit.lead_id == lead.id,
            Visit.status == "confirmed",
        )
    ).all()
    if any(starts > now for starts, _ in visits):
        return None  # they are coming; leave them be

    done = now - timedelta(hours=cfg.followup_after_visit_hours)
    for _, ends in sorted(visits, key=lambda v: v[1], reverse=True):
        if now - AFTER_VISIT_LOOKBACK <= ends <= done and not any(
            r.created_at > ends for r in rows
        ):
            return "after_visit", max(0, (now - ends).days)

    last = (
        db.scalar(
            select(func.max(Message.created_at)).where(
                Message.tenant_id == lead.tenant_id,
                Message.thread_id == lead.thread_id,
                Message.role == "buyer",
            )
        )
        or lead.updated_at
    )
    quiet = now - last
    if (
        timedelta(hours=cfg.followup_quiet_hours)
        <= quiet
        <= timedelta(days=cfg.followup_max_age_days)
    ):
        return "quiet", quiet.days
    return None


def candidates(db: Session, tenant_id: str, now: datetime, cfg: Settings, limit: int) -> list:
    """[(lead_id, trigger, days)], best leads first."""
    leads = db.scalars(
        select(Lead)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.status.notin_(("closed", "handoff")),
            or_(Lead.email.is_not(None), Lead.phone.is_not(None)),
        )
        .order_by(Lead.score.desc().nulls_last(), Lead.id)
        .limit(500)
    ).all()
    by_lead: dict[int, list[FollowUp]] = {}
    for f in db.scalars(select(FollowUp).where(FollowUp.tenant_id == tenant_id)):
        by_lead.setdefault(f.lead_id, []).append(f)
    out = []
    for lead in leads:
        t = _trigger(db, lead, by_lead.get(lead.id, []), now, cfg)
        if t:
            out.append((lead.id, *t))
            if len(out) >= limit:
                break
    return out


# ------------------------------------------------------------------ one cycle
def run_cycle(deps: Deps, notifier: Notifier, cfg: Settings, now: datetime) -> Counter:
    """Look at the leads that need it. Safe to call from several servers at once."""
    stats: Counter = Counter()
    if not cfg.followups_enabled or not in_window(now, cfg):
        return stats
    factory = deps.session_factory
    with factory() as s, s.begin():
        s.query(FollowUp).filter(
            FollowUp.status == "drafting", FollowUp.created_at < now - STALE_DRAFTING
        ).delete()  # a worker that died mid-way
        tenants = s.scalars(select(Tenant).where(Tenant.followup_mode != "off")).all()
        s.expunge_all()
    budget = cfg.followup_max_per_cycle
    for tenant in tenants:
        if budget <= 0:
            break
        with factory() as s:
            todo = candidates(s, tenant.tenant_id, now, cfg, budget)
        for lead_id, trigger, days in todo:
            budget -= 1
            claim = _claim(factory, tenant.tenant_id, lead_id, trigger)
            if claim is None:
                continue  # someone else has it
            try:
                outcome = decide(deps, cfg, tenant, lead_id, trigger, days, now)
            except LLMError as e:
                _drop(factory, tenant.tenant_id, claim)
                log.warning("follow-up agent paused, model unavailable: %s", e)
                stats["model_unavailable"] += 1
                return stats
            except Exception:
                _drop(factory, tenant.tenant_id, claim)
                log.warning("follow-up failed for lead %s", lead_id, exc_info=True)
                stats["error"] += 1
                continue
            stats[_settle(deps, notifier, cfg, tenant, claim, outcome, now)] += 1
    return stats


def _claim(factory, tenant_id: str, lead_id: int, trigger: str) -> int | None:
    try:
        with factory() as s, s.begin():
            row = FollowUp(tenant_id=tenant_id, lead_id=lead_id, trigger=trigger, status="drafting")
            s.add(row)
            s.flush()
            return row.id
    except IntegrityError:
        return None


def _drop(factory, tenant_id: str, followup_id: int) -> None:
    with factory() as s, s.begin():
        s.query(FollowUp).filter(
            FollowUp.tenant_id == tenant_id, FollowUp.id == followup_id
        ).delete()


def _settle(deps, notifier, cfg, tenant: Tenant, followup_id: int, o: Outcome, now) -> str:
    """Record what the agent decided and, if it is allowed, send. Returns a label for stats."""
    with deps.session_factory() as s, s.begin():
        f = s.get(FollowUp, (followup_id))
        f.reason, f.steps = o.reason, o.steps
        if o.action == "wait":
            f.status, f.not_before = "waited", now + timedelta(days=o.wait_days)
            return "waited"
        if o.action == "flag_staff":
            f.status = "flagged"
            return "flagged"
        f.body = o.message
        # Re-read the switch: staff may have changed it while the agent was thinking.
        mode = s.scalar(select(Tenant.followup_mode).where(Tenant.tenant_id == tenant.tenant_id))
        if mode != "auto":
            f.status = "pending_approval"
            return "drafted"
    try:
        approve(deps, notifier, cfg, tenant.tenant_id, followup_id, "agent", None, now)
    except FollowupError as e:
        log.info("auto follow-up not sent: %s", e.code)
        return "held"
    return "sent"


# ------------------------------------------------------------------ sending, and staff decisions
def approve(
    deps: Deps,
    notifier: Notifier,
    cfg: Settings,
    tenant_id: str,
    followup_id: int,
    decided_by: str,
    edited_body: str | None,
    now: datetime,
) -> FollowUp:
    """Send a drafted follow-up (staff approval, or the agent itself in automatic mode)."""
    with deps.session_factory() as s, s.begin():
        f = s.scalars(
            select(FollowUp)
            .where(FollowUp.tenant_id == tenant_id, FollowUp.id == followup_id)
            .with_for_update()
        ).first()
        if f is None:
            raise FollowupError(404, "not_found", "Follow-up not found.")
        if f.status not in ("pending_approval", "drafting") or not f.body:
            raise FollowupError(409, "not_pending", "This follow-up is not waiting to be sent.")
        lead = s.scalars(
            select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == f.lead_id)
        ).one()
        body = (edited_body if edited_body is not None else f.body).strip()
        if not body or len(body) > cfg.followup_max_chars:
            raise FollowupError(
                422, "bad_text", f"The message must be 1 to {cfg.followup_max_chars} characters."
            )
        problem = None
        if (lead.facts or {}).get(NO_FOLLOWUPS):
            f.status, f.reason = "dismissed", "buyer asked us to stop"
            problem = FollowupError(409, "stopped", "The buyer asked us not to contact them.")
        elif lead.outcome in ("bought", "lost"):
            f.status, f.reason = "dismissed", f"the lead is {lead.outcome}"
            problem = FollowupError(409, "closed", "This lead has already been closed.")
        elif not followups_ok(s, lead, cfg):
            f.status, f.reason = (
                "dismissed",
                "no agreement to follow-ups, or a deletion was requested",
            )
            problem = FollowupError(409, "no_consent", "This buyer has not agreed to follow-ups.")
        elif s.scalar(
            select(func.count()).where(
                Message.tenant_id == tenant_id,
                Message.thread_id == lead.thread_id,
                Message.role == "buyer",
                Message.created_at > f.created_at,
            )
        ):
            f.status, f.reason = "dismissed", "the buyer wrote again before this was sent"
            problem = FollowupError(409, "buyer_replied", "The buyer has written since.")
        else:
            company = s.get(Tenant, tenant_id).name
            add_message(s, tenant_id, lead.thread_id, "agent", body, lead.lang, {"followup": f.id})
            f.status, f.body, f.decided_by = "sent", body, decided_by
            f.decided_at = f.sent_at = now
            email, lang, fid = lead.email, lead.lang, f.id
    if problem:  # raised after the transaction closes, so the "dismissed" above is kept
        raise problem
    emailed = _email(notifier, cfg, company, tenant_id, email, lang, body)
    if emailed:
        with deps.session_factory() as s, s.begin():
            s.execute(
                update(FollowUp)
                .where(FollowUp.tenant_id == tenant_id, FollowUp.id == fid)
                .values(emailed=True)
            )
    with deps.session_factory() as s:
        return s.get(FollowUp, fid)


def _email(notifier, cfg, company, tenant_id, to, lang, body) -> bool:
    if not (notifier.enabled and to and "@" in to):
        return False
    link = f"{cfg.dashboard_url.rstrip('/')}/c/{tenant_id}"
    footer = templates.render("followup_footer", lang, company=company, link=link)
    subject = templates.render("followup_subject", lang, company=company)
    return notifier.send(to, subject, f"{body}\n\n{footer}", tenant_id=tenant_id)


def settle_decision(
    deps: Deps, tenant_id: str, followup_id: int, status: str, staff_id: str, now: datetime
) -> None:
    """Reject a draft, or dismiss a flag."""
    allowed = {"rejected": ("pending_approval",), "dismissed": ("flagged", "pending_approval")}
    with deps.session_factory() as s, s.begin():
        f = s.scalars(
            select(FollowUp)
            .where(FollowUp.tenant_id == tenant_id, FollowUp.id == followup_id)
            .with_for_update()
        ).first()
        if f is None:
            raise FollowupError(404, "not_found", "Follow-up not found.")
        if f.status not in allowed[status]:
            raise FollowupError(409, "not_pending", "Nothing to decide on this one.")
        f.status, f.decided_by, f.decided_at = status, staff_id, now
