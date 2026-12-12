"""Routes a company uses to run its account: home screen, profile and listings.

    GET  /v1/staff/overview                      counts, upcoming visits, setup steps
    GET  /v1/staff/company                       profile and alert email
    POST /v1/staff/company
    GET  /v1/staff/listings                      projects with their homes
    POST /v1/staff/projects                      add a project
    POST /v1/staff/projects/{id}                 edit its details
    POST /v1/staff/projects/{id}/units           add a home
    POST /v1/staff/projects/{id}/confirm-prices  "these prices are still right"
    POST /v1/staff/units/{id}                    change price or status

The tenant always comes from the credential. Manual entry follows the same limits as
the CSV importer, and a home held for a visit cannot be freed or sold from here.
"""

import re
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import Depends, FastAPI
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, StaffCtx
from frontdesk.api.visit_routes import booked_visits
from frontdesk.db.enums import DataSource, UnitStatus
from frontdesk.db.models import Handoff, KbDocument, Lead, Project, Slot, Tenant, Unit, Visit
from frontdesk.importer.inventory import FACINGS, add_visit_slots, parse_price
from frontdesk.tools._common import is_stale

NEW_LEAD_DAYS = 7
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
_PHONE = re.compile(r"^\+?[0-9 ()-]{7,20}$")


def _one_line(value: str) -> str:
    """Collapse whitespace: these values reach email subjects and page titles."""
    return " ".join(value.split())


def _required(value: str) -> str:
    value = _one_line(value)
    if not value:
        raise ValueError("must not be blank")
    return value


Required = Annotated[str, Field(max_length=120), AfterValidator(_required)]
Optional_ = Annotated[str, Field(max_length=120), AfterValidator(_one_line)]


class CompanyIn(BaseModel):
    name: Required
    description: str = Field("", max_length=500)
    city: Optional_ = ""
    phone: Optional_ = ""
    alert_email: str = Field("", max_length=254)
    hidden_fields: list[Literal["price", "availability", "possession", "unit_details"]] | None = (
        None
    )
    followup_mode: Literal["off", "approval", "auto"] | None = None


class ProjectDetails(BaseModel):
    city: Required
    locality: Required
    rera_id: Optional_ = ""
    possession_date: date | None = None


class ProjectIn(ProjectDetails):
    name: Required


class UnitIn(BaseModel):
    unit_no: Required
    bhk: int = Field(ge=1, le=6)
    carpet_sqft: int = Field(ge=150, le=10_000)
    floor: int = Field(ge=0, le=150)
    facing: Optional_ = ""
    price: str = Field(min_length=1, max_length=32)


class UnitChange(BaseModel):
    price: str | None = Field(None, max_length=32)
    # "held" is set only by the booking flow.
    status: Literal["available", "sold"] | None = None


def _price(raw: str) -> int:
    value = parse_price(raw)
    if value is None or value <= 0:
        raise ApiError(422, "bad_price", "Enter a price like 85L, 1.2 Cr or 8500000.")
    return value


def register_company_routes(app: FastAPI, engine, staff, db) -> None:
    def tenant_of(s: Session, ctx: StaffCtx) -> Tenant:
        return s.get(Tenant, ctx.tenant_id)

    def get_project(s: Session, ctx: StaffCtx, project_id: int) -> Project:
        p = s.scalars(
            select(Project).where(Project.tenant_id == ctx.tenant_id, Project.id == project_id)
        ).first()
        if p is None:  # same answer for "missing" and "another company's"
            raise ApiError(404, "not_found", "Project not found.")
        return p

    def unit_json(u: Unit, stale_after: int) -> dict:
        return {
            "id": u.id,
            "unit_no": u.unit_no,
            "bhk": u.bhk,
            "carpet_sqft": u.carpet_sqft,
            "floor": u.floor,
            "facing": u.facing,
            "price_inr": u.price_inr,
            "status": u.status,
            "as_of": u.as_of.isoformat(),
            "stale": u.status != UnitStatus.SOLD.value
            and is_stale(u.as_of, engine.deps.clock(), stale_after),
        }

    # ------------------------------------------------------------------- home
    @app.get("/v1/staff/overview")
    def overview(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        now = engine.deps.clock()
        t = tenant_of(s, ctx)

        def count(model, *where) -> int:
            q = select(func.count()).select_from(model).where(model.tenant_id == ctx.tenant_id)
            return s.scalar(q.where(*where))

        stale_before = now - timedelta(hours=t.staleness_hours)
        upcoming = booked_visits(
            s, ctx.tenant_id, Slot.starts_at >= now, order=Slot.starts_at, limit=5
        )
        just_booked = booked_visits(
            s,
            ctx.tenant_id,
            Visit.decided_at >= now - timedelta(hours=24),
            order=Visit.decided_at.desc(),
            limit=20,
        )
        return {
            "company": t.name,
            "listed": t.listed,
            "counts": {
                "new_leads": count(Lead, Lead.created_at >= now - timedelta(days=NEW_LEAD_DAYS)),
                "pending_visits": count(Visit, Visit.status == "pending_approval"),
                "booked_last_day": count(
                    Visit,
                    Visit.status == "confirmed",
                    Visit.decided_at >= now - timedelta(hours=24),
                ),
                "open_handoffs": count(Handoff, Handoff.status == "open"),
                "available_homes": count(Unit, Unit.status == "available"),
                "stale_prices": count(Unit, Unit.status != "sold", Unit.as_of < stale_before),
            },
            "booked_last_day": just_booked,
            "upcoming_visits": upcoming,
            "setup": {
                "profile": bool(t.description and t.city and t.phone),
                "alert_email": bool(t.handoff_contact),
                "listings": count(Unit) > 0,
                "documents": count(KbDocument) > 0,
                "listed": t.listed,
            },
        }

    # ---------------------------------------------------------------- profile
    def company_json(t: Tenant) -> dict:
        return {
            "id": t.tenant_id,
            "name": t.name,
            "description": t.description or "",
            "city": t.city or "",
            "phone": t.phone or "",
            "alert_email": t.handoff_contact or "",
            "listed": t.listed,
            "hidden_fields": t.hidden_fields or [],
            "followup_mode": t.followup_mode,
        }

    @app.get("/v1/staff/company")
    def company(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        return company_json(tenant_of(s, ctx))

    @app.post("/v1/staff/company")
    def save_company(body: CompanyIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        email = body.alert_email.strip()
        if email and not _EMAIL.match(email):
            raise ApiError(422, "bad_email", "Enter one email address, like sales@yourfirm.com.")
        if body.phone and not _PHONE.match(body.phone):
            raise ApiError(422, "bad_phone", "Enter a phone number, like +91 98765 43210.")
        t = tenant_of(s, ctx)
        t.name = body.name
        t.description = body.description.strip() or None
        t.city = body.city or None
        t.phone = body.phone or None
        t.handoff_contact = email or None
        if body.hidden_fields is not None:
            t.hidden_fields = sorted(set(body.hidden_fields))
        if body.followup_mode is not None:
            t.followup_mode = body.followup_mode
        s.commit()
        return company_json(t)

    # --------------------------------------------------------------- listings
    @app.get("/v1/staff/listings")
    def listings(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        stale_after = tenant_of(s, ctx).staleness_hours
        projects = s.scalars(
            select(Project).where(Project.tenant_id == ctx.tenant_id).order_by(Project.name)
        ).all()
        homes: dict[int, list[dict]] = {}
        for u in s.scalars(
            select(Unit).where(Unit.tenant_id == ctx.tenant_id).order_by(Unit.unit_no)
        ):
            homes.setdefault(u.project_id, []).append(unit_json(u, stale_after))
        return {
            "projects": [
                {
                    "id": p.id,
                    "name": p.name,
                    "city": p.city,
                    "locality": p.locality,
                    "rera_id": p.rera_id,
                    "possession_date": p.possession_date.isoformat() if p.possession_date else None,
                    "units": homes.get(p.id, []),
                }
                for p in projects
            ]
        }

    @app.post("/v1/staff/projects", status_code=201)
    def add_project(body: ProjectIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        clash = s.scalar(
            select(Project.id).where(
                Project.tenant_id == ctx.tenant_id,
                func.lower(Project.name) == body.name.lower(),
            )
        )
        if clash:
            raise ApiError(409, "project_exists", "You already have a project with that name.")
        now = engine.deps.clock()
        p = Project(
            tenant_id=ctx.tenant_id,
            name=body.name,
            city=body.city,
            locality=body.locality,
            rera_id=body.rera_id or None,
            possession_date=body.possession_date,
            data_source=DataSource.PARTNER_FEED.value,
            as_of=now,
        )
        s.add(p)
        s.flush()
        add_visit_slots(s, ctx.tenant_id, p.id, now)  # so buyers can book a visit
        s.commit()
        return {"id": p.id}

    @app.post("/v1/staff/projects/{project_id}")
    def edit_project(
        project_id: int,
        body: ProjectDetails,
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        # The name is fixed: brochures are linked to a project by it.
        p = get_project(s, ctx, project_id)
        p.city, p.locality = body.city, body.locality
        p.rera_id = body.rera_id or None
        p.possession_date = body.possession_date
        p.as_of = engine.deps.clock()
        s.commit()
        return {"id": p.id}

    @app.post("/v1/staff/projects/{project_id}/units", status_code=201)
    def add_unit(
        project_id: int, body: UnitIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)
    ):
        p = get_project(s, ctx, project_id)
        price = _price(body.price)
        facing = None
        if body.facing:
            facing = FACINGS.get(body.facing.lower())
            if facing is None:
                raise ApiError(422, "bad_facing", "Facing should be a direction like North-East.")
        clash = s.scalar(
            select(Unit.id).where(
                Unit.tenant_id == ctx.tenant_id,
                Unit.project_id == p.id,
                Unit.unit_no == body.unit_no,
            )
        )
        if clash:
            raise ApiError(409, "unit_exists", "That unit number is already in this project.")
        u = Unit(
            tenant_id=ctx.tenant_id,
            project_id=p.id,
            unit_no=body.unit_no,
            bhk=body.bhk,
            carpet_sqft=body.carpet_sqft,
            floor=body.floor,
            facing=facing,
            price_inr=price,
            status=UnitStatus.AVAILABLE.value,
            data_source=DataSource.PARTNER_FEED.value,
            as_of=engine.deps.clock(),
        )
        s.add(u)
        s.commit()
        return unit_json(u, tenant_of(s, ctx).staleness_hours)

    @app.post("/v1/staff/units/{unit_id}")
    def change_unit(
        unit_id: int, body: UnitChange, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)
    ):
        u = s.scalars(
            select(Unit)
            .where(Unit.tenant_id == ctx.tenant_id, Unit.id == unit_id)
            .with_for_update()
        ).first()
        if u is None:
            raise ApiError(404, "not_found", "Home not found.")
        if body.price is None and body.status is None:
            raise ApiError(422, "nothing_to_change", "Send a new price or status.")
        if body.status is not None and u.status == UnitStatus.HELD.value:
            raise ApiError(
                409, "unit_held", "A buyer is holding this home for a visit. Decide that first."
            )
        if body.price is not None:
            u.price_inr = _price(body.price)
            u.data_source = DataSource.PARTNER_FEED.value  # the company's own figure now
            u.as_of = engine.deps.clock()
        if body.status is not None:
            u.status = body.status
        s.commit()
        return unit_json(u, tenant_of(s, ctx).staleness_hours)

    @app.post("/v1/staff/projects/{project_id}/confirm-prices")
    def confirm_prices(project_id: int, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        p = get_project(s, ctx, project_id)
        now = engine.deps.clock()
        units = s.scalars(
            select(Unit).where(
                Unit.tenant_id == ctx.tenant_id,
                Unit.project_id == p.id,
                Unit.status != UnitStatus.SOLD.value,
            )
        ).all()
        for u in units:
            u.as_of = now
        p.as_of = now
        s.commit()
        return {"confirmed": len(units)}
