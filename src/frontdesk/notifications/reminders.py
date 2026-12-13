"""Remind buyers of a booked site visit by email, ahead of time, to cut no-shows.

A fixed timer rule, not a model decision: a confirmed visit gets one email about a day
before and one a couple of hours before. The wording is a fixed template (prompts/
replies.json) filled only with the company name, project name and time from our own
tables, so nothing a buyer typed can end up in an email sent to an address they gave.

Each reminder is claimed in the database before it is sent (one UPDATE that only one
worker can win), so several servers, or a restart, never send the same reminder twice.
A visit booked after a reminder time has already passed does not get that reminder.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db.models import Lead, Project, Slot, Tenant, Visit
from frontdesk.engine import templates
from frontdesk.notifications.notify import Notifier

log = logging.getLogger("frontdesk.notifications.reminders")


def send_due_reminders(
    factory: Callable[[], Session], notifier: Notifier, cfg: Settings, now: datetime
) -> int:
    """Send every reminder that is due. Returns how many emails went out."""
    if not (notifier.enabled and cfg.reminders_enabled):
        return 0
    first, second = cfg.reminder_first_hours, cfg.reminder_second_hours
    # (column, hours before, earliest the visit may still be away so the stages never overlap)
    stages = [
        (Visit.first_reminder_sent_at, first, timedelta(hours=second)),
        (Visit.second_reminder_sent_at, second, timedelta(0)),
    ]
    sent = 0
    for column, hours, not_closer_than in stages:
        with factory() as s:
            due = s.execute(
                select(Visit.tenant_id, Visit.id)
                .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
                .where(
                    Visit.status == "confirmed",
                    column.is_(None),
                    Slot.starts_at > now + not_closer_than,
                    Slot.starts_at <= now + timedelta(hours=hours),
                    # booked far enough ahead that this reminder adds something
                    Visit.created_at <= Slot.starts_at - timedelta(hours=hours),
                )
                .order_by(Slot.starts_at)
                .limit(200)
            ).all()
        for tenant_id, visit_id in due:
            sent += _remind(factory, notifier, column, tenant_id, visit_id, now)
    return sent


def _remind(factory, notifier: Notifier, column, tenant_id: str, visit_id: int, now) -> int:
    with factory() as s, s.begin():
        # Only one worker gets a row back, so only one sends.
        claimed = s.execute(
            update(Visit)
            .where(
                Visit.tenant_id == tenant_id,
                Visit.id == visit_id,
                Visit.status == "confirmed",  # cancelled since we looked: do not remind
                column.is_(None),
            )
            .values({column.key: now})
            .returning(Visit.id)
        ).first()
        if claimed is None:
            return 0
        row = s.execute(
            select(Lead.email, Lead.lang, Slot.starts_at, Project.name, Tenant.name)
            .select_from(Visit)
            .join(Lead, (Lead.tenant_id == Visit.tenant_id) & (Lead.id == Visit.lead_id))
            .join(Slot, (Slot.tenant_id == Visit.tenant_id) & (Slot.id == Visit.slot_id))
            .join(Project, (Project.tenant_id == Slot.tenant_id) & (Project.id == Slot.project_id))
            .join(Tenant, Tenant.tenant_id == Visit.tenant_id)
            .where(Visit.tenant_id == tenant_id, Visit.id == visit_id)
        ).one()
    email, lang, starts_at, project, company = row
    if not email or "@" not in email:
        return 0  # nothing to send to; stays marked so we do not look again
    fields = {"company": company, "project": project, "when": templates.when(starts_at)}
    ok = notifier.send(
        email,
        templates.render("reminder_subject", lang, **fields),
        templates.render("reminder_body", lang, **fields),
        tenant_id=tenant_id,
    )
    if not ok:
        # Give it back so the next check tries again (the visit time bounds the retries).
        with factory() as s, s.begin():
            s.execute(
                update(Visit)
                .where(Visit.tenant_id == tenant_id, Visit.id == visit_id)
                .values({column.key: None})
            )
        log.warning("reminder not sent for visit %s, will retry", visit_id)
        return 0
    return 1
