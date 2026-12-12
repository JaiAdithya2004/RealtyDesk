"""The company's visit calendar.

GET  /v1/staff/calendar                 times offered, feed address, connected calendar
POST /v1/staff/calendar                 save the times offered (opens/closes slots to match)
POST /v1/staff/calendar/feed-link       make (or replace) the secret feed address
POST /v1/staff/calendar/busy-url        connect or disconnect the company's own calendar
POST /v1/staff/calendar/busy-refresh    read that calendar now
GET  /v1/calendar/{tenant}/{token}.ics  public feed of the company's visits (secret address)

The feed carries times, project and the buyer's first name only. Its address is a secret
(like Google's "secret address in iCal format"); replace it if it leaks.
"""

import hmac
import secrets
from datetime import timedelta

from fastapi import Depends, FastAPI
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, StaffCtx
from frontdesk.config import Settings
from frontdesk.db import models as m
from frontdesk.db.enums import SlotStatus, VisitStatus
from frontdesk.schedule import busy as busy_mod
from frontdesk.schedule.busy import BusyError, clean_url
from frontdesk.schedule.config import DAYS, Schedule, load
from frontdesk.schedule.ics import VisitEvent, build_feed
from frontdesk.schedule.slots import sync_tenant


def _iso(dt):
    return dt.isoformat() if dt else None


def _message(e: ValidationError) -> str:
    first = e.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    msg = first["msg"].removeprefix("Value error, ")
    return msg if first["type"] == "value_error" else f"{where}: {msg}"


def register_calendar_routes(app: FastAPI, engine, staff, db, cfg: Settings) -> None:
    clock = engine.deps.clock

    def tenant_of(s: Session, ctx: StaffCtx) -> m.Tenant:
        return s.get(m.Tenant, ctx.tenant_id)

    def view(s: Session, t: m.Tenant) -> dict:
        now = clock()
        sched = load(t.calendar)
        counts = dict(
            s.execute(
                select(m.Slot.status, func.count())
                .where(
                    m.Slot.tenant_id == t.tenant_id,
                    m.Slot.starts_at > now,
                    m.Slot.starts_at < now + timedelta(days=sched.horizon_days + 1),
                )
                .group_by(m.Slot.status)
            ).all()
        )
        n_busy = s.scalar(
            select(func.count())
            .select_from(m.CalendarBusy)
            .where(m.CalendarBusy.tenant_id == t.tenant_id, m.CalendarBusy.ends_at > now)
        )
        clashing = s.scalar(
            select(func.count())
            .select_from(m.Visit)
            .join(m.Slot, (m.Slot.tenant_id == m.Visit.tenant_id) & (m.Slot.id == m.Visit.slot_id))
            .join(
                m.CalendarBusy,
                (m.CalendarBusy.tenant_id == m.Slot.tenant_id)
                & (m.CalendarBusy.starts_at < m.Slot.ends_at)
                & (m.CalendarBusy.ends_at > m.Slot.starts_at),
            )
            .where(
                m.Visit.tenant_id == t.tenant_id,
                m.Visit.status == VisitStatus.CONFIRMED.value,
                m.Slot.starts_at > now,
            )
        )
        return {
            "schedule": sched.as_json(),
            "days": list(DAYS),
            "feed_path": (
                f"/v1/calendar/{t.tenant_id}/{t.calendar_feed_token}.ics"
                if t.calendar_feed_token
                else None
            ),
            "busy": {
                "connected": bool(t.calendar_busy_url),
                "last_checked": _iso(t.calendar_busy_checked_at),
                "error": t.calendar_busy_error,
                "busy_times_ahead": n_busy or 0,
                "confirmed_visits_in_busy_times": clashing or 0,
            },
            "slots_ahead": {
                "open": counts.get(SlotStatus.FREE.value, 0),
                "closed": counts.get(SlotStatus.BLOCKED.value, 0),
                "taken": counts.get(SlotStatus.BOOKED.value, 0)
                + counts.get(SlotStatus.HELD.value, 0),
            },
        }

    @app.get("/v1/staff/calendar")
    def get_calendar(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        return view(s, tenant_of(s, ctx))

    @app.post("/v1/staff/calendar")
    def save_calendar(body: dict, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        try:
            sched = Schedule.model_validate(body)
        except ValidationError as e:
            raise ApiError(422, "invalid_schedule", _message(e)) from e
        t = tenant_of(s, ctx)
        t.calendar = sched.as_json()
        changed = sync_tenant(s, ctx.tenant_id, clock(), reconcile=True)
        s.commit()
        return {**view(s, t), "changed": {k: int(v) for k, v in changed.items()}}

    @app.post("/v1/staff/calendar/feed-link")
    def new_feed_link(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        t = tenant_of(s, ctx)
        t.calendar_feed_token = secrets.token_urlsafe(24)
        s.commit()
        return view(s, t)

    @app.post("/v1/staff/calendar/busy-url")
    def set_busy_url(body: dict, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        t = tenant_of(s, ctx)
        url = body.get("url")
        now = clock()
        if not url:  # disconnect: forget their times and open what they had closed
            t.calendar_busy_url = t.calendar_busy_error = t.calendar_busy_checked_at = None
            s.query(m.CalendarBusy).filter(m.CalendarBusy.tenant_id == t.tenant_id).delete()
            sync_tenant(s, t.tenant_id, now, reconcile=True)
            s.commit()
            return {**view(s, t), "result": None}
        try:
            t.calendar_busy_url = clean_url(str(url))
            result = busy_mod.refresh_busy(s, t, now)
        except BusyError as e:
            s.rollback()  # an address we cannot read is not saved
            raise ApiError(422, "calendar_unreadable", str(e)) from e
        s.commit()
        return {**view(s, t), "result": result}

    @app.post("/v1/staff/calendar/busy-refresh")
    def refresh_now(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        t = tenant_of(s, ctx)
        if not t.calendar_busy_url:
            raise ApiError(409, "no_calendar", "Connect your calendar first.")
        try:
            result = busy_mod.refresh_busy(s, t, clock())
        except BusyError as e:
            s.commit()  # keep the "last problem" note
            raise ApiError(422, "calendar_unreadable", str(e)) from e
        s.commit()
        return {**view(s, t), "result": result}

    @app.get("/v1/calendar/{tenant_id}/{token}.ics")
    def feed(tenant_id: str, token: str, s: Session = Depends(db)):
        t = s.get(m.Tenant, tenant_id)
        stored = t.calendar_feed_token if t else None
        if not stored or not hmac.compare_digest(stored.encode(), token.encode()):
            raise ApiError(404, "not_found", "Not found.")  # same answer for every failure
        now = clock()
        rows = s.execute(
            select(m.Visit, m.Slot, m.Project.name, m.Lead.name)
            .join(m.Slot, (m.Slot.tenant_id == m.Visit.tenant_id) & (m.Slot.id == m.Visit.slot_id))
            .join(
                m.Project,
                (m.Project.tenant_id == m.Slot.tenant_id) & (m.Project.id == m.Slot.project_id),
            )
            .join(m.Lead, (m.Lead.tenant_id == m.Visit.tenant_id) & (m.Lead.id == m.Visit.lead_id))
            .where(
                m.Visit.tenant_id == tenant_id,
                m.Visit.status.in_(
                    [VisitStatus.CONFIRMED.value, VisitStatus.PENDING_APPROVAL.value]
                ),
                m.Slot.starts_at > now - timedelta(days=7),
            )
            .order_by(m.Slot.starts_at)
        ).all()
        events = [
            VisitEvent(
                visit_id=v.id,
                starts_at=slot.starts_at,
                ends_at=slot.ends_at,
                project=pname,
                buyer_first_name=(lname or "").split(" ")[0],
                confirmed=v.status == VisitStatus.CONFIRMED.value,
                link=f"{cfg.dashboard_url.rstrip('/')}/staff/visits",
            )
            for v, slot, pname, lname in rows
        ]
        return Response(
            build_feed(events, f"{t.name} site visits", now),
            media_type="text/calendar; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
