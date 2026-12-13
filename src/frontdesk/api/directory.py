"""Public company directory: what a buyer sees before choosing whom to talk to.

Only companies marked `listed` appear. Without an account a visitor sees names,
places, home sizes and RERA numbers. Signed-in buyers also see price range,
availability and possession date, except what the company chose to hide.
No contacts, leads or individual units.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.common.visibility import HIDEABLE
from frontdesk.db.models import Project, Tenant, Unit


def list_companies(db: Session, *, full: bool = False) -> list[dict]:
    available = Unit.status == "available"
    rows = db.execute(
        select(
            Tenant.tenant_id,
            Tenant.name,
            Tenant.description,
            Tenant.hidden_fields,
            Project,
            func.count(Unit.id).filter(available),
            func.min(Unit.price_inr).filter(available),
            func.max(Unit.price_inr).filter(available),
            func.array_agg(Unit.bhk.distinct()).filter(available),
            func.min(Unit.as_of).filter(available),
        )
        .join(Project, Project.tenant_id == Tenant.tenant_id)
        .outerjoin(Unit, (Unit.tenant_id == Project.tenant_id) & (Unit.project_id == Project.id))
        .where(Tenant.listed.is_(True))
        .group_by(Tenant.tenant_id, Project.id)
        .order_by(Tenant.name, Project.name)
    ).all()

    companies: dict[str, dict] = {}
    for tenant_id, name, about, hidden, project, count, low, high, bhks, as_of in rows:
        company = companies.setdefault(
            tenant_id, {"id": tenant_id, "name": name, "description": about, "projects": []}
        )
        info = {
            "name": project.name,
            "city": project.city,
            "locality": project.locality,
            "rera_id": project.rera_id,
            "bhk": sorted(bhks or []),
        }
        if full:
            shown = set(HIDEABLE) - set(hidden or [])
            if "price" in shown:
                info["price_from_inr"], info["price_to_inr"] = low, high
                # the oldest confirmation among the prices shown
                info["prices_as_of"] = as_of.isoformat() if as_of else None
            if "availability" in shown:
                info["available_units"] = count
            if "possession" in shown and project.possession_date:
                info["possession_date"] = project.possession_date.isoformat()
        company["projects"].append(info)
    return list(companies.values())
