from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def _path(name: str, default: Path) -> Path:
    return Path(os.getenv(name, str(default))).resolve()


@dataclass
class Settings:
    db_path: Path = field(
        default_factory=lambda: _path("ASK_DATA_DB", DATA_DIR / "askdata.db")
    )
    metrics_path: Path = field(default_factory=lambda: DATA_DIR / "metrics.yml")
    llm_mode: str = field(default_factory=lambda: os.getenv("LLM_MODE", "qwen"))
    qwen_api_key: str = field(
        default_factory=lambda: os.getenv("DASHSCOPE_API_KEY")
        or os.getenv("QWEN_API_KEY", "")
    )
    qwen_base_url: str = field(
        default_factory=lambda: os.getenv(
            "QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
    )
    qwen_model: str = field(
        default_factory=lambda: os.getenv("QWEN_MODEL", "qwen3.5-omni-plus")
    )
    deepseek_api_key: str = field(default_factory=lambda: os.getenv("DEEPSEEK_API_KEY", ""))
    deepseek_base_url: str = field(
        default_factory=lambda: os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    )
    deepseek_model: str = field(
        default_factory=lambda: os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
    )
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    gemini_base_url: str = field(
        default_factory=lambda: os.getenv(
            "GEMINI_BASE_URL",
            "https://generativelanguage.googleapis.com/v1beta/openai/",
        )
    )
    gemini_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    )
    gemini_fallback_model: str = field(
        default_factory=lambda: os.getenv(
            "GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite"
        )
    )
    gemini_repair_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_REPAIR_MODEL", "gemini-4-hydrogen")
    )
    gemini_repair_reasoning_effort: str = field(
        default_factory=lambda: os.getenv("GEMINI_REPAIR_REASONING_EFFORT", "low")
    )
    gemini_daily_limit: int = field(
        default_factory=lambda: int(os.getenv("GEMINI_DAILY_LIMIT", "800"))
    )
    gemini_repair_daily_limit: int = field(
        default_factory=lambda: int(os.getenv("GEMINI_REPAIR_DAILY_LIMIT", "12"))
    )
    timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("ASK_TIMEOUT_SECONDS", "30"))
    )
    retrieval_top_k: int = field(
        default_factory=lambda: int(os.getenv("RETRIEVAL_TOP_K", "8"))
    )
    repair_max_attempts: int = field(
        default_factory=lambda: int(os.getenv("REPAIR_MAX_ATTEMPTS", "3"))
    )
    retrieval_mode: str = field(
        default_factory=lambda: os.getenv("RETRIEVAL_MODE", "hybrid")
    )
    exemplars_path: Path = field(
        default_factory=lambda: _path("EXEMPLARS_PATH", DATA_DIR / "exemplars.jsonl")
    )
    max_exemplars: int = field(
        default_factory=lambda: int(os.getenv("MAX_EXEMPLARS", "2"))
    )
    enable_exemplars: bool = field(
        default_factory=lambda: os.getenv("ENABLE_EXEMPLARS", "1") == "1"
    )
    enable_intent_fallback: bool = field(
        default_factory=lambda: os.getenv("ENABLE_INTENT_FALLBACK", "1") == "1"
    )
    session_db_path: Path = field(
        default_factory=lambda: _path("SESSION_DB", DATA_DIR / "sessions.db")
    )
    app_db_path: Path = field(
        default_factory=lambda: _path("APP_DB", DATA_DIR / "app.db")
    )
    audit_retention_days: int = field(
        default_factory=lambda: int(os.getenv("AUDIT_RETENTION_DAYS", "180"))
    )
    session_days: int = field(
        default_factory=lambda: int(os.getenv("AUTH_SESSION_DAYS", "7"))
    )
    # 仅用于连接演示数据的公开体验站，正式部署默认关闭。
    guest_enabled: bool = field(
        default_factory=lambda: os.getenv("ENABLE_GUEST_DEMO", "0") == "1"
    )
    # 明确开启后，访客使用带每日配额熔断与自动降级的实时模型（默认仍走离线 Mock）。
    guest_live_llm: bool = field(
        default_factory=lambda: os.getenv("ENABLE_GUEST_LIVE_LLM", "0") == "1"
    )
    admin_username: str = field(
        default_factory=lambda: os.getenv("ADMIN_USERNAME", "admin")
    )
    admin_password: str = field(
        default_factory=lambda: os.getenv("ADMIN_PASSWORD", "")
    )
    cookie_secure: bool = field(
        default_factory=lambda: os.getenv("COOKIE_SECURE", "0") == "1"
    )
    trust_forwarded_for: bool = field(
        default_factory=lambda: os.getenv("TRUST_FORWARDED_FOR", "0") == "1"
    )
    ask_rate_limit_per_min: int = field(
        default_factory=lambda: int(os.getenv("ASK_RATE_LIMIT_PER_MIN", "30"))
    )
    login_rate_limit_per_min: int = field(
        default_factory=lambda: int(os.getenv("LOGIN_RATE_LIMIT_PER_MIN", "5"))
    )
    max_body_bytes: int = field(
        default_factory=lambda: int(os.getenv("MAX_BODY_BYTES", "1048576"))
    )
    metrics_token: str = field(
        default_factory=lambda: os.getenv("METRICS_TOKEN", "")
    )
    backup_dir: Path = field(
        default_factory=lambda: _path("BACKUP_DIR", DATA_DIR / "backups")
    )
    llm_price_input_per_1m: float = field(
        default_factory=lambda: float(os.getenv("LLM_PRICE_INPUT_PER_1M", "0"))
    )
    llm_price_output_per_1m: float = field(
        default_factory=lambda: float(os.getenv("LLM_PRICE_OUTPUT_PER_1M", "0"))
    )
