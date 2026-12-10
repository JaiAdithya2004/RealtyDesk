"""Routes the web app needs for a firm's own data.

    Buyer:  GET  /v1/site                         firm name + whether any data is sample data
    Staff:  GET  /v1/staff/inventory              projects and unit counts
            POST /v1/staff/inventory/import       validate (and optionally apply) a CSV
            GET  /v1/staff/documents              indexed knowledge-base documents
            POST /v1/staff/documents              check (and optionally index) one file

The tenant always comes from the credential, never from the request body. Both uploads
default to a dry run: nothing is written unless `apply` is true.
"""

import base64
import binascii
import tempfile
from pathlib import Path

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontdesk.api.auth import ApiError, BuyerCtx, StaffCtx
from frontdesk.db.enums import DataSource
from frontdesk.db.models import KbChunk, KbDocument, Project, Tenant, Unit
from frontdesk.importer.inventory import apply_inventory, parse_inventory
from frontdesk.rag.files import SUFFIXES, load_file
from frontdesk.rag.ingest import ingest

MAX_CSV_CHARS = 2_000_000
MAX_FILE_BYTES = 5_000_000
MAX_ISSUES = 200


class ImportIn(BaseModel):
    csv: str = Field(min_length=1, max_length=MAX_CSV_CHARS)
    apply: bool = False
    with_slots: bool = True
    source: DataSource | None = None


class DocumentIn(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=1, max_length=MAX_FILE_BYTES * 4 // 3 + 8)
    project: str | None = Field(None, max_length=200)
    apply: bool = False


def register_data_routes(app: FastAPI, engine, buyer, staff, db) -> None:
    @app.get("/v1/site")
    def site(ctx: BuyerCtx = Depends(buyer), s: Session = Depends(db)):
        name = s.scalar(select(Tenant.name).where(Tenant.tenant_id == ctx.tenant_id))
        sample = s.scalar(
            select(func.count())
            .select_from(Unit)
            .where(Unit.tenant_id == ctx.tenant_id, Unit.data_source == DataSource.SAMPLE.value)
        )
        return {"name": name, "sample_data": bool(sample)}

    @app.get("/v1/staff/inventory")
    def inventory(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        rows = s.execute(
            select(
                Project,
                func.count(Unit.id),
                func.count(Unit.id).filter(Unit.status == "available"),
            )
            .outerjoin(
                Unit, (Unit.tenant_id == Project.tenant_id) & (Unit.project_id == Project.id)
            )
            .where(Project.tenant_id == ctx.tenant_id)
            .group_by(Project.id)
            .order_by(Project.name)
        ).all()
        return {
            "projects": [
                {
                    "id": p.id,
                    "name": p.name,
                    "city": p.city,
                    "locality": p.locality,
                    "rera_id": p.rera_id,
                    "data_source": p.data_source,
                    "as_of": p.as_of.isoformat(),
                    "units": total,
                    "available": available,
                }
                for p, total, available in rows
            ]
        }

    @app.post("/v1/staff/inventory/import")
    def import_inventory(body: ImportIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        now = engine.deps.clock()
        parsed = parse_inventory(
            body.csv, today=now.date(), default_source=body.source.value if body.source else None
        )
        summary = None
        if body.apply:
            if parsed.errors:
                raise ApiError(422, "file_has_errors", "Fix the errors before importing.")
            summary = apply_inventory(s, ctx.tenant_id, parsed, now, with_slots=body.with_slots)
            s.commit()
        issues = sorted(parsed.issues, key=lambda i: (i.level != "error", i.line))
        return {
            "rows_read": parsed.rows_read,
            "projects": len(parsed.projects),
            "units": len(parsed.units),
            "errors": len(parsed.errors),
            "warnings": len(parsed.warnings),
            "issues": [vars(i) for i in issues[:MAX_ISSUES]],
            "applied": vars(summary) if summary else None,
        }

    @app.get("/v1/staff/documents")
    def documents(ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        rows = s.execute(
            select(KbDocument, func.count(KbChunk.id))
            .outerjoin(
                KbChunk,
                (KbChunk.tenant_id == KbDocument.tenant_id)
                & (KbChunk.document_id == KbDocument.id),
            )
            .where(KbDocument.tenant_id == ctx.tenant_id)
            .group_by(KbDocument.id)
            .order_by(KbDocument.title)
        ).all()
        return {
            "documents": [
                {
                    "slug": d.slug,
                    "title": d.title,
                    "project": d.project_name,
                    "chunks": n,
                    "updated_at": d.updated_at.isoformat(),
                }
                for d, n in rows
            ]
        }

    @app.post("/v1/staff/documents")
    def upload_document(body: DocumentIn, ctx: StaffCtx = Depends(staff), s: Session = Depends(db)):
        name = Path(body.filename.replace("\\", "/")).name  # never trust a path from a client
        if Path(name).suffix.lower() not in SUFFIXES:
            raise ApiError(415, "unsupported_file", "Upload a .pdf, .md or .txt file.")
        try:
            data = base64.b64decode(body.content_base64, validate=True)
        except binascii.Error:
            raise ApiError(400, "invalid_request", "content_base64 is not valid base64.") from None
        if len(data) > MAX_FILE_BYTES:
            raise ApiError(413, "file_too_large", "Files are limited to 5 MB.")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_bytes(data)
            res = load_file(path, Path(tmp), body.project or None)
        if res.doc is None:
            raise ApiError(422, "unreadable_file", "; ".join(res.errors))
        stats = None
        if body.apply:
            embedder = engine.deps.embedder
            if embedder is None:
                raise ApiError(503, "embeddings_unavailable", "Document search is not configured.")
            try:
                stats = ingest(s, embedder, ctx.tenant_id, [res.doc], engine.deps.clock())
            except Exception as e:
                s.rollback()
                raise ApiError(
                    502, "embedding_failed", f"Could not index the file ({type(e).__name__})."
                ) from None
            s.commit()
        return {
            "title": res.doc.title,
            "project": res.doc.project_name,
            "sections": len(res.doc.sections),
            "warnings": res.warnings,
            "prices_masked": res.prices_masked_at_search,
            "indexed": stats,
        }
