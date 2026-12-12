"""End-to-end smoke test against the REAL database (DATABASE_URL / Supabase).

Runs a scripted booking conversation with a fake LLM, 'restarts' the engine,
approves as staff, then re-seeds to put demo data back. Needs no API key.
    docker compose --profile dev run --rm app python scripts/smoke_engine.py
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from frontdesk.config import get_settings
from frontdesk.db.models import Slot
from frontdesk.db.session import make_engine
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.llm import FakeLLM
from frontdesk.engine.schemas import Critique, Slots, ToolDecision, Understanding
from frontdesk.engine.service import Engine
from frontdesk.seed import load

T = "aarav_realty"


def main() -> None:
    s = get_settings()
    db = make_engine(s.sqlalchemy_url)
    now = datetime.now(UTC)
    load.run(db, now)  # fresh, in-the-future slots
    with Session(db) as ses:
        slot_id = ses.scalars(
            select(Slot.id)
            .where(Slot.tenant_id == T, Slot.status == "free")
            .order_by(Slot.starts_at)
        ).first()

    llm = FakeLLM()
    llm.queue(
        Understanding,
        Understanding(
            intent="schedule_visit",
            slots=Slots(name="Smoke Test", phone="9876543210", slot_id=slot_id),
        ),
    )
    llm.queue(
        ToolDecision,
        ToolDecision(action="call", tool="hold_visit", args={"slot_id": slot_id}),
        ToolDecision(action="finish"),
    )
    llm.queue(str, "Requested - our team will confirm.")
    llm.queue(Critique, Critique(ok=True))

    saver = make_checkpointer(s.database_url, max_size=2)
    eng = Engine(Deps(lambda: Session(db), llm, lambda: datetime.now(UTC)), saver)
    conv = "smoke" + uuid.uuid4().hex[:8]
    tid = f"{T}:{conv}"
    r = eng.handle_message(T, conv, "book me a visit")
    print("turn 1:", r.status, "|", r.reply)
    assert r.status == "awaiting_approval"
    close_checkpointer(saver)

    saver2 = make_checkpointer(s.database_url, max_size=2)  # simulated restart
    eng2 = Engine(Deps(lambda: Session(db), FakeLLM(), lambda: datetime.now(UTC)), saver2)
    assert eng2.pending_interrupt(tid), "interrupt did not survive restart"
    r2 = eng2.resume_approval(T, tid, approved=True, staff_id="smoke_staff")
    print("resumed:", r2.status, "|", r2.reply)
    assert r2.status == "ok" and "confirmed" in r2.reply
    close_checkpointer(saver2)

    with db.connect() as c:
        print(
            "checkpoint tables:",
            sorted(
                x[0]
                for x in c.execute(
                    text("select tablename from pg_tables where schemaname='checkpoints'")
                )
            ),
        )
        print(
            "checkpoint tables in public:",
            c.execute(
                text(
                    "select count(*) from pg_tables where schemaname='public' and tablename like 'checkpoint%'"
                )
            ).scalar(),
        )
        c.execute(
            text("delete from checkpoints.checkpoint_writes where thread_id = :t"), {"t": tid}
        )
        c.execute(text("delete from checkpoints.checkpoint_blobs where thread_id = :t"), {"t": tid})
        c.execute(text("delete from checkpoints.checkpoints where thread_id = :t"), {"t": tid})
        c.commit()
    load.run(db, datetime.now(UTC))  # restore pristine demo data
    print("SMOKE OK")


if __name__ == "__main__":
    main()
