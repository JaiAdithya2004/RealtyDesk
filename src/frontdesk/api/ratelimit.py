"""Rate limiting. In-memory sliding window now; the interface is what a Redis-backed
limiter will implement later (same `hit` signature), so the API never changes."""

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Protocol


class RateLimiter(Protocol):
    def hit(self, key: str, limit: int, window: float = 60.0) -> tuple[bool, int]:
        """Record one request. Returns (allowed, retry_after_seconds)."""
        ...


class SlidingWindowLimiter:
    _SWEEP_EVERY = 1000

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._n = 0

    def hit(self, key: str, limit: int, window: float = 60.0) -> tuple[bool, int]:
        now = self._clock()
        with self._lock:
            self._n += 1
            if self._n % self._SWEEP_EVERY == 0:
                self._sweep(now, window)
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                return False, max(1, int(q[0] + window - now) + 1)
            q.append(now)
            return True, 0

    def _sweep(self, now: float, window: float) -> None:
        for k in [k for k, q in self._hits.items() if not q or q[-1] <= now - window]:
            del self._hits[k]
