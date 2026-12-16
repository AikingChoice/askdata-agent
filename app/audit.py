from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

COLUMNS = (
    "id",
    "ts",
    "user",
    "role",
    "action",
    "ip",
    "question",
    "resolved_question",
    "route",
    "sql",
    "row_count",
    "latency_ms",
    "error",
    "detail",
)


class AuditStore:
    def __init__(self, path: Path, retention_days: int = 180):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.retention_days = retention_days
        self._init()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            yield connection

    def _init(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    user TEXT NOT NULL,
                    role TEXT NOT NULL,
                    action TEXT NOT NULL,
                    ip TEXT NOT NULL DEFAULT '',
                    question TEXT NOT NULL DEFAULT '',
                    resolved_question TEXT NOT NULL DEFAULT '',
                    route TEXT NOT NULL DEFAULT '',
                    sql TEXT NOT NULL DEFAULT '',
                    row_count INTEGER NOT NULL DEFAULT 0,
                    latency_ms INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT ''
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_user ON audit(user)"
            )

    def record(
        self,
        *,
        user: str,
        role: str,
        action: str,
        ip: str = "",
        question: str = "",
        resolved_question: str = "",
        route: str = "",
        sql: str = "",
        row_count: int = 0,
        latency_ms: int = 0,
        error: str = "",
        detail: dict | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO audit (ts, user, role, action, ip, question,"
                " resolved_question, route, sql, row_count, latency_ms, error, detail)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    user,
                    role,
                    action,
                    ip,
                    question,
                    resolved_question,
                    route,
                    sql,
                    int(row_count),
                    int(latency_ms),
                    error,
                    json.dumps(detail or {}, ensure_ascii=False),
                ),
            )

    def list(
        self,
        limit: int = 50,
        offset: int = 0,
        user: str | None = None,
        action: str | None = None,
    ) -> list[dict]:
        limit = max(1, min(limit, 500))
        clauses, params = [], []
        if user:
            clauses.append("user = ?")
            params.append(user)
        if action:
            clauses.append("action = ?")
            params.append(action)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                (*params, limit, max(0, offset)),
            ).fetchall()
        return [{column: row[column] for column in COLUMNS} for row in rows]

    def count(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS c FROM audit").fetchone()
        return int(row["c"])

    def purge(self) -> int:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=self.retention_days)
        ).isoformat(timespec="seconds")
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM audit WHERE ts <= ?", (cutoff,))
        return cursor.rowcount

    def export_csv(self) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(COLUMNS)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT 50000"
            ).fetchall()
        for row in rows:
            writer.writerow([row[column] for column in COLUMNS])
        return "\ufeff" + buffer.getvalue()
