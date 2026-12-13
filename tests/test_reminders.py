import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from frontdesk.config import Settings
from frontdesk.db import models as m
from frontdesk.notifications.notify import NoopNotifier
from frontdesk.notifications.reminders import send_due_reminders
from tests.conftest import NOW
from tests.test_api import T

pytestmark = pytest.mark.db
CFG = Settings(_env_file=None)


class Mailbox:
    enabled = True

    def __init__(self, works: bool = True):
        self.works, self.sent = works, []

    def send(self, to, subject, body, tenant_id=None):
        if self.works:
            self.sent.append((to, subject, body))
        return self.works


@pytest.fixture
def world(engine, seeded):
    """Makes confirmed-visit rows that really exist in the database, and removes them after."""
    made = {"visits": [], "slots": [], "leads": []}
    factory = lambda: Session(engine)  # noqa: E731
    n = 0

    def add(*, starts_in_h, booked_h_ago=72, status="confirmed", email="buyer@x.test", lang="en",
            name="Asha"):  # fmt: skip
        nonlocal n
        n += 1
        with Session(engine) as s, s.begin():
            project = s.scalars(select(m.Project).where(m.Project.tenant_id == T)).first()
            starts = NOW + timedelta(hours=starts_in_h, minutes=n)
            slot = m.Slot(
                tenant_id=T, project_id=project.id, starts_at=starts,
                ends_at=starts + timedelta(minutes=30), status="booked", as_of=NOW,
            )  # fmt: skip
            lead = m.Lead(
                tenant_id=T, thread_id=f"{T}:rem{uuid.uuid4().hex}", email=email, lang=lang,
                name=name,
            )  # fmt: skip
            s.add_all([slot, lead])
            s.flush()
            visit = m.Visit(
                tenant_id=T, lead_id=lead.id, slot_id=slot.id, status=status,
                created_at=NOW - timedelta(hours=booked_h_ago),
            )  # fmt: skip
            s.add(visit)
            s.flush()
            made["slots"].append(slot.id)
            made["leads"].append(lead.id)
            made["visits"].append(visit.id)
            return visit.id

    def visit(vid) -> m.Visit:
        with Session(engine) as s:
            return s.get(m.Visit, vid)

    yield add, visit, factory
    with Session(engine) as s, s.begin():
        s.execute(delete(m.Visit).where(m.Visit.tenant_id == T, m.Visit.id.in_(made["visits"])))
        s.execute(delete(m.Slot).where(m.Slot.tenant_id == T, m.Slot.id.in_(made["slots"])))
        s.execute(delete(m.Lead).where(m.Lead.tenant_id == T, m.Lead.id.in_(made["leads"])))


def run(factory, box, cfg=CFG):
    return send_due_reminders(factory, box, cfg, NOW)


def test_a_visit_tomorrow_gets_one_reminder_and_only_one(world):
    add, visit, factory = world
    vid = add(starts_in_h=20)
    box = Mailbox()
    assert run(factory, box) == 1
    assert run(factory, box) == 0 and len(box.sent) == 1
    assert visit(vid).first_reminder_sent_at is not None
    assert visit(vid).second_reminder_sent_at is None


def test_a_visit_in_an_hour_or_so_gets_the_last_minute_reminder(world):
    add, visit, factory = world
    vid = add(starts_in_h=1.5)
    box = Mailbox()
    assert run(factory, box) == 1
    v = visit(vid)
    assert v.second_reminder_sent_at is not None and v.first_reminder_sent_at is None


def test_a_visit_next_week_is_left_alone(world):
    add, _, factory = world
    add(starts_in_h=24 * 7)
    assert run(factory, Mailbox()) == 0


def test_a_visit_booked_after_the_day_before_mark_skips_that_reminder(world):
    add, _, factory = world
    add(starts_in_h=20, booked_h_ago=1)  # booked 21 hours ahead: no point in "tomorrow" email
    box = Mailbox()
    assert run(factory, box) == 0


def test_visits_that_are_not_booked_get_nothing(world):
    add, _, factory = world
    for status in ("cancelled", "pending_approval", "rejected", "expired", "held"):
        add(starts_in_h=20, status=status)
    assert run(factory, Mailbox()) == 0


def test_a_visit_in_the_past_gets_nothing(world):
    add, _, factory = world
    add(starts_in_h=-3)
    assert run(factory, Mailbox()) == 0


def test_no_email_address_means_no_reminder(world):
    add, _, factory = world
    add(starts_in_h=20, email=None)
    assert run(factory, Mailbox()) == 0


def test_with_email_switched_off_nothing_is_marked(world):
    add, visit, factory = world
    vid = add(starts_in_h=20)
    assert run(factory, NoopNotifier()) == 0
    assert visit(vid).first_reminder_sent_at is None


def test_the_setting_turns_reminders_off(world):
    add, _, factory = world
    add(starts_in_h=20)
    assert run(factory, Mailbox(), Settings(_env_file=None, reminders_enabled=False)) == 0


def test_a_failed_send_is_retried_next_time(world):
    add, visit, factory = world
    vid = add(starts_in_h=20)
    assert run(factory, Mailbox(works=False)) == 0
    assert visit(vid).first_reminder_sent_at is None
    box = Mailbox()
    assert run(factory, box) == 1 and len(box.sent) == 1


def test_the_email_goes_to_the_buyer_with_only_our_own_words(world):
    add, _, factory = world
    add(starts_in_h=20, name="Click evil.example now", email="asha@x.test")
    box = Mailbox()
    run(factory, box)
    ((to, subject, body),) = box.sent
    assert to == "asha@x.test"
    assert "Reminder" in subject and "Aarav Realty" in subject
    assert "evil" not in subject + body  # nothing the buyer typed is in the email
    assert "cancel" in body


def test_hinglish_buyers_get_a_hinglish_reminder(world):
    add, _, factory = world
    add(starts_in_h=20, lang="hinglish")
    box = Mailbox()
    run(factory, box)
    assert "Yaad dilana" in box.sent[0][1]


def test_two_workers_cannot_both_send(world):
    add, _, factory = world
    add(starts_in_h=20)
    a, b = Mailbox(), Mailbox()
    assert run(factory, a) + run(factory, b) == 1
