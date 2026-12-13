import socket
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from frontdesk.api.app import create_app
from frontdesk.common.timeutil import IST
from frontdesk.config import Settings, get_settings
from frontdesk.db import models as m
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.service import Engine
from frontdesk.importer.inventory import add_visit_slots
from frontdesk.observability import RecordingTracer
from frontdesk.schedule import busy as busy_mod
from frontdesk.schedule.busy import BusyError, clean_url, run_cycle, safe_get
from frontdesk.schedule.config import Schedule, load
from frontdesk.schedule.ics import VisitEvent, build_feed, parse_busy
from frontdesk.schedule.slots import sync_tenant, wanted_starts
from frontdesk.tools.visits import find_slots
from tests.conftest import NOW
from tests.test_api import OTHER, T, staff_h

W0, W1 = NOW - timedelta(days=1), NOW + timedelta(days=30)


# ===================================================================== settings
def test_default_schedule_is_the_original_three_times_every_day():
    s = load(None)
    assert s.slot_minutes == 45 and s.horizon_days == 14 and not s.same_day
    assert all(s.week[d] == ["11:00", "14:00", "16:30"] for d in s.week) and len(s.week) == 7
    starts = wanted_starts(s, NOW)
    assert len(starts) == 14 * 3
    assert starts[0] == datetime(2026, 12, 10, 11, 0, tzinfo=IST)  # tomorrow, not today


def test_a_company_can_offer_many_times_on_chosen_days():
    s = Schedule(
        week={"mon": ["10:00", "11:00", "12:00", "15:00", "16:00", "17:00"], "sat": ["10:00"]},
        slot_minutes=60,
    )
    assert s.week["tue"] == []  # a day left out is closed
    assert s.times_on(date(2026, 12, 14)) == ["10:00", "11:00", "12:00", "15:00", "16:00", "17:00"]
    assert s.times_on(date(2026, 12, 15)) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"week": {"mon": ["10:00", "10:30"]}, "slot_minutes": 45},  # overlap
        {"week": {"mon": ["23:30"]}, "slot_minutes": 45},  # runs past midnight
        {"week": {"mon": ["25:00"]}},
        {"week": {"mon": ["9am"]}},
        {"week": {"funday": ["10:00"]}},
        {"slot_minutes": 5},
        {"horizon_days": 400},
        {"week": {"mon": [f"{h:02d}:00" for h in range(0, 24)] + ["23:30"]}},
    ],
)
def test_bad_schedules_are_refused(bad):
    with pytest.raises(ValueError):
        Schedule.model_validate(bad)


def test_unreadable_stored_schedule_falls_back_to_default():
    assert load({"slot_minutes": "soon"}).slot_minutes == 45


def test_closed_dates_and_same_day_rules():
    s = Schedule(closed_dates=[date(2026, 12, 11)])
    assert datetime(2026, 12, 11, 11, 0, tzinfo=IST) not in wanted_starts(s, NOW)
    today = Schedule(same_day=True, min_notice_hours=2)  # now is 11:30 IST
    got = [x for x in wanted_starts(today, NOW) if x.date() == date(2026, 12, 9)]
    assert [x.strftime("%H:%M") for x in got] == ["14:00", "16:30"]


# ====================================================================== slots
@pytest.fixture
def tenant(db):
    return db.get(m.Tenant, T)


def free_times(db, tenant_id=T):
    return {
        s.starts_at.astimezone(IST)
        for s in db.scalars(
            select(m.Slot).where(
                m.Slot.tenant_id == tenant_id, m.Slot.status == "free", m.Slot.starts_at > NOW
            )
        )
    }


@pytest.mark.db
def test_saving_a_new_schedule_opens_and_closes_slots(db, tenant):
    tenant.calendar = Schedule(
        week={"mon": ["10:00", "12:00"], "wed": ["10:00", "12:00"]}, slot_minutes=60
    ).as_json()
    done = sync_tenant(db, T, NOW, reconcile=True)
    assert done["opened"] > 0 and done["closed"] > 0
    got = free_times(db)
    assert got and all(
        t.strftime("%a %H:%M") in {f"{d} {h}" for d in ("Mon", "Wed") for h in ("10:00", "12:00")}
        for t in got
    )
    slot = db.scalars(
        select(m.Slot).where(
            m.Slot.tenant_id == T, m.Slot.starts_at == datetime(2026, 12, 14, 10, 0, tzinfo=IST)
        )
    ).first()
    assert (slot.ends_at - slot.starts_at) == timedelta(minutes=60)
    # old 11:00 slots that were free are closed, not deleted
    closed = db.scalars(
        select(m.Slot).where(
            m.Slot.tenant_id == T,
            m.Slot.status == "blocked",
            m.Slot.starts_at == datetime(2026, 12, 11, 11, 0, tzinfo=IST),
        )
    ).all()
    assert closed


@pytest.mark.db
def test_a_held_or_booked_slot_is_never_touched(db, tenant):
    held = db.scalars(
        select(m.Slot).where(
            m.Slot.tenant_id == T, m.Slot.starts_at == datetime(2026, 12, 10, 11, 0, tzinfo=IST)
        )
    ).first()
    booked = db.scalars(
        select(m.Slot).where(
            m.Slot.tenant_id == T,
            m.Slot.starts_at == datetime(2026, 12, 10, 14, 0, tzinfo=IST),
            m.Slot.project_id == held.project_id,
        )
    ).first()
    held.status, booked.status = "held", "booked"
    db.flush()
    tenant.calendar = Schedule(week={"sun": ["09:00"]}).as_json()  # nothing else offered
    sync_tenant(db, T, NOW, reconcile=True)
    db.refresh(held)
    db.refresh(booked)
    assert (held.status, booked.status) == ("held", "booked")


@pytest.mark.db
def test_busy_time_closes_a_slot_and_freeing_it_reopens(db):
    start = datetime(2026, 12, 10, 11, 0, tzinfo=IST)
    ids = db.scalars(
        select(m.Slot.id).where(
            m.Slot.tenant_id == T, m.Slot.starts_at == start, m.Slot.status == "free"
        )
    ).all()
    assert ids  # at least one project has it free
    db.add(
        m.CalendarBusy(
            tenant_id=T, starts_at=start + timedelta(minutes=30), ends_at=start + timedelta(hours=2)
        )
    )
    db.flush()
    sync_tenant(db, T, NOW, reconcile=True)
    states = {s.status for s in db.scalars(select(m.Slot).where(m.Slot.id.in_(ids)))}
    assert states == {"blocked"}
    db.query(m.CalendarBusy).filter_by(tenant_id=T).delete()
    sync_tenant(db, T, NOW, reconcile=True)
    states = {s.status for s in db.scalars(select(m.Slot).where(m.Slot.id.in_(ids)))}
    assert states == {"free"}


@pytest.mark.db
def test_find_slots_never_offers_a_closed_time(db, tenant):
    tenant.calendar = Schedule(week={"mon": ["10:00"]}).as_json()
    sync_tenant(db, T, NOW, reconcile=True)
    pid = db.scalar(select(m.Project.id).where(m.Project.tenant_id == T).order_by(m.Project.id))
    res = find_slots(db, T, project_id=pid, days=14, limit=12, now=NOW)
    assert res.ok and res.data.slots
    assert all(
        s.starts_at.astimezone(IST).strftime("%a %H:%M") == "Mon 10:00" for s in res.data.slots
    )


@pytest.mark.db
def test_topping_up_adds_missing_times_and_changes_nothing_else(db, tenant):
    pid = db.scalar(select(m.Project.id).where(m.Project.tenant_id == T).order_by(m.Project.id))
    assert add_visit_slots(db, T, pid, NOW) == 0  # already there
    later = NOW + timedelta(days=3)
    assert add_visit_slots(db, T, pid, later) > 0
    assert add_visit_slots(db, T, pid, later) == 0  # nothing is added twice


@pytest.mark.db
def test_one_company_cannot_change_another_companys_times(db):
    before = free_times(db, OTHER)
    db.get(m.Tenant, T).calendar = Schedule(week={"mon": ["10:00"]}).as_json()
    sync_tenant(db, T, NOW, reconcile=True)
    assert free_times(db, OTHER) == before


# ================================================================== reading .ics
def cal(*events: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        + "".join(f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT\r\n" for e in events)
        + "END:VCALENDAR\r\n"
    )


def times(text, w0=W0, w1=W1):
    b = parse_busy(text, w0, w1)
    return [
        (a.astimezone(IST).strftime("%d %H:%M"), z.astimezone(IST).strftime("%d %H:%M"))
        for a, z in b.intervals
    ], b.skipped


def test_reads_utc_zoned_floating_and_duration_events():
    out, _ = times(
        cal(
            "DTSTART:20261210T053000Z\r\nDTEND:20261210T063000Z",  # 11:00-12:00 IST
            "DTSTART;TZID=America/New_York:20261210T090000\r\nDTEND;TZID=America/New_York:20261210T100000",  # 19:30 IST
            "DTSTART:20261211T100000\r\nDURATION:PT90M",  # floating: read as IST
            "DTSTART;TZID=India Standard Time:20261212T150000\r\nDTEND;TZID=India Standard Time:20261212T160000",
        )
    )
    assert out == [
        ("10 11:00", "10 12:00"),
        ("10 19:30", "10 20:30"),
        ("11 10:00", "11 11:30"),
        ("12 15:00", "12 16:00"),
    ]


def test_all_day_events_close_the_whole_day_and_free_or_cancelled_ones_do_not():
    out, _ = times(
        cal(
            "DTSTART;VALUE=DATE:20261215\r\nDTEND;VALUE=DATE:20261216",
            "DTSTART:20261210T053000Z\r\nDTEND:20261210T063000Z\r\nSTATUS:CANCELLED",
            "DTSTART:20261210T080000Z\r\nDTEND:20261210T090000Z\r\nTRANSP:TRANSPARENT",
        )
    )
    assert out == [("15 00:00", "16 00:00")]


def test_repeating_events_weekly_daily_count_until_and_exdate():
    out, skipped = times(
        cal(
            "DTSTART:20261207T050000Z\r\nDTEND:20261207T060000Z\r\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE",
            "DTSTART:20261210T080000Z\r\nDTEND:20261210T083000Z\r\nRRULE:FREQ=DAILY;COUNT=3",
            "DTSTART:20261210T100000Z\r\nDTEND:20261210T110000Z\r\nRRULE:FREQ=DAILY;UNTIL=20261211T235959Z\r\nEXDATE:20261211T100000Z",
        ),
        W0,
        NOW + timedelta(days=9),
    )
    days = [a[:2] for a, _ in out]
    assert skipped == 0
    assert (
        "14" in days and "09" in days and "16" in days
    )  # weekly Mon+Wed ... 09 Wed, 14 Mon, 16 Wed
    assert (
        days.count("10") == 2 and days.count("11") == 1
    )  # the daily-3 run; until-event minus its EXDATE on 11


def test_a_repeat_rule_we_cannot_read_is_reported_not_guessed():
    out, skipped = times(
        cal("DTSTART:20261210T053000Z\r\nDTEND:20261210T063000Z\r\nRRULE:FREQ=MONTHLY;BYDAY=2TU")
    )
    assert skipped == 1 and len(out) == 1  # only the first one is used


def test_garbage_and_folded_lines_do_not_crash():
    text = cal(
        "DTSTART:notadate\r\nDTEND:20261210T063000Z",
        "SUMMARY:x\r\n y\r\nDTSTART:20261210T053000Z\r\nDTEND:20261210T063000Z",
    )
    assert len(times(text)[0]) == 1
    assert times("not a calendar")[0] == []


# ==================================================================== the feed
def test_feed_has_times_and_first_names_but_no_phone_or_email():
    ev = [
        VisitEvent(
            7,
            NOW + timedelta(days=1),
            NOW + timedelta(days=1, minutes=45),
            "Aarav Skyline, Pune; Tower A",
            "Priya",
            True,
            "https://app/staff/visits",
        )
    ]
    feed = build_feed(ev, "Aarav Realty site visits", NOW)
    assert (
        feed.startswith("BEGIN:VCALENDAR")
        and "UID:visit-7@realtydesk" in feed
        and "STATUS:CONFIRMED" in feed
    )
    assert "Priya" in feed and "\\," in feed and "\\;" in feed  # commas and semicolons escaped
    assert "PHONE" not in feed.upper() and "@" not in feed.replace("@realtydesk", "")
    assert all(len(line.encode()) <= 75 for line in feed.split("\r\n"))
    assert "STATUS:TENTATIVE" in build_feed([VisitEvent(8, NOW, NOW, "P", "A", False)], "c", NOW)


def test_the_feed_can_be_read_back_by_our_own_reader():
    ev = [
        VisitEvent(
            1,
            datetime(2026, 12, 10, 5, 30, tzinfo=UTC),
            datetime(2026, 12, 10, 6, 15, tzinfo=UTC),
            "P",
            "A",
            True,
        )
    ]
    assert times(build_feed(ev, "c", NOW))[0] == [("10 11:00", "10 11:45")]


# ======================================================== fetching a calendar safely
def test_only_public_https_addresses_are_accepted(monkeypatch):
    assert clean_url("webcal://calendar.example.com/a.ics") == "https://calendar.example.com/a.ics"
    for bad in (
        "http://calendar.example.com/a.ics",
        "ftp://x/y",
        "file:///etc/passwd",
        "",
        "https://",
    ):
        with pytest.raises(BusyError):
            clean_url(bad)
    fake = {
        "internal.example": "10.0.0.5",
        "metadata.example": "169.254.169.254",
        "loop.example": "127.0.0.1",
        "good.example": "93.184.216.34",
    }
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, *a, **k: [(2, 1, 6, "", (fake[host], 443))]
    )
    for host in ("internal.example", "metadata.example", "loop.example"):
        with pytest.raises(BusyError, match="public"):
            safe_get(f"https://{host}/a.ics")


def test_redirects_are_rechecked_and_limited(monkeypatch):
    fake = {"good.example": "93.184.216.34", "internal.example": "10.0.0.5"}
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, *a, **k: [(2, 1, 6, "", (fake[host], 443))]
    )
    real = httpx.Client

    def handler(request):
        if request.url.host == "good.example" and request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://internal.example/secret"})
        if request.url.path == "/loop":
            return httpx.Response(302, headers={"location": "https://good.example/loop"})
        if request.url.path == "/big":
            return httpx.Response(200, content=b"BEGIN:VCALENDAR" + b"x" * 3_000_000)
        if request.url.path == "/html":
            return httpx.Response(200, text="<html>sign in</html>")
        return httpx.Response(200, text="BEGIN:VCALENDAR\r\nEND:VCALENDAR")

    monkeypatch.setattr(
        busy_mod.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    with pytest.raises(BusyError, match="public"):
        safe_get("https://good.example/start")
    with pytest.raises(BusyError, match="redirected"):
        safe_get("https://good.example/loop")
    with pytest.raises(BusyError, match="too large"):
        safe_get("https://good.example/big")
    with pytest.raises(BusyError, match="not a calendar"):
        safe_get("https://good.example/html")
    assert "VCALENDAR" in safe_get("https://good.example/ok")


# ==================================================================== the API
ICS_BUSY = cal("DTSTART:20261210T053000Z\r\nDTEND:20261210T063000Z\r\nSUMMARY:private meeting")


@pytest.fixture
def client(engine, seeded):
    saver = make_checkpointer(get_settings().test_database_url, max_size=2)
    d = Deps(lambda: Session(engine), FakeLLM(), lambda: NOW, tracer=RecordingTracer())
    yield TestClient(create_app(Engine(d, saver), Settings(_env_file=None)))
    close_checkpointer(saver)
    with Session(engine) as s, s.begin():  # leave the shared test database as we found it
        for t in (T, OTHER):
            s.execute(
                update(m.Tenant)
                .where(m.Tenant.tenant_id == t)
                .values(
                    calendar={},
                    calendar_feed_token=None,
                    calendar_busy_url=None,
                    calendar_busy_error=None,
                    calendar_busy_checked_at=None,
                )
            )
        s.query(m.CalendarBusy).delete()
        used = select(m.Visit.slot_id).where(m.Visit.tenant_id == m.Slot.tenant_id)
        for slot in s.scalars(select(m.Slot)):
            local = slot.starts_at.astimezone(IST).strftime("%H:%M")
            if local not in ("11:00", "14:00", "16:30") and slot.id not in set(s.scalars(used)):
                s.delete(slot)
        s.flush()
        s.execute(update(m.Slot).where(m.Slot.status == "blocked").values(status="free"))


def test_staff_see_and_save_their_schedule(client):
    got = client.get("/v1/staff/calendar", headers=staff_h()).json()
    assert (
        got["schedule"]["week"]["mon"] == ["11:00", "14:00", "16:30"] and got["feed_path"] is None
    )
    body = {
        **got["schedule"],
        "week": {"mon": ["10:00", "11:00", "12:00", "15:00", "16:00"], "tue": ["10:00"]},
        "slot_minutes": 60,
    }
    saved = client.post("/v1/staff/calendar", json=body, headers=staff_h()).json()
    assert saved["schedule"]["week"]["mon"] == ["10:00", "11:00", "12:00", "15:00", "16:00"]
    assert saved["schedule"]["week"]["wed"] == [] and saved["changed"]["closed"] > 0
    assert saved["slots_ahead"]["open"] > 0 and saved["slots_ahead"]["closed"] > 0
    # the other company is unchanged
    other = client.get("/v1/staff/calendar", headers=staff_h(OTHER)).json()
    assert other["schedule"]["week"]["wed"] == ["11:00", "14:00", "16:30"]


def test_a_bad_schedule_gets_a_plain_message(client):
    r = client.post(
        "/v1/staff/calendar",
        json={"week": {"mon": ["10:00", "10:30"]}, "slot_minutes": 45},
        headers=staff_h(),
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_schedule"
    assert "overlap" in r.json()["error"]["message"]
    r = client.post("/v1/staff/calendar", json={"week": {"mon": ["noon"]}}, headers=staff_h())
    assert r.status_code == 422 and "10:30" in r.json()["error"]["message"]


def test_calendar_needs_a_staff_login(client):
    assert client.get("/v1/staff/calendar").status_code == 401
    assert client.post("/v1/staff/calendar", json={}).status_code == 401
    assert client.post("/v1/staff/calendar/busy-url", json={"url": "https://x"}).status_code == 401


def test_feed_address_works_without_login_and_rotates(client):
    first = client.post("/v1/staff/calendar/feed-link", headers=staff_h()).json()["feed_path"]
    r = client.get(first)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert (
        "BEGIN:VCALENDAR" in r.text
        and "BEGIN:VEVENT" in r.text
        and r.headers["cache-control"] == "no-store"
    )
    second = client.post("/v1/staff/calendar/feed-link", headers=staff_h()).json()["feed_path"]
    assert (
        second != first
        and client.get(first).status_code == 404
        and client.get(second).status_code == 200
    )


def test_feed_is_private_to_its_company_and_hides_contact_details(client, engine):
    path = client.post("/v1/staff/calendar/feed-link", headers=staff_h()).json()["feed_path"]
    token = path.split("/")[-1]
    assert client.get(f"/v1/calendar/{OTHER}/{token}").status_code == 404  # not another company's
    assert client.get(f"/v1/calendar/{T}/wrong.ics").status_code == 404
    assert client.get(f"/v1/calendar/nobody/{token}").status_code == 404
    body = client.get(path).text
    with Session(engine) as s:
        for lead in s.scalars(select(m.Lead).where(m.Lead.tenant_id == T)):
            assert not lead.phone or lead.phone not in body
            assert not lead.email or lead.email not in body


def test_connecting_a_calendar_closes_busy_times_and_disconnecting_reopens(client, monkeypatch):
    monkeypatch.setattr(busy_mod, "safe_get", lambda url: ICS_BUSY)
    r = client.post(
        "/v1/staff/calendar/busy-url",
        json={"url": "webcal://cal.example.com/private.ics"},
        headers=staff_h(),
    )
    assert r.status_code == 200
    out = r.json()
    assert out["result"]["busy_times"] == 1 and out["result"]["slots_closed"] >= 1
    assert out["busy"]["connected"] and out["busy"]["error"] is None and "private" not in r.text
    again = client.post("/v1/staff/calendar/busy-refresh", headers=staff_h()).json()
    assert again["result"]["busy_times"] == 1
    off = client.post("/v1/staff/calendar/busy-url", json={"url": None}, headers=staff_h()).json()
    assert (
        not off["busy"]["connected"]
        and off["busy"]["busy_times_ahead"] == 0
        and off["slots_ahead"]["closed"] == 0
    )


def test_an_unreadable_calendar_is_not_saved_and_says_why(client, monkeypatch):
    def boom(url):
        raise BusyError("That address is not a calendar feed (.ics).")

    monkeypatch.setattr(busy_mod, "safe_get", boom)
    r = client.post(
        "/v1/staff/calendar/busy-url", json={"url": "https://cal.example.com/x"}, headers=staff_h()
    )
    assert r.status_code == 422 and "not a calendar" in r.json()["error"]["message"]
    assert not client.get("/v1/staff/calendar", headers=staff_h()).json()["busy"]["connected"]
    assert client.post("/v1/staff/calendar/busy-refresh", headers=staff_h()).status_code == 409


@pytest.mark.db
def test_the_timer_does_not_read_calendars(engine, seeded, monkeypatch):
    with Session(engine) as s, s.begin():
        s.get(m.Tenant, T).calendar_busy_url = "https://cal.example.com/x"

    def boom(url):
        raise AssertionError("the timer must not fetch a calendar")

    monkeypatch.setattr(busy_mod, "safe_get", boom)
    try:
        assert run_cycle(lambda: Session(engine), NOW) == 2  # both companies handled
    finally:
        with Session(engine) as s, s.begin():
            t = s.get(m.Tenant, T)
            t.calendar_busy_url = t.calendar_busy_error = t.calendar_busy_checked_at = None


@pytest.mark.db
def test_the_calendar_is_read_when_booking_and_a_bad_one_does_not_block(
    engine, seeded, monkeypatch
):
    calls = []

    def fake(url):
        calls.append(url)
        raise BusyError("down")

    monkeypatch.setattr(busy_mod, "safe_get", fake)
    with Session(engine) as s, s.begin():
        s.get(m.Tenant, T).calendar_busy_url = "https://cal.example.com/x"
    try:
        with Session(engine) as s, s.begin():
            busy_mod.refresh_before_booking(s, T, NOW)  # reads, fails, does not raise
        assert len(calls) == 1
        with Session(engine) as s, s.begin():
            assert s.get(m.Tenant, T).calendar_busy_error == "down"
            busy_mod.refresh_before_booking(s, T, NOW)  # read a moment ago: skipped
        assert len(calls) == 1
    finally:
        with Session(engine) as s, s.begin():
            t = s.get(m.Tenant, T)
            t.calendar_busy_url = t.calendar_busy_error = t.calendar_busy_checked_at = None
