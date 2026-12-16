"""启动隔离的本地体验环境。关闭进程后丢弃本次体验的数据。"""

import os
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    sys.path.insert(0, str(ROOT))
    with TemporaryDirectory(prefix="askdata-preview-") as folder:
        work = Path(folder)
        demo = work / "demo.db"
        with closing(sqlite3.connect(demo)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            for name in ("schema.sql", "seed.sql"):
                db.executescript((ROOT / "data" / name).read_text(encoding="utf-8"))
            db.commit()

        # 导入应用时就会读取日志路径和默认配置，先隔离所有可写状态。
        os.environ.update(
            ASK_DATA_DB=str(demo),
            APP_DB=str(work / "app.db"),
            SESSION_DB=str(work / "sessions.db"),
            TRACE_LOG_PATH=str(work / "traces.jsonl"),
            BACKUP_DIR=str(work / "backups"),
            EXEMPLARS_PATH=str(ROOT / "data" / "exemplars.jsonl"),
            ADMIN_PASSWORD=secrets.token_urlsafe(24),
            LLM_MODE="mock",
            ENABLE_GUEST_DEMO="1",
            COOKIE_SECURE="0",
            TRUST_FORWARDED_FOR="0",
            ASKDATA_SKIP_DEFAULT_APP="1",
        )
        uvicorn.run("app.main:create_app", factory=True, host="127.0.0.1", port=8765)


if __name__ == "__main__":
    main()
