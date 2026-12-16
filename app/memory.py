from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


class ConversationStore:
    """会话记忆落 SQLite，服务重启后仍能接着追问。"""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    ts REAL NOT NULL,
                    question TEXT NOT NULL,
                    resolved_question TEXT NOT NULL,
                    route TEXT NOT NULL,
                    analysis TEXT NOT NULL,
                    sql TEXT,
                    answer TEXT
                )
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(turns)").fetchall()
            }
            if "response" not in columns:
                connection.execute(
                    "ALTER TABLE turns ADD COLUMN response TEXT NOT NULL DEFAULT ''"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, id)"
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.row_factory = sqlite3.Row
            yield connection

    def last(self, session_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM turns WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["analysis"] = json.loads(item["analysis"])
        return item

    def history(self, session_id: str, limit: int = 6) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM turns WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        items = []
        for row in reversed(rows):
            item = dict(row)
            item["analysis"] = json.loads(item["analysis"])
            items.append(item)
        return items

    def list_sessions(self, prefix: str, limit: int = 30) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT session_id,
                       COUNT(*) AS turns,
                       MAX(ts) AS updated_at,
                       (SELECT question FROM turns t2
                        WHERE t2.session_id = t.session_id
                        ORDER BY id ASC LIMIT 1) AS title,
                       (SELECT question FROM turns t2
                        WHERE t2.session_id = t.session_id
                        ORDER BY id DESC LIMIT 1) AS last_question
                FROM turns t
                WHERE session_id LIKE ?
                GROUP BY session_id
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (prefix + "%", max(1, min(limit, 100))),
            ).fetchall()
        return [dict(row) for row in rows]

    def session_turns(self, session_id: str, limit: int = 100) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM turns WHERE session_id = ? ORDER BY id LIMIT ?",
                (session_id, max(1, min(limit, 200))),
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["analysis"] = json.loads(item["analysis"])
            raw = item.pop("response", "") or ""
            view = None
            if raw:
                try:
                    view = json.loads(raw)
                except json.JSONDecodeError:
                    view = None
            item["view"] = view
            items.append(item)
        return items

    def delete_session(self, session_id: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM turns WHERE session_id = ?", (session_id,)
            )
        return cursor.rowcount

    def delete_guest_turns(self, guest_ids: list[int]) -> None:
        """按访客前缀清理全部会话，冒号隔开 ID，避免误删相似前缀。"""
        if not guest_ids:
            return
        with self._connect() as connection:
            connection.executemany(
                "DELETE FROM turns WHERE session_id GLOB ?",
                [(f"u{guest_id}:*",) for guest_id in guest_ids if guest_id < 0],
            )

    def append(
        self,
        session_id: str,
        question: str,
        resolved_question: str,
        route: str,
        analysis: dict,
        sql: str | None,
        answer: str,
        response: dict | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO turns
                    (session_id, ts, question, resolved_question, route, analysis,
                     sql, answer, response)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    time.time(),
                    question,
                    resolved_question,
                    route,
                    json.dumps(analysis, ensure_ascii=False),
                    sql,
                    answer,
                    json.dumps(response, ensure_ascii=False) if response else "",
                ),
            )
