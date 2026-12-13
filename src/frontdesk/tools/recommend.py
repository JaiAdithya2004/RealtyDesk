from datetime import date, datetime

from pydantic import BaseModel
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from frontdesk.common.money import format_inr
from frontdesk.config import get_settings
from frontdesk.db.enums import UnitStatus
from frontdesk.db.models import Project, Unit
from frontdesk.recommend.content import Item, Prefs, rank
from frontdesk.recommend.events import similar_scores
from frontdesk.recommend.model import saved_ranker
from frontdesk.tools._common import ToolResult, failure, is_stale, staleness_hours, success, utc

MAX_RESULTS = 10


class Recommended(BaseModel):
    unit_id: int
    project_id: int
    project_name: str
    locality: str
    city: str
    bhk: int
    carpet_sqft: int
    price_inr: int
    price_display: str
    match_pct: int
    reasons: list[str]
    as_of: datetime
    stale: bool


class RecommendData(BaseModel):
    recommendations: list[Recommended]
    considered: int


def recommend_units(
    db: Session,
    tenant_id: str,
    *,
    budget_min_inr: int | None = None,
    budget_max_inr: int | None = None,
    bhk: int | None = None,
    locality: str | None = None,
    min_sqft: int | None = None,
    possession_by: date | None = None,
    limit: int = 5,
    thread_id: str | None = None,
    now: datetime | None = None,
) -> ToolResult[RecommendData]:
    """Rank available units for what the buyer stated. Read-only, explainable.

    ``match_pct`` and the reasons say how well each unit fits what was asked. The order comes
    from the learned model when there is one, otherwise from that same fit.

    Inputs are limited to property preferences; there is deliberately no way to pass (or
    infer) anything about the buyer as a person. Reasons are generated from the data.
    """
    now = utc(now)
    hours = staleness_hours(db, tenant_id)
    if hours is None:
        return failure("unknown_tenant", f"No tenant {tenant_id!r}")
    if bhk is not None and not 1 <= bhk <= 6:
        return failure("invalid_argument", "bhk must be between 1 and 6")
    if None not in (budget_min_inr, budget_max_inr) and budget_min_inr > budget_max_inr:
        return failure("invalid_argument", "budget_min_inr is greater than budget_max_inr")
    prefs = Prefs(budget_min_inr, budget_max_inr, bhk, locality, min_sqft, possession_by)
    if prefs == Prefs():
        return failure(
            "invalid_argument", "give at least one preference (budget, bhk, locality...)"
        )
    limit = max(1, min(limit, MAX_RESULTS))

    rows = db.execute(
        select(Unit, Project)
        .join(Project, and_(Project.tenant_id == Unit.tenant_id, Project.id == Unit.project_id))
        .where(Unit.tenant_id == tenant_id, Unit.status == UnitStatus.AVAILABLE.value)
    ).all()
    items = [
        Item(u.id, p.id, p.name, p.locality, p.city, u.bhk, u.carpet_sqft, u.price_inr,
             p.possession_date, u.floor)
        for u, p in rows
    ]  # fmt: skip
    as_of = {u.id: u.as_of for u, _ in rows}
    fits = rank(items, prefs, k=len(items), min_score=0.0)  # drops what does not fit at all
    ranker = saved_ranker() if get_settings().recommend_ranker == "model" else None
    if ranker:
        fits = ranker.order(fits, prefs, similar_scores(db, tenant_id, thread_id))
    top = fits[:limit]
    out = [
        Recommended(
            unit_id=r.item.unit_id,
            project_id=r.item.project_id,
            project_name=r.item.project_name,
            locality=r.item.locality,
            city=r.item.city,
            bhk=r.item.bhk,
            carpet_sqft=r.item.carpet_sqft,
            price_inr=r.item.price_inr,
            price_display=format_inr(r.item.price_inr),
            match_pct=round(r.score * 100),
            reasons=r.reasons,
            as_of=as_of[r.item.unit_id],
            stale=is_stale(as_of[r.item.unit_id], now, hours),
        )
        for r in top
    ]
    return success(
        RecommendData(recommendations=out, considered=len(items)),
        as_of=min((o.as_of for o in out), default=None),
        stale=any(o.stale for o in out),
    )
