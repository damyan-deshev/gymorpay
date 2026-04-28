from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, *, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        limit = max(1, int(limit))
        window = max(1, int(window_seconds))
        now = time.monotonic()

        with self._lock:
            dq = self._events[key]
            cutoff = now - window
            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(1, int(window - (now - dq[0])) + 1)
                return False, retry_after

            dq.append(now)
            return True, 0
