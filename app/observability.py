from __future__ import annotations

import json
import os
import time
import uuid
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRACE_PATH = Path(os.getenv("TRACE_LOG_PATH", str(ROOT / "data" / "traces.jsonl")))


def log_trace(question: str, result: dict) -> str:
    trace_id = uuid.uuid4().hex
    analysis = result.get("analysis") or {}
    record = {
        "trace_id": trace_id,
        "ts": time.time(),
        "session_id": result.get("session_id", ""),
        "question": question[:300],
        "resolved_question": result.get("resolved_question", "")[:300],
        "route": result.get("route"),
        "analysis": analysis,
        "metric_keys": result.get("metric_keys", []),
        "selected_tables": result.get("selected_tables", []),
        "sql": result.get("sql"),
        "guard_ok": result.get("guard_ok"),
        "guard_reason": result.get("guard_reason", ""),
        "caliber_issues": result.get("caliber_issues", []),
        "row_count": result.get("row_count", 0),
        "attempts": result.get("attempts", 0),
        "trace": result.get("trace", []),
        "spans": result.get("spans", []),
        "usage": result.get("usage", {}),
        "latency_ms": result.get("latency_ms", 0),
        "error": result.get("error"),
    }
    if result.get("route") == "refuse" and analysis.get("reason") == "pii":
        record["question"] = "[redacted]"
    try:
        TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with TRACE_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return trace_id


def recent_traces(limit: int = 20) -> list[dict]:
    if not TRACE_PATH.exists():
        return []
    with TRACE_PATH.open("r", encoding="utf-8") as handle:
        lines = deque(handle, maxlen=max(1, min(limit, 200)))
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(records))
