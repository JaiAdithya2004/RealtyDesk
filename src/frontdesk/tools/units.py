from datetime import date, datetime

from pydantic import BaseModel
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from frontdesk.common.money import format_inr
from frontdesk.db.enums import UnitStatus
from frontdesk.db.models import Project, Unit
from frontdesk.tools._common import ToolResult, failure, is_stale, staleness_hours, success, utc

MAX_RESULTS = 10


class UnitView(BaseModel):
    unit_id: int
    project_id: int
    project_name: str
    city: str
    locality: str
    unit_no: str
    bhk: int
    carpet_sqft: int
    floor: int
    facing: str | None
    price_inr: int
    price_display: str
    status: str
    as_of: datetime
    stale: bool


class SearchData(BaseModel):
    units: list[UnitView]
    total_matches: int


def search_units(
    db: Session,
    tenant_id: str,
    *,
    city: str | None = None,
    locality: str | None = None,
    project_name: str | None = None,
    bhk: int | None = None,
    min_price_inr: int | None = None,
    max_price_inr: int | None = None,
    status: str = UnitStatus.AVAILABLE.value,
    limit: int = 5,
    now: datetime | None = None,
) -> ToolResult[SearchData]:
    """Structured unit search, cheapest first. Every unit carries its own as_of/stale."""
    now = utc(now)
    hours = staleness_hours(db, tenant_id)
    if hours is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    if status not in {s.value for s in UnitStatus}:
        return failure("invalid_argument", f"status must be one of {[s.value for s in UnitStatus]}")
    if bhk is not None and not 1 <= bhk <= 6:
        return failure("invalid_argument", "bhk must be between 1 and 6")
    if min_price_inr is not None and max_price_inr is not None and min_price_inr > max_price_inr:
        return failure("invalid_argument", "min_price_inr is greater than max_price_inr")
    limit = max(1, min(limit, MAX_RESULTS))

    conds = [Unit.tenant_id == tenant_id, Unit.status == status]
    if city:
        conds.append(func.lower(Project.city) == city.strip().lower())
    if locality:
        conds.append(Project.locality.ilike(f"%{locality.strip()}%"))
    if project_name:
        conds.append(Project.name.ilike(f"%{project_name.strip()}%"))
    if bhk is not None:
        conds.append(Unit.bhk == bhk)
    if min_price_inr is not None:
        conds.append(Unit.price_inr >= min_price_inr)
    if max_price_inr is not None:
        conds.append(Unit.price_inr <= max_price_inr)

    join = and_(Project.tenant_id == Unit.tenant_id, Project.id == Unit.project_id)
    total = db.scalar(select(func.count()).select_from(Unit).join(Project, join).where(*conds))
    rows = db.execute(
        select(Unit, Project)
        .join(Project, join)
        .where(*conds)
        .order_by(Unit.price_inr, Unit.id)
        .limit(limit)
    ).all()

    units = [
        UnitView(
            unit_id=u.id,
            project_id=p.id,
            project_name=p.name,
            city=p.city,
            locality=p.locality,
            unit_no=u.unit_no,
            bhk=u.bhk,
            carpet_sqft=u.carpet_sqft,
            floor=u.floor,
            facing=u.facing,
            price_inr=u.price_inr,
            price_display=format_inr(u.price_inr),
            status=u.status,
            as_of=u.as_of,
            stale=is_stale(u.as_of, now, hours),
        )
        for u, p in rows
    ]
    return success(
        SearchData(units=units, total_matches=total or 0),
        as_of=min((u.as_of for u in units), default=None),
        stale=any(u.stale for u in units),
    )


# field -> where it lives. Project-level facts use the project's as_of.
UNIT_FIELDS = {"unit_no", "bhk", "carpet_sqft", "floor", "facing", "price_inr", "status"}
PROJECT_FIELDS = {"project_name", "city", "locality", "rera_id", "possession_date"}


class FactData(BaseModel):
    unit_id: int
    field: str
    value: int | str | None
    display: str | None = None
    note: str | None = None  # "not_on_file" when the value is NULL


def get_unit_fact(
    db: Session, tenant_id: str, unit_id: int, field: str, *, now: datetime | None = None
) -> ToolResult[FactData]:
    """One whitelisted fact about a unit or its project, with provenance."""
    now = utc(now)
    hours = staleness_hours(db, tenant_id)
    if hours is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    if field not in UNIT_FIELDS | PROJECT_FIELDS:
        return failure(
            "unknown_field", f"field must be one of {sorted(UNIT_FIELDS | PROJECT_FIELDS)}"
        )
    row = db.execute(
        select(Unit, Project)
        .join(Project, and_(Project.tenant_id == Unit.tenant_id, Project.id == Unit.project_id))
        .where(Unit.tenant_id == tenant_id, Unit.id == unit_id)
    ).first()
    if row is None:
        return failure("unit_not_found", f"No unit {unit_id} for this tenant")
    unit, project = row

    if field in UNIT_FIELDS:
        value, as_of = getattr(unit, field), unit.as_of
    else:
        attr = "name" if field == "project_name" else field
        value, as_of = getattr(project, attr), project.as_of
    if isinstance(value, date):
        value = value.isoformat()
    display = format_inr(value) if field == "price_inr" else None
    note = "not_on_file" if value is None else None
    return success(
        FactData(unit_id=unit_id, field=field, value=value, display=display, note=note),
        as_of=as_of,
        stale=is_stale(as_of, now, hours),
    )
