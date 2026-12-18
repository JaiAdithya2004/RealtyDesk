"""Lead export for staff.

GET /v1/staff/export/leads?format=csv|crm&status=&band=

  csv  every field we hold, plain column names, for a spreadsheet.
  crm  the column names HubSpot and Zoho recognise on import (First Name, Last Name,
       Email, Phone Number, Lead Status, ...), so it can be mapped in one click.

Only the signed-in company's own leads. Every export is logged (who, how many) because
it carries personal details. Cells that a spreadsheet could run as a formula are
neutralised, since a buyer chose some of this text.
"""

import csv
import io
import logging
import re
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, Query
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.api.auth import StaffCtx
from frontdesk.db.models import DeletionRequest, Lead, Visit
from frontdesk.scoring import band

log = logging.getLogger("frontdesk.export")

MAX_ROWS = 10_000
_PLAIN_NUMBER = re.compile(r"^[+-]?[\d\s().-]+$")
CRM_OUTCOME = {"bought": "Won", "lost": "Lost", "deciding": "Still deciding"}
CRM_STATUS = {
    "new": "New",
    "qualified": "Qualified",
    "visit_booked": "Site visit booked",
    "handoff": "Needs a person",
    "closed": "Closed",
}


def safe_cell(value) -> str:
    """Text a spreadsheet will show as text, never run as a formula."""
    if value is None:
        return ""
    s = str(value)
    if s and (
        s[0] in "=@\t\r" or (s[0] in "+-" and not _PLAIN_NUMBER.match(s))
    ):  # "+91 98..." is a phone number, "-2+3" or "+cmd|..." is not
        return "'" + s
    return s


def _budget(lead: Lead) -> str:
    lo, hi = lead.budget_min_inr, lead.budget_max_inr
    if lo and hi:
        return f"{lo} to {hi} INR"
    if hi:
        return f"up to {hi} INR"
    if lo:
        return f"from {lo} INR"
    return ""


def _csv_time(dt) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M") if dt else ""


def lead_csv(leads: list[Lead], visit_counts: dict[int, int], crm: bool) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    if crm:
        w.writerow(
            [
                "First Name",
                "Last Name",
                "Email",
                "Phone Number",
                "Lead Status",
                "Lead Source",
                "Lead Score",
                "Preferred Language",
                "Description",
                "Created Date",
            ]
        )
        for ld in leads:
            first, _, last = (ld.name or "").strip().partition(" ")
            note = "; ".join(
                x
                for x in (
                    f"{ld.bhk} BHK" if ld.bhk else "",
                    f"budget {_budget(ld)}" if _budget(ld) else "",
                    f"area {ld.locality_pref}" if ld.locality_pref else "",
                    f"timeline {ld.timeline}" if ld.timeline else "",
                    f"{visit_counts.get(ld.id, 0)} site visit(s)"
                    if visit_counts.get(ld.id)
                    else "",
                )
                if x
            )
            w.writerow(
                [
                    safe_cell(first or "Unknown"),
                    safe_cell(last or "-"),
                    safe_cell(ld.email),
                    safe_cell(ld.phone),
                    CRM_OUTCOME.get(ld.outcome or "", CRM_STATUS.get(ld.status, ld.status)),
                    "RealtyDesk chat",
                    ld.score if ld.score is not None else "",
                    ld.lang,
                    safe_cell(note),
                    _csv_time(ld.created_at),
                ]
            )
    else:
        w.writerow(
            [
                "id",
                "name",
                "phone",
                "email",
                "language",
                "bhk",
                "budget_min_inr",
                "budget_max_inr",
                "locality",
                "timeline",
                "status",
                "score",
                "band",
                "score_reasons",
                "site_visits",
                "outcome",
                "outcome_note",
                "created_at_utc",
                "updated_at_utc",
            ]
        )
        for ld in leads:
            reasons = "; ".join(
                f"{r.get('label')} ({r.get('points'):+d})" for r in ld.score_reasons or []
            )
            w.writerow(
                [
                    ld.id,
                    safe_cell(ld.name),
                    safe_cell(ld.phone),
                    safe_cell(ld.email),
                    ld.lang,
                    ld.bhk or "",
                    ld.budget_min_inr or "",
                    ld.budget_max_inr or "",
                    safe_cell(ld.locality_pref),
                    safe_cell(ld.timeline),
                    ld.status,
                    ld.score if ld.score is not None else "",
                    band(ld.score) or "",
                    safe_cell(reasons),
                    visit_counts.get(ld.id, 0),
                    ld.outcome or "",
                    safe_cell(ld.outcome_note),
                    _csv_time(ld.created_at),
                    _csv_time(ld.updated_at),
                ]
            )
    return out.getvalue()


def register_export_routes(app: FastAPI, staff, db) -> None:
    @app.get("/v1/staff/export/leads")
    def export_leads(
        format: str = Query("csv", pattern="^(csv|crm)$"),
        status: str | None = Query(None, max_length=32),
        band_filter: str | None = Query(None, alias="band", pattern="^(hot|warm|cold)$"),
        ctx: StaffCtx = Depends(staff),
        s: Session = Depends(db),
    ):
        q = select(Lead).where(Lead.tenant_id == ctx.tenant_id)
        if status:
            q = q.where(Lead.status == status)
        asked_to_delete = select(DeletionRequest.thread_id).where(
            DeletionRequest.tenant_id == ctx.tenant_id,
            DeletionRequest.status == "pending",
            DeletionRequest.thread_id.is_not(None),
        )
        q = q.where(
            Lead.thread_id.not_in(asked_to_delete)
        )  # someone who asked us to delete their data
        rows = s.scalars(q.order_by(Lead.id).limit(MAX_ROWS)).all()
        if band_filter:
            rows = [r for r in rows if band(r.score) == band_filter]
        counts = dict(
            s.execute(
                select(Visit.lead_id, func.count())
                .where(Visit.tenant_id == ctx.tenant_id, Visit.status == "confirmed")
                .group_by(Visit.lead_id)
            ).all()
        )
        log.info(
            "lead export",
            extra={
                "tenant": ctx.tenant_id,
                "staff": ctx.staff_id,
                "rows": len(rows),
                "fmt": format,
            },
        )
        body = "\ufeff" + lead_csv(
            rows, counts, crm=(format == "crm")
        )  # BOM: Excel reads ₹ and Hindi
        name = f"leads-{ctx.tenant_id}-{datetime.now(UTC):%Y%m%d}.csv"
        return Response(
            body,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "Cache-Control": "no-store",
            },
        )
