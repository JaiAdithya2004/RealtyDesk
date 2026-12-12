"""Which step a chat is on right now, so the buyer's screen can say what is happening.

Kept in memory and best effort: it holds only a step name (never any text from the chat),
it is forgotten after a short time, and if the server restarts or runs several copies the
page simply falls back to "typing…".
"""

import threading
import time

# graph node -> what the buyer sees (the words themselves live in the web app)
STAGES = {
    "understand": "reading",
    "tool_think": "planning",
    "tool_act": "lookup",
    "compose": "writing",
    "reflect": "checking",
}
_KEEP_SECONDS = 180.0


class Progress:
    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._now: dict[str, tuple[str, float]] = {}

    def set(self, thread_id: str | None, stage: str) -> None:
        if not thread_id:
            return
        t = self._clock()
        with self._lock:
            self._now[thread_id] = (stage, t)
            if len(self._now) > 256:  # forget finished or abandoned chats
                self._now = {k: v for k, v in self._now.items() if t - v[1] < _KEEP_SECONDS}

    def get(self, thread_id: str) -> str | None:
        with self._lock:
            v = self._now.get(thread_id)
        return v[0] if v and self._clock() - v[1] < _KEEP_SECONDS else None

    def clear(self, thread_id: str) -> None:
        with self._lock:
            self._now.pop(thread_id, None)
