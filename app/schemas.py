from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)


class AskResponse(BaseModel):
    question: str
    resolved_question: str = ""
    session_id: str = ""
    inherited_context: dict[str, Any] = Field(default_factory=dict)
    route: str = "sql"
    answer: str = ""
    analysis: dict[str, Any] = Field(default_factory=dict)
    metric_keys: list[str] = Field(default_factory=list)
    selected_tables: list[str] = Field(default_factory=list)
    used_tables: list[str] = Field(default_factory=list)
    date_range: dict[str, str] | None = None
    raw_sql: str = ""
    sql: str | None = None
    guard_ok: bool = False
    guard_reason: str = ""
    caliber_issues: list[dict[str, Any]] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    column_meta: list[dict[str, Any]] = Field(default_factory=list)
    data_as_of: str = ""
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    latency_ms: int = 0
    model: str = ""
    attempts: int = 0
    trace: list[str] = Field(default_factory=list)
    spans: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
