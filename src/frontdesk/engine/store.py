from sqlalchemy.orm import Session

from frontdesk.db.models import GuardEvent, Message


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


def record_guard_event(
    db: Session,
    tenant_id: str,
    thread_id: str,
    guard: str,
    stage: str,
    action: str,
    detail: dict | None = None,
) -> None:
    db.add(
        GuardEvent(
            tenant_id=tenant_id,
            thread_id=thread_id,
            guard=guard,
            stage=stage,
            action=action,
            detail=detail or {},
        )
    )
