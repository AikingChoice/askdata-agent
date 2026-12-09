from __future__ import annotations

import threading
from collections import defaultdict


class OpsMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests: dict[tuple[str, str, str], int] = defaultdict(int)
        self._asks: dict[tuple[str, str], int] = defaultdict(int)
        self._ask_ms_sum = 0
        self._ask_ms_count = 0
        self._logins: dict[str, int] = defaultdict(int)

    def record_request(self, method: str, path: str, status: int, ms: int) -> None:
        with self._lock:
            self._requests[(method, path, str(status))] += 1

    def record_ask(self, route: str, ok: bool, ms: int) -> None:
        with self._lock:
            self._asks[(route, "ok" if ok else "error")] += 1
            self._ask_ms_sum += int(ms)
            self._ask_ms_count += 1

    def record_login(self, result: str) -> None:
        with self._lock:
            self._logins[result] += 1

    def render(self) -> str:
        lines = [
            "# HELP askdata_http_requests_total HTTP requests",
            "# TYPE askdata_http_requests_total counter",
        ]
        with self._lock:
            for (method, path, status), value in sorted(self._requests.items()):
                lines.append(
                    f'askdata_http_requests_total{{method="{method}",path="{path}",status="{status}"}} {value}'
                )
            lines.append("# HELP askdata_ask_total Ask requests by route")
            lines.append("# TYPE askdata_ask_total counter")
            for (route, result), value in sorted(self._asks.items()):
                lines.append(
                    f'askdata_ask_total{{route="{route}",result="{result}"}} {value}'
                )
            lines.append("# TYPE askdata_ask_latency_ms summary")
            lines.append(f"askdata_ask_latency_ms_sum {self._ask_ms_sum}")
            lines.append(f"askdata_ask_latency_ms_count {self._ask_ms_count}")
            for result, value in sorted(self._logins.items()):
                lines.append(f'askdata_login_total{{result="{result}"}} {value}')
        return "\n".join(lines) + "\n"
