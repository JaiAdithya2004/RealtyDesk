"""Parse + validate an inventory CSV, then (optionally) upsert it for one tenant.

Rules that matter:
  * Never invent a value. A missing required field is an error that rejects the row.
  * A missing RERA ID is stored as NULL ("not on file"), never made up.
  * Every project/unit carries a ``data_source``; RERA does not publish unit prices, so a
    unit price tagged ``rera_public`` is flagged.
  * Validation is pure (no DB) so it can be run and reviewed before anything is written.
"""

import calendar
import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.db import models as m
from frontdesk.db.enums import DataSource, UnitStatus
from frontdesk.money import parse_amounts
from frontdesk.timeutil import IST

COLUMNS = [
    "project_name", "city", "locality", "rera_id", "possession_date", "unit_no", "bhk",
    "carpet_sqft", "floor", "facing", "price_inr", "status", "data_source",
]  # fmt: skip
REQUIRED = [
    "project_name",
    "city",
    "locality",
    "unit_no",
    "bhk",
    "carpet_sqft",
    "floor",
    "price_inr",
]
FACINGS = {
    "n": "North", "north": "North", "s": "South", "south": "South", "e": "East", "east": "East",
    "w": "West", "west": "West", "ne": "North-East", "north-east": "North-East",
    "northeast": "North-East", "north east": "North-East", "se": "South-East",
    "south-east": "South-East", "southeast": "South-East", "south east": "South-East",
    "nw": "North-West", "north-west": "North-West", "northwest": "North-West",
    "sw": "South-West", "south-west": "South-West", "southwest": "South-West",
}  # fmt: skip
STATUS_SYNONYMS = {"open": "available", "unsold": "available", "booked": "sold"}
PSF_RANGE = (2_000, 60_000)  # INR per carpet sq ft: outside this is almost certainly a typo
SLOT_TIMES = [(11, 0), (14, 0), (16, 30)]
SLOT_MINUTES, SLOT_DAYS = 45, 14

Level = Literal["error", "warning"]


@dataclass
class Issue:
    line: int  # CSV line number (header is line 1); 0 = file level
    level: Level
    field: str
    message: str


@dataclass
class ProjectRow:
    name: str
    city: str
    locality: str
    rera_id: str | None
    possession_date: date | None
    data_source: str


@dataclass
class UnitRow:
    project: str
    unit_no: str
    bhk: int
    carpet_sqft: int
    floor: int
    facing: str | None
    price_inr: int
    status: str
    data_source: str
    line: int = 0


@dataclass
class Parsed:
    projects: dict[str, ProjectRow] = field(default_factory=dict)
    units: list[UnitRow] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    rows_read: int = 0

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "warning"]


# ------------------------------------------------------------------ field parsers
def parse_price(raw: str) -> int | None:
    """'8500000', '85,00,000', '₹85 L', '1.2 Cr'  ->  rupees. Ambiguous input -> None."""
    found = parse_amounts(re.sub(r"(?<=\d)\s+L\b", "L", raw.strip()))  # "85 L" -> "85L"
    return found[0].value if len(found) == 1 else None


_DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"]
_MONTH_FORMATS = ["%b %Y", "%B %Y", "%m/%Y", "%Y-%m"]


def parse_date(raw: str) -> date | None:
    raw = raw.strip()
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, f).date()
        except ValueError:
            pass
    for f in _MONTH_FORMATS:  # "Dec 2027" -> the last day of that month
        try:
            d = datetime.strptime(raw, f)
            return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
        except ValueError:
            pass
    return None


def parse_int(raw: str) -> int | None:
    raw = raw.strip().replace(",", "")
    if re.fullmatch(r"\d+(\.0+)?", raw):
        return int(float(raw))
    return None


# ------------------------------------------------------------------- the validator
def parse_inventory(text: str, *, today: date, default_source: str | None = None) -> Parsed:
    out = Parsed()
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    header = [h.strip().lower() for h in (reader.fieldnames or [])]
    reader.fieldnames = header
    for col in REQUIRED:
        if col not in header:
            out.issues.append(Issue(0, "error", col, f"column '{col}' is missing from the file"))
    if "data_source" not in header and default_source is None:
        out.issues.append(
            Issue(0, "error", "data_source", "no data_source column; pass --source to set one")
        )
    unknown = [h for h in header if h and h not in COLUMNS]
    if unknown:
        out.issues.append(Issue(0, "warning", ",".join(unknown), "unknown columns are ignored"))
    if out.errors:
        return out

    seen_units: dict[tuple[str, str], int] = {}
    for line, raw in enumerate(reader, start=2):
        out.rows_read += 1
        row = {k: (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            out.rows_read -= 1
            continue

        def err(f: str, msg: str, line: int = line) -> None:
            out.issues.append(Issue(line, "error", f, msg))

        def warn(f: str, msg: str, line: int = line) -> None:
            out.issues.append(Issue(line, "warning", f, msg))

        bad = False
        for col in REQUIRED:
            if not row.get(col):
                err(col, "required value is empty")
                bad = True
        if bad:
            continue

        bhk, sqft, floor = (
            parse_int(row["bhk"]),
            parse_int(row["carpet_sqft"]),
            parse_int(row["floor"]),
        )
        price = parse_price(row["price_inr"])
        for name, val in (
            ("bhk", bhk),
            ("carpet_sqft", sqft),
            ("floor", floor),
            ("price_inr", price),
        ):
            if val is None:
                err(name, f"cannot read {row[name]!r} as a number")
        if None in (bhk, sqft, floor, price):
            continue
        if not 1 <= bhk <= 6:
            err("bhk", f"{bhk} is outside 1-6")
        if price <= 0:
            err("price_inr", "price must be positive")
        if not 0 <= floor <= 150:
            err("floor", f"{floor} is outside 0-150")
        if not 150 <= sqft <= 10_000:
            err("carpet_sqft", f"{sqft} sq ft is implausible")
        if any(i.line == line and i.level == "error" for i in out.issues):
            continue

        psf = price / sqft
        if not PSF_RANGE[0] <= psf <= PSF_RANGE[1]:
            warn(
                "price_inr",
                f"₹{psf:,.0f}/sq ft looks wrong (expected {PSF_RANGE[0]:,}-{PSF_RANGE[1]:,})",
            )

        source = (row.get("data_source") or default_source or "").lower()
        if source not in {s.value for s in DataSource}:
            err("data_source", f"{source!r} must be one of {[s.value for s in DataSource]}")
            continue
        if source == DataSource.RERA_PUBLIC.value:
            warn(
                "data_source",
                "RERA does not publish unit prices; tag prices as brochure, partner_feed or sample_illustrative",
            )

        status = row.get("status", "").lower() or UnitStatus.AVAILABLE.value
        status = STATUS_SYNONYMS.get(status, status)
        if status not in {s.value for s in UnitStatus}:
            err("status", f"{status!r} must be one of {[s.value for s in UnitStatus]}")
            continue

        facing = None
        if row.get("facing"):
            facing = FACINGS.get(row["facing"].lower())
            if facing is None:
                warn("facing", f"unrecognised facing {row['facing']!r}; stored as not on file")

        poss = None
        if row.get("possession_date"):
            poss = parse_date(row["possession_date"])
            if poss is None:
                warn(
                    "possession_date",
                    f"cannot read {row['possession_date']!r}; stored as not on file",
                )
            elif poss < today:
                warn(
                    "possession_date",
                    f"{poss} is in the past; confirm the project is ready to move in",
                )

        rera = row.get("rera_id") or None
        if rera and (len(rera) < 6 or " " in rera):
            warn("rera_id", f"{rera!r} does not look like a RERA registration number")

        proj = ProjectRow(row["project_name"], row["city"], row["locality"], rera, poss, source)
        prior = out.projects.get(proj.name)
        if prior is None:
            out.projects[proj.name] = proj
        else:
            for f in ("city", "locality", "rera_id", "possession_date", "data_source"):
                if getattr(prior, f) != getattr(proj, f):
                    err(f, f"conflicts with earlier row for project {proj.name!r} "
                           f"({getattr(prior, f)!r} vs {getattr(proj, f)!r})")  # fmt: skip

        key = (proj.name, row["unit_no"])
        if key in seen_units:
            err("unit_no", f"duplicate of line {seen_units[key]}")
        if any(i.line == line and i.level == "error" for i in out.issues):
            continue
        seen_units[key] = line
        out.units.append(
            UnitRow(
                proj.name, row["unit_no"], bhk, sqft, floor, facing, price, status, source, line
            )
        )

    for p in out.projects.values():
        if p.rera_id is None:
            out.issues.append(
                Issue(0, "warning", "rera_id", f"{p.name}: no RERA ID, stored as 'not on file'")
            )
    return out


# ------------------------------------------------------------------------- apply
def top_up_visit_slots(db: Session, tenant_id: str, now: datetime) -> int:
    """Keep every project's calendar open two weeks ahead."""
    projects = db.scalars(select(m.Project.id).where(m.Project.tenant_id == tenant_id)).all()
    return sum(add_visit_slots(db, tenant_id, pid, now) for pid in projects)


def add_visit_slots(db: Session, tenant_id: str, project_id: int, now: datetime) -> int:
    """Open visit times for a project: a few a day for the next two weeks.
    Times that already exist (free or taken) are left alone."""
    today = now.astimezone(IST).date()
    existing = set(
        db.scalars(
            select(m.Slot.starts_at).where(
                m.Slot.tenant_id == tenant_id, m.Slot.project_id == project_id
            )
        )
    )
    added = 0
    for d in range(1, SLOT_DAYS + 1):
        for hh, mm in SLOT_TIMES:
            start = datetime(*(today + timedelta(days=d)).timetuple()[:3], hh, mm, tzinfo=IST)
            if start in existing:
                continue
            end = start + timedelta(minutes=SLOT_MINUTES)
            db.add(m.Slot(tenant_id=tenant_id, project_id=project_id, starts_at=start,
                          ends_at=end, status="free", as_of=now))  # fmt: skip
            added += 1
    return added


@dataclass
class Summary:
    projects_created: int = 0
    projects_updated: int = 0
    units_created: int = 0
    units_updated: int = 0
    units_unchanged: int = 0
    held_preserved: int = 0
    missing_from_file: int = 0
    slots_created: int = 0


def apply_inventory(
    db: Session, tenant_id: str, parsed: Parsed, now: datetime, *, with_slots: bool = False
) -> Summary:
    """Upsert. Never deletes: units absent from the file are only counted. A unit the system
    is holding for a visit keeps its status so an import cannot free a live hold."""
    if parsed.errors:
        raise ValueError("refusing to apply a file with errors")
    if db.get(m.Tenant, tenant_id) is None:
        raise ValueError(f"unknown tenant {tenant_id!r}")
    s = Summary()
    existing = {
        p.name: p for p in db.scalars(select(m.Project).where(m.Project.tenant_id == tenant_id))
    }
    new_projects: list[m.Project] = []
    for pr in parsed.projects.values():
        row = existing.get(pr.name)
        vals = dict(city=pr.city, locality=pr.locality, rera_id=pr.rera_id,
                    possession_date=pr.possession_date, data_source=pr.data_source, as_of=now)  # fmt: skip
        if row is None:
            row = m.Project(tenant_id=tenant_id, name=pr.name, **vals)
            db.add(row)
            new_projects.append(row)
            s.projects_created += 1
        else:
            for k, v in vals.items():
                setattr(row, k, v)
            s.projects_updated += 1
        existing[pr.name] = row
    db.flush()

    by_project: dict[int, dict[str, m.Unit]] = {}
    for u in db.scalars(select(m.Unit).where(m.Unit.tenant_id == tenant_id)):
        by_project.setdefault(u.project_id, {})[u.unit_no] = u
    in_file: set[tuple[int, str]] = set()
    for ur in parsed.units:
        pid = existing[ur.project].id
        in_file.add((pid, ur.unit_no))
        cur = by_project.get(pid, {}).get(ur.unit_no)
        fields = dict(bhk=ur.bhk, carpet_sqft=ur.carpet_sqft, floor=ur.floor, facing=ur.facing,
                      price_inr=ur.price_inr, status=ur.status, data_source=ur.data_source)  # fmt: skip
        if cur is None:
            db.add(
                m.Unit(tenant_id=tenant_id, project_id=pid, unit_no=ur.unit_no, as_of=now, **fields)
            )
            s.units_created += 1
            continue
        if cur.status == UnitStatus.HELD.value and ur.status != UnitStatus.HELD.value:
            fields["status"] = cur.status
            s.held_preserved += 1
        changed = any(getattr(cur, k) != v for k, v in fields.items())
        for k, v in fields.items():
            setattr(cur, k, v)
        cur.as_of = now  # the file re-confirms every row it contains
        s.units_updated += changed
        s.units_unchanged += not changed
    touched = {existing[p].id for p in parsed.projects}
    s.missing_from_file = sum(
        1 for pid in touched for no in by_project.get(pid, {}) if (pid, no) not in in_file
    )

    if with_slots:
        for proj in new_projects:
            s.slots_created += add_visit_slots(db, tenant_id, proj.id, now)
    db.flush()
    return s


def format_report(parsed: Parsed, summary: Summary | None = None) -> str:
    lines = [
        f"rows read: {parsed.rows_read}   projects: {len(parsed.projects)}   "
        f"valid units: {len(parsed.units)}   errors: {len(parsed.errors)}   warnings: {len(parsed.warnings)}"
    ]
    for i in sorted(parsed.issues, key=lambda i: (i.level != "error", i.line)):
        where = f"line {i.line}" if i.line else "file"
        lines.append(f"  {i.level.upper():7} {where:9} {i.field}: {i.message}")
    if summary:
        lines.append("applied: " + ", ".join(f"{k}={v}" for k, v in vars(summary).items()))
    return "\n".join(lines)
