from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    """进程内滑动窗口限流；单实例部署足够，水平扩展需换 Redis。"""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        if limit <= 0:
            return True
        with self._lock:
            events = self._prune(key, window_seconds)
            if len(events) >= limit:
                return False
            events.append(time.monotonic())
            return True

    def is_blocked(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        if limit <= 0:
            return False
        with self._lock:
            return len(self._prune(key, window_seconds)) >= limit

    def hit(self, key: str, window_seconds: float = 60.0) -> None:
        with self._lock:
            self._prune(key, window_seconds).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def _prune(self, key: str, window_seconds: float) -> deque[float]:
        events = self._events[key]
        now = time.monotonic()
        while events and now - events[0] > window_seconds:
            events.popleft()
        return events
