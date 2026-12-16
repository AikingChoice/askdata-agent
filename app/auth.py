from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import Depends, HTTPException, Request

COOKIE_NAME = "askdata_auth"
GUEST_TTL_SECONDS = 3600
GUEST_TOKEN_PREFIX = "guest."
ROLE_RANK = {"viewer": 1, "analyst": 2, "admin": 3}
ROLES = tuple(ROLE_RANK)
PBKDF2_ITERATIONS = 240_000


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    computed = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt),
        int(iterations),
    )
    return hmac.compare_digest(computed.hex(), digest)


class AuthStore:
    def __init__(self, path: Path, session_days: int = 7):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session_days = session_days
        self._init()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            yield connection

    def _init(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    ip TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (user_id) REFERENCES users(id)
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
                CREATE TABLE IF NOT EXISTS guest_sessions (
                    id INTEGER PRIMARY KEY CHECK (id < 0),
                    token_hash TEXT NOT NULL UNIQUE,
                    expires_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_guest_expiry ON guest_sessions(expires_at);
                """
            )

    def count_users(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS c FROM users").fetchone()
        return int(row["c"])

    def create_user(self, username: str, password: str, role: str) -> dict:
        username = (username or "").strip()
        if not (3 <= len(username) <= 32) or not all(
            char.isalnum() or char in "._-" for char in username
        ):
            raise ValueError("用户名需为 3-32 位字母、数字或 . _ -")
        if len(password or "") < 8:
            raise ValueError("密码至少 8 位")
        if role not in ROLES:
            raise ValueError(f"角色必须是 {', '.join(ROLES)}")
        with self._connect() as connection:
            try:
                cursor = connection.execute(
                    "INSERT INTO users (username, password_hash, role, active, created_at)"
                    " VALUES (?, ?, ?, 1, ?)",
                    (username, hash_password(password), role, iso(utcnow())),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("用户名已存在") from exc
            user_id = int(cursor.lastrowid)
        return {"id": user_id, "username": username, "role": role, "active": True}

    def list_users(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, username, role, active, created_at FROM users ORDER BY id"
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "username": row["username"],
                "role": row["role"],
                "active": bool(row["active"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def set_active(self, user_id: int, active: bool) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE users SET active = ? WHERE id = ?", (1 if active else 0, user_id)
            )
        return cursor.rowcount > 0

    def verify_login(self, username: str, password: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE username = ? AND active = 1", (username,)
            ).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            return None
        return {
            "id": int(row["id"]),
            "username": row["username"],
            "role": row["role"],
            "active": True,
        }

    def create_session(self, user_id: int, ip: str = "") -> str:
        token = secrets.token_urlsafe(32)
        now = utcnow()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at, ip)"
                " VALUES (?, ?, ?, ?, ?)",
                (token, user_id, iso(now), iso(now + timedelta(days=self.session_days)), ip),
            )
        return token

    @staticmethod
    def _guest_user(guest_id: int) -> dict:
        return {"id": guest_id, "username": "访客", "role": "guest", "active": True}

    def create_guest_session(self) -> tuple[str, dict]:
        # 访客不写入正式用户表，也没有可用于密码登录的账号。负数与正式用户隔离。
        guest_id = -1 - secrets.randbits(52)
        token = GUEST_TOKEN_PREFIX + secrets.token_urlsafe(32)
        expires_at = iso(utcnow() + timedelta(seconds=GUEST_TTL_SECONDS))
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO guest_sessions (id, token_hash, expires_at) VALUES (?, ?, ?)",
                (guest_id, hashlib.sha256(token.encode()).hexdigest(), expires_at),
            )
        return token, self._guest_user(guest_id)

    def purge_guests(self, *, all_guests: bool = False) -> list[int]:
        """返回已失效的访客 ID，供会话库同步清理。"""
        with self._connect() as connection:
            query = "DELETE FROM guest_sessions"
            if not all_guests:
                query += " WHERE expires_at <= ?"
            rows = connection.execute(
                query + " RETURNING id", () if all_guests else (iso(utcnow()),)
            ).fetchall()
        return [row["id"] for row in rows]

    def user_for_token(self, token: str | None) -> dict | None:
        if not token:
            return None
        now = iso(utcnow())
        with self._connect() as connection:
            if token.startswith(GUEST_TOKEN_PREFIX):
                row = connection.execute(
                    "SELECT id FROM guest_sessions WHERE token_hash = ? AND expires_at > ?",
                    (hashlib.sha256(token.encode()).hexdigest(), now),
                ).fetchone()
                return self._guest_user(row["id"]) if row else None
            row = connection.execute(
                "SELECT u.id, u.username, u.role, u.active, s.expires_at"
                " FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.token = ?",
                (token,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] <= now or not row["active"]:
                connection.execute("DELETE FROM sessions WHERE token = ?", (token,))
                return None
        return {
            "id": int(row["id"]),
            "username": row["username"],
            "role": row["role"],
            "active": True,
        }

    def delete_session(self, token: str | None) -> int | None:
        if not token:
            return None
        with self._connect() as connection:
            if token.startswith(GUEST_TOKEN_PREFIX):
                row = connection.execute(
                    "DELETE FROM guest_sessions WHERE token_hash = ? RETURNING id",
                    (hashlib.sha256(token.encode()).hexdigest(),),
                ).fetchone()
                return row["id"] if row else None
            connection.execute("DELETE FROM sessions WHERE token = ?", (token,))
        return None

    def purge_expired_sessions(self) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM sessions WHERE expires_at <= ?", (iso(utcnow()),)
            )
        return cursor.rowcount


def current_user(request: Request) -> dict:
    store: AuthStore = request.app.state.auth
    token = request.cookies.get(COOKIE_NAME)
    user = store.user_for_token(token)
    if not user or (user["role"] == "guest" and not request.app.state.settings.guest_enabled):
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    request.state.user = user
    request.state.auth_token = token
    return user


def require_analyst(user: dict = Depends(current_user)) -> dict:
    if ROLE_RANK.get(user["role"], 0) < ROLE_RANK["analyst"]:
        raise HTTPException(status_code=403, detail="需要分析师及以上权限")
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user
