"""A company connects its own Gmail and Google Calendar (through Composio).

GET    /v1/staff/integrations                 what can be connected and what is
POST   /v1/staff/integrations/{kind}/connect  start; returns the page to send the person to
POST   /v1/staff/integrations/{kind}/disconnect  disconnect
POST   /v1/staff/integrations/calendar/sync   push confirmed visits to the calendar now

kind is "gmail" or "calendar". Connecting and disconnecting are for administrators.
"""

from fastapi import Depends, FastAPI
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, StaffCtx
from frontdesk.config import Settings
from frontdesk.notifications import integrations as ig

LABELS = {"gmail": "Gmail", "calendar": "Google Calendar"}


def register_integration_routes(app: FastAPI, engine, staff, db, cfg: Settings) -> None:
    clock = engine.deps.clock
    api = ig.Composio(cfg.composio_api_key) if cfg.composio_api_key else None

    def admin(ctx: StaffCtx = Depends(staff)) -> StaffCtx:
        if ctx.role != "admin":
            raise ApiError(403, "admin_only", "Only a company administrator can do this.")
        return ctx

    def need_api() -> ig.Composio:
        if api is None:
            raise ApiError(409, "not_available", "Connections are not switched on for this server.")
        return api

    def kind_ok(kind: str) -> str:
        if kind not in ig.KINDS:
            raise ApiError(404, "not_found", "Unknown connection.")
        return kind

    @app.get("/v1/staff/integrations")
    def overview(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        if api is not None:
            ig.refresh(s, api, ctx.tenant_id, clock())
            s.commit()
        offered = ig.available(cfg)
        out = {}
        for kind in ig.KINDS:
            c = ig.get_connection(s, ctx.tenant_id, kind)
            out[kind] = {
                "label": LABELS[kind],
                "available": offered[kind],
                "status": c.status if c else "not_connected",
                "connected_at": c.connected_at.isoformat() if c and c.connected_at else None,
            }
        return {"integrations": out, "can_change": ctx.role == "admin"}

    @app.post("/v1/staff/integrations/{kind}/connect")
    def connect(kind: str, ctx: StaffCtx = Depends(admin), s: Session = Depends(db)):
        api_ = need_api()
        callback = f"{cfg.dashboard_url.rstrip('/')}/staff/integrations?connected={kind_ok(kind)}"
        try:
            url = ig.start_connect(s, api_, cfg, ctx.tenant_id, kind, callback)
        except ig.IntegrationError as e:
            raise ApiError(409, "not_available", str(e)) from None
        s.commit()
        return {"url": url}

    @app.post("/v1/staff/integrations/{kind}/disconnect")
    def disconnect(kind: str, ctx: StaffCtx = Depends(admin), s: Session = Depends(db)):
        ig.disconnect(s, need_api(), ctx.tenant_id, kind_ok(kind))
        s.commit()
        return {"status": "not_connected"}

    @app.post("/v1/staff/integrations/calendar/sync")
    def sync(ctx: StaffCtx = Depends(admin), s: Session = Depends(db)):
        api_ = need_api()
        if ig.active_connection(s, ctx.tenant_id, "calendar") is None:
            raise ApiError(409, "not_connected", "Connect Google Calendar first.")
        result = ig.sync_calendar(s, api_, ctx.tenant_id, clock())
        s.commit()
        return result
