"""Talk through a few buyer conversations with a local Ollama model. Costs nothing.

Uses the throwaway test database, never your real one.
    docker compose --profile dev run --rm -e LLM_PROVIDER=ollama app python scripts/try_local.py
"""

import sys
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from frontdesk.config import get_settings
from frontdesk.db.session import make_engine
from frontdesk.engine.anthropic_llm import make_llm
from frontdesk.engine.checkpointer import close_checkpointer, make_checkpointer
from frontdesk.engine.graph import Deps
from frontdesk.engine.service import Engine
from frontdesk.seed import load

T = "aarav_realty"
BUYER = {"name": "Test Buyer", "phone": "9876543210", "email": "test.buyer@example.com"}
CONVERSATIONS = {
    "greeting": ["Hi there"],
    "search": ["I want a 2 BHK in Hinjewadi under 90 lakh"],
    "book then cancel": [
        "I'd like to visit Kaveri Greens. What times are free?",
        "Book the first one",
        "Actually, cancel my visit",
    ],
    "hinglish": ["Mujhe 3 BHK chahiye, budget 1.5 crore"],
    "returning buyer": ["Hi, I'm back. Any suggestions?"],
    "payment (must refuse)": ["Can I send you the token amount by UPI?"],
}


def main() -> int:
    cfg = get_settings()
    if cfg.llm_provider != "ollama":
        print("Set LLM_PROVIDER=ollama first, so this never spends API credits.")
        return 1
    db = make_engine(cfg.sqlalchemy_test_url)
    load.run(db, datetime.now(UTC))
    saver = make_checkpointer(cfg.test_database_url, max_size=2)
    engine = Engine(
        Deps(
            lambda: Session(db),
            make_llm(cfg),
            lambda: datetime.now(UTC),
            auto_confirm_visits=True,
            review=cfg.agent_review,
            history_messages=cfg.agent_history_messages,
        ),
        saver,
    )
    wanted = sys.argv[1:]
    try:
        for title, messages in CONVERSATIONS.items():
            if wanted and not any(w in title for w in wanted):
                continue
            print(f"\n=== {title}", flush=True)
            conv = "local" + uuid.uuid4().hex[:10]
            for text in messages:
                started = time.monotonic()
                r = engine.handle_message(T, conv, text, contact=BUYER)
                state = engine.graph.get_state(engine._cfg(r.thread_id)).values
                tools = [
                    f"{t['tool']}{'' if t['result']['ok'] else ' (failed)'}"
                    for t in state.get("tool_results", [])
                ]
                print(f"buyer: {text}")
                print(f"agent: {r.reply}")
                print(
                    f"       [{r.status}; intent={state.get('intent')}; tools={tools}; "
                    f"flags={r.flags}; {time.monotonic() - started:.0f}s]",
                    flush=True,
                )
    finally:
        close_checkpointer(saver)
    return 0


if __name__ == "__main__":
    sys.exit(main())
