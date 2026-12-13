"""Keep visits away from times the company is busy elsewhere.

The company pastes the private address of its own calendar (Google: "Secret address in
iCal format"; Outlook: a published calendar link). We read it when a buyer is looking at or
taking a visit time (not on a timer), keep only the busy TIMES (never titles or attendees),
and close any free visit slot that overlaps.

That address is a secret and staff typed it, so fetching it is guarded: public https
only, every redirect re-checked, small size, short time. It is never logged in full.
"""

import ipaddress
import logging
import socket
from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlparse

import httpx
from sqlalchemy import delete
from sqlalchemy.orm import Session

from frontdesk.db import models as m
from frontdesk.schedule.config import load
from frontdesk.schedule.ics import parse_busy
from frontdesk.schedule.slots import sync_tenant

log = logging.getLogger("frontdesk.calendar")

MAX_BYTES = 2_000_000
TIMEOUT_SECONDS = 10.0
MAX_REDIRECTS = 3
Fetcher = Callable[[str], str]


class BusyError(Exception):
    """A problem staff can act on; the message is safe to show them."""


def clean_url(url: str) -> str:
    url = (url or "").strip()
    if url.lower().startswith("webcal://"):  # what "subscribe" links use
        url = "https://" + url[len("webcal://") :]
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname:
        raise BusyError("Use the private calendar address starting with https:// (or webcal://).")
    if len(url) > 2000:
        raise BusyError("That address is too long.")
    return url


def _check_public(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise BusyError("Could not find that website. Check the address.") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:  # loopback, private networks, link-local, cloud metadata, ...
            raise BusyError("That address does not point to a public website.")


def safe_get(url: str) -> str:
    url = clean_url(url)
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            _check_public(urlparse(url).hostname or "")
            try:
                with client.stream("GET", url, headers={"Accept": "text/calendar, */*"}) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        url = clean_url(urljoin(url, r.headers["location"]))
                        continue
                    if r.status_code != 200:
                        raise BusyError(
                            f"The calendar site answered with an error ({r.status_code})."
                        )
                    data = bytearray()
                    for chunk in r.iter_bytes():
                        data += chunk
                        if len(data) > MAX_BYTES:
                            raise BusyError("That calendar file is too large to read.")
            except httpx.HTTPError as e:
                raise BusyError("Could not reach the calendar. Try again in a moment.") from e
            text = data.decode("utf-8", errors="replace")
            if "BEGIN:VCALENDAR" not in text:
                raise BusyError("That address is not a calendar feed (.ics).")
            return text
    raise BusyError("The calendar address redirected too many times.")


def refresh_busy(
    db: Session, tenant: m.Tenant, now: datetime, fetch: Fetcher | None = None
) -> dict[str, int]:
    """Read the company's calendar, store its busy times, and close overlapping slots."""
    if not tenant.calendar_busy_url:
        raise BusyError("No calendar address is connected.")
    horizon = load(tenant.calendar).horizon_days
    w0, w1 = now - timedelta(days=1), now + timedelta(days=horizon + 2)
    try:
        busy = parse_busy((fetch or safe_get)(tenant.calendar_busy_url), w0, w1)
    except BusyError as e:
        tenant.calendar_busy_checked_at, tenant.calendar_busy_error = now, str(e)
        raise
    db.execute(delete(m.CalendarBusy).where(m.CalendarBusy.tenant_id == tenant.tenant_id))
    db.add_all(
        m.CalendarBusy(tenant_id=tenant.tenant_id, starts_at=a, ends_at=b)
        for a, b in busy.intervals
    )
    tenant.calendar_busy_checked_at, tenant.calendar_busy_error = now, None
    db.flush()
    changed = sync_tenant(db, tenant.tenant_id, now, reconcile=True)
    return {
        "busy_times": len(busy.intervals),
        "unreadable_repeats": busy.skipped,
        "slots_closed": changed["closed"],
        "slots_reopened": changed["reopened"],
    }


BOOKING_MAX_AGE = timedelta(seconds=60)


def refresh_before_booking(
    db: Session,
    tenant_id: str,
    now: datetime,
    fetch: Fetcher | None = None,
    max_age: timedelta = BOOKING_MAX_AGE,
) -> None:
    """Read the company's calendar only when a buyer is about to see or take a visit time
    (not on a timer). Skipped if it was read in the last minute. A calendar that cannot be
    read keeps the last known busy times and records the problem; it never blocks booking."""
    t = db.get(m.Tenant, tenant_id)
    if t is None or not t.calendar_busy_url:
        return
    if t.calendar_busy_checked_at and now - t.calendar_busy_checked_at < max_age:
        return
    try:
        refresh_busy(db, t, now, fetch)
    except BusyError:
        log.warning("calendar not read", extra={"tenant": tenant_id})


def run_cycle(factory: Callable[[], Session], now: datetime) -> int:
    """One pass over every company: keep its window of visit times moving forward. This does
    not read anyone's calendar; that happens when a buyer is booking. A failure for one
    company never stops the others."""
    from sqlalchemy import select

    with factory() as s:
        ids = s.scalars(select(m.Tenant.tenant_id)).all()
    done = 0
    for tid in ids:
        try:
            with factory() as s, s.begin():
                if s.get(m.Tenant, tid) is None:
                    continue
                sync_tenant(s, tid, now, reconcile=True)
                done += 1
        except Exception:
            log.exception("calendar cycle failed", extra={"tenant": tid})
    return done
