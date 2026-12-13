from datetime import date, datetime

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.common.money import format_inr
from frontdesk.db.enums import UnitStatus
from frontdesk.db.models import Project, Unit
from frontdesk.tools._common import ToolResult, failure, is_stale, staleness_hours, success, utc


class Configuration(BaseModel):
    bhk: int
    available_units: int
    price_from_inr: int
    price_from_display: str
    price_to_inr: int
    price_to_display: str


class ProjectDetails(BaseModel):
    project_id: int
    name: str
    city: str
    locality: str
    rera_id: str | None
    rera_note: str | None  # "not_on_file" when we have no registration number
    possession_date: date | None
    as_of: datetime
    stale: bool
    configurations: list[Configuration]


def get_project_details(
    db: Session,
    tenant_id: str,
    *,
    project_id: int | None = None,
    project_name: str | None = None,
    now: datetime | None = None,
) -> ToolResult[ProjectDetails]:
    """Structured facts about one project plus what is currently available, from the live
    tables only. Read-only."""
    now = utc(now)
    hours = staleness_hours(db, tenant_id)
    if hours is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    if project_id is None and not (project_name or "").strip():
        return failure("invalid_argument", "give project_id or project_name")

    q = select(Project).where(Project.tenant_id == tenant_id)
    q = (
        q.where(Project.id == project_id)
        if project_id is not None
        else q.where(Project.name.ilike(f"%{project_name.strip()}%"))
    )
    p = db.scalars(q.order_by(Project.id)).first()
    if p is None:
        return failure("project_not_found", "No matching project for this tenant")

    rows = db.execute(
        select(Unit.bhk, func.count(), func.min(Unit.price_inr), func.max(Unit.price_inr))
        .where(
            Unit.tenant_id == tenant_id,
            Unit.project_id == p.id,
            Unit.status == UnitStatus.AVAILABLE.value,
        )
        .group_by(Unit.bhk)
        .order_by(Unit.bhk)
    ).all()
    configs = [
        Configuration(
            bhk=bhk,
            available_units=n,
            price_from_inr=lo,
            price_from_display=format_inr(lo),
            price_to_inr=hi,
            price_to_display=format_inr(hi),
        )
        for bhk, n, lo, hi in rows
    ]
    return success(
        ProjectDetails(
            project_id=p.id,
            name=p.name,
            city=p.city,
            locality=p.locality,
            rera_id=p.rera_id,
            rera_note=None if p.rera_id else "not_on_file",
            possession_date=p.possession_date,
            as_of=p.as_of,
            stale=is_stale(p.as_of, now, hours),
            configurations=configs,
        ),
        as_of=p.as_of,
        stale=is_stale(p.as_of, now, hours),
    )
