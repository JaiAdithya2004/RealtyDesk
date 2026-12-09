"""Shared plumbing for tools.

Tools are plain Python (no LLM inside). They take a SQLAlchemy Session (the
caller owns the transaction), a tenant_id, and return a ToolResult whose
`as_of` is the OLDEST timestamp behind the data, plus a `stale` flag measured
against the tenant's staleness limit.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from frontdesk.db.models import Tenant


class ToolResult[T](BaseModel):
    ok: bool = True
    data: T | None = None
    error_code: str | None = None
    message: str | None = None
    as_of: datetime | None = None
    stale: bool = False


def success(data: Any, as_of: datetime | None = None, stale: bool = False) -> ToolResult:
    return ToolResult(ok=True, data=data, as_of=as_of, stale=stale)


def failure(code: str, message: str) -> ToolResult:
    return ToolResult(ok=False, error_code=code, message=message)


def utc(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(UTC)


def staleness_hours(db: Session, tenant_id: str) -> int | None:
    return db.scalar(select(Tenant.staleness_hours).where(Tenant.tenant_id == tenant_id))


def is_stale(as_of: datetime, now: datetime, hours: int) -> bool:
    return now - as_of > timedelta(hours=hours)
