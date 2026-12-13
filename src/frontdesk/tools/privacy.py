"""request_data_deletion: the buyer asked, in chat, for their data to be deleted.

This only starts the countdown (recorded, follow-ups stop, the chat pauses); the data is
erased by `frontdesk.privacy.erase` by the due date. It can be cancelled before then, so a
mistaken request is harmless. The model cannot choose whose data: the chat is fixed by
the engine.
"""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy.orm import Session

from frontdesk.common.timeutil import IST
from frontdesk.config import get_settings
from frontdesk.privacy.erase import request_chat
from frontdesk.tools._common import success, utc


class DeletionData(BaseModel):
    requested: bool
    due_date: str  # the latest day we will have deleted it, YYYY-MM-DD
    days: int


def request_data_deletion(db: Session, tenant_id: str, thread_id: str, now: datetime | None = None):
    cfg = get_settings()
    req = request_chat(db, tenant_id, thread_id, "agent", utc(now), cfg)
    return success(
        DeletionData(
            requested=True,
            due_date=req.due_at.astimezone(IST).date().isoformat(),
            days=cfg.deletion_days,
        )
    )
