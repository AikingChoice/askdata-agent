from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

SWEEP_THRESHOLD = 1000


class RateLimiter:
    """进程内滑动窗口限流；单实例部署足够，水平扩展需换 Redis。"""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        if limit <= 0:
            return True
        with self._lock:
            if len(self._events) > SWEEP_THRESHOLD:
                self._sweep(window_seconds)
            events = self._prune(key, window_seconds)
            if len(events) >= limit:
                return False
            events.append(time.monotonic())
            return True

    def is_blocked(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        if limit <= 0:
            return False
        with self._lock:
            if len(self._events) > SWEEP_THRESHOLD:
                self._sweep(window_seconds)
            return len(self._prune(key, window_seconds)) >= limit

    def _sweep(self, window_seconds: float) -> None:
        """清理整条空闲的 key，防止 key 数量随 IP/用户无限增长。

        注意：不能在 _prune 里直接 pop，因为调用方随后还要往返回的 deque 上
        append；key 被移除后 append 会落到孤儿 deque 上，导致下一次请求被当成
        全新窗口，限流彻底失效。所以只在整条 key 已空闲时才回收。
        """
        now = time.monotonic()
        stale = [
            key
            for key, events in self._events.items()
            if not events or now - events[-1] > window_seconds
        ]
        for key in stale:
            self._events.pop(key, None)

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
