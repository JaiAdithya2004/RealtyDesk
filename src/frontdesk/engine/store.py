from sqlalchemy.orm import Session

from frontdesk.db.models import Message


def add_message(
    db: Session,
    tenant_id: str,
    thread_id: str,
    role: str,
    content: str,
    lang: str | None = None,
    meta: dict | None = None,
) -> int:
    m = Message(
        tenant_id=tenant_id,
        thread_id=thread_id,
        role=role,
        content=content,
        lang=lang,
        meta=meta or {},
    )
    db.add(m)
    db.flush()
    return m.id
