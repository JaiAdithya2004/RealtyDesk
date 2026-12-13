"""iCalendar (.ics): write a feed of the company's visits, and read busy times from theirs.

Reading handles what real calendars send: UTC, floating and zoned times, all-day events,
durations, cancelled and "free" events, EXDATE, and the common repeat rules (daily, weekly
with chosen weekdays, monthly, yearly; INTERVAL, COUNT, UNTIL). A repeat rule beyond that
is counted in `skipped` so staff are told, instead of being guessed at.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from frontdesk.common.timeutil import IST

# Names Outlook uses that zoneinfo does not know.
WINDOWS_ZONES = {
    "India Standard Time": "Asia/Kolkata",
    "UTC": "UTC",
    "GMT Standard Time": "Europe/London",
    "Pacific Standard Time": "America/Los_Angeles",
    "Eastern Standard Time": "America/New_York",
    "Arab Standard Time": "Asia/Riyadh",
    "Arabian Standard Time": "Asia/Dubai",
    "Singapore Standard Time": "Asia/Singapore",
}
_WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
MAX_OCCURRENCES = 400  # per repeating event


# ------------------------------------------------------------------ writing the feed
def _esc(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Lines longer than 75 bytes continue on the next line, starting with a space."""
    raw, out = line.encode("utf-8"), []
    while len(raw) > 75:
        cut = 75
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:  # do not split a multi-byte character
            cut -= 1
        out.append(raw[:cut].decode("utf-8"))
        raw = b" " + raw[cut:]
    out.append(raw.decode("utf-8"))
    return "\r\n".join(out)


def _utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


@dataclass
class VisitEvent:
    visit_id: int
    starts_at: datetime
    ends_at: datetime
    project: str
    buyer_first_name: str
    confirmed: bool
    link: str = ""


def build_feed(events: list[VisitEvent], calendar_name: str, now: datetime) -> str:
    """Only what a calendar needs: the time, the project, the buyer's first name and a link
    back to the dashboard. Phone and email are never put in a calendar."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//RealtyDesk//Site visits//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_esc(calendar_name)}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT15M",
        "X-PUBLISHED-TTL:PT15M",
    ]
    for e in events:
        who = e.buyer_first_name or "buyer"
        lines += [
            "BEGIN:VEVENT",
            f"UID:visit-{e.visit_id}@realtydesk",
            f"DTSTAMP:{_utc(now)}",
            f"DTSTART:{_utc(e.starts_at)}",
            f"DTEND:{_utc(e.ends_at)}",
            f"SUMMARY:{_esc(f'Site visit: {e.project} ({who})')}",
            f"STATUS:{'CONFIRMED' if e.confirmed else 'TENTATIVE'}",
            "TRANSP:OPAQUE",
        ]
        if e.link:
            lines.append(f"DESCRIPTION:{_esc(f'Open in the dashboard: {e.link}')}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"


# ------------------------------------------------------------------ reading a calendar
@dataclass
class Busy:
    intervals: list[tuple[datetime, datetime]] = field(default_factory=list)
    skipped: int = 0  # repeating events whose rule we cannot read


def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and out:
            out[-1] += raw[1:]
        elif raw:
            out.append(raw)
    return out


def _split(line: str) -> tuple[str, dict[str, str], str]:
    head, _, value = line.partition(":")
    name, *params = head.split(";")
    return (
        name.upper(),
        {k.upper(): v.strip('"') for k, _, v in (p.partition("=") for p in params)},
        value,
    )


def _zone(name: str | None) -> ZoneInfo:
    if not name:
        return IST
    try:
        return ZoneInfo(WINDOWS_ZONES.get(name, name))
    except (ZoneInfoNotFoundError, ValueError):
        return IST


def _when(value: str, params: dict[str, str]) -> tuple[datetime, bool]:
    """(moment, is_all_day). Floating times are read in the company's time zone (IST)."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        return datetime.strptime(value, "%Y%m%d").replace(tzinfo=IST), True
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), False
    return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(
        tzinfo=_zone(params.get("TZID"))
    ), False


def _duration(value: str) -> timedelta:
    sign = -1 if value.startswith("-") else 1
    value = value.lstrip("+-")[1:]  # drop P
    days = weeks = hours = mins = secs = 0
    num = ""
    in_time = False
    for ch in value:
        if ch == "T":
            in_time = True
        elif ch.isdigit():
            num += ch
        else:
            n, num = int(num or 0), ""
            if ch == "W":
                weeks = n
            elif ch == "D":
                days = n
            elif ch == "H" and in_time:
                hours = n
            elif ch == "M" and in_time:
                mins = n
            elif ch == "S" and in_time:
                secs = n
    return sign * timedelta(weeks=weeks, days=days, hours=hours, minutes=mins, seconds=secs)


def _rule(value: str) -> dict[str, str]:
    return dict(p.partition("=")[::2] for p in value.split(";") if "=" in p)


_SIMPLE = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "WKST"}


def _occurrences(
    start: datetime, rule: dict[str, str], until_cap: datetime
) -> list[datetime] | None:
    """Starts of a repeating event up to `until_cap`, or None if the rule is beyond us."""
    if not set(rule) <= _SIMPLE or rule.get("FREQ") not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return None
    freq, step = rule["FREQ"], int(rule.get("INTERVAL", "1") or 1)
    count = int(rule["COUNT"]) if "COUNT" in rule else None
    until = None
    if "UNTIL" in rule:
        u, _ = _when(rule["UNTIL"], {})
        until = u if u.tzinfo else u.replace(tzinfo=start.tzinfo)
    days = rule.get("BYDAY")
    if days and (freq != "WEEKLY" or any(not d.isalpha() for d in days.replace(",", ""))):
        return None  # "second Tuesday" style rules
    weekdays = sorted(_WEEKDAYS.index(d) for d in days.split(",")) if days else [start.weekday()]
    out: list[datetime] = []
    n = 0
    cur = start
    for _ in range(5000):
        if freq == "WEEKLY":
            monday = cur - timedelta(days=cur.weekday())
            cands = [monday + timedelta(days=d) for d in weekdays]
            cands = [c for c in cands if c >= start]
        else:
            cands = [cur]
        for c in cands:
            if until and c > until:
                return out
            n += 1
            if count and n > count:
                return out
            if c > until_cap or len(out) >= MAX_OCCURRENCES:
                return out
            out.append(c)
        if freq == "DAILY":
            cur += timedelta(days=step)
        elif freq == "WEEKLY":
            cur += timedelta(weeks=step)
        elif freq == "MONTHLY":
            months = cur.month - 1 + step
            try:
                cur = cur.replace(year=cur.year + months // 12, month=months % 12 + 1)
            except ValueError:  # the 31st in a short month: skip that month
                cur = cur.replace(day=1, year=cur.year + months // 12, month=months % 12 + 1)
                cur = cur.replace(day=min(start.day, 28))
        else:
            try:
                cur = cur.replace(year=cur.year + step)
            except ValueError:
                cur = cur.replace(year=cur.year + step, day=28)
    return out


def parse_busy(text: str, window_start: datetime, window_end: datetime) -> Busy:
    """Times inside [window_start, window_end) that the calendar shows as busy."""
    result = Busy()
    event: list[str] | None = None
    for line in _unfold(text):
        up = line.upper()
        if up == "BEGIN:VEVENT":
            event = []
        elif up == "END:VEVENT" and event is not None:
            _add_event(event, window_start, window_end, result)
            event = None
        elif event is not None:
            event.append(line)
    result.intervals.sort()
    return result


def _add_event(lines: list[str], w0: datetime, w1: datetime, out: Busy) -> None:
    props: dict[str, tuple[dict[str, str], str]] = {}
    exdates: set[datetime] = set()
    for line in lines:
        name, params, value = _split(line)
        if name == "EXDATE":
            for v in value.split(","):
                try:
                    exdates.add(_when(v, params)[0])
                except ValueError:
                    pass
        else:
            props.setdefault(name, (params, value))
    if props.get("STATUS", ({}, ""))[1].upper() == "CANCELLED":
        return
    if props.get("TRANSP", ({}, ""))[1].upper() == "TRANSPARENT":  # shown as "free"
        return
    if "DTSTART" not in props:
        return
    try:
        start, all_day = _when(props["DTSTART"][1], props["DTSTART"][0])
        if "DTEND" in props:
            end, _ = _when(props["DTEND"][1], props["DTEND"][0])
        elif "DURATION" in props:
            end = start + _duration(props["DURATION"][1])
        else:
            end = start + (timedelta(days=1) if all_day else timedelta())
    except ValueError:
        return
    if end <= start:
        end = start + (timedelta(days=1) if all_day else timedelta(minutes=1))
    length = end - start
    if "RRULE" in props:
        starts = _occurrences(start, _rule(props["RRULE"][1]), w1)
        if starts is None:
            out.skipped += 1
            starts = [start]  # at least the first one
    else:
        starts = [start]
    for s in starts:
        if s in exdates:
            continue
        e = s + length
        if e > w0 and s < w1:
            out.intervals.append((s, e))
