from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.followup import resolve_followup
from app.llm import GeminiPoolLLM, MockLLM
from app.main import create_app
from app.metrics import load_metrics
from app.pipeline import AskPipeline
from app.schema_catalog import load_schema
from app.semantic_layer import SemanticLayer
from app.time_ranges import resolve_date_range


class RateLimitError(RuntimeError):
    status_code = 429


class FakeCompatClient:
    def __init__(self, model: str, sql: str = "SELECT 1 AS v", *, fail: Exception | None = None, intent: dict | None = None):
        self.model = model
        self._sql = sql
        self._fail = fail
        self._intent = intent or {"intent": "query", "metric": None}
        self.calls = 0
        self.intent_calls = 0
        self.last_usage: dict = {}
        self.last_model = model

    def generate_sql(self, *args, **kwargs) -> str:
        self.calls += 1
        if self._fail is not None:
            raise self._fail
        self.last_model = self.model
        self.last_usage = {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "ms": 5,
            "model": self.model,
        }
        return self._sql

    def classify_intent(self, question: str, metrics_text: str = "") -> dict:
        self.intent_calls += 1
        if self._fail is not None:
            raise self._fail
        self.last_model = self.model
        self.last_usage = {
            "prompt_tokens": 50,
            "completion_tokens": 10,
            "total_tokens": 60,
            "ms": 3,
            "model": self.model,
        }
        return dict(self._intent)


def _gemini_settings(**overrides) -> Settings:
    defaults = dict(
        llm_mode="gemini",
        gemini_api_key="test-key",
        gemini_model="gemini-3.5-flash-lite",
        gemini_fallback_model="gemini-3.1-flash-lite",
        gemini_repair_model="gemini-4-hydrogen",
        gemini_daily_limit=10,
        gemini_repair_daily_limit=1,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_gemini_pool_failover_and_cooldown():
    primary = FakeCompatClient("gemini-3.5-flash-lite", fail=RateLimitError("429 resource_exhausted"))
    backup = FakeCompatClient("gemini-3.1-flash-lite", sql="SELECT 42 AS gmv")
    pool = GeminiPoolLLM(
        _gemini_settings(),
        primary_clients=[primary, backup],
        repair_client=None,
    )

    sql1 = pool.generate_sql("上月 GMV 是多少？", "", "")
    assert sql1 == "SELECT 42 AS gmv"
    assert pool.last_model == "gemini-3.1-flash-lite"
    assert primary.calls == 1 and backup.calls == 1

    # Primary is now in cooldown so backup should be selected first without retrying primary
    sql2 = pool.generate_sql("本月 GMV 是多少？", "", "")
    assert sql2 == "SELECT 42 AS gmv"
    assert primary.calls == 1 and backup.calls == 2


def test_gemini_pool_escalates_repair_within_daily_cap():
    primary = FakeCompatClient("gemini-3.5-flash-lite", sql="SELECT 1 AS from_primary")
    repair = FakeCompatClient("gemini-4-hydrogen", sql="SELECT 2 AS from_repair")
    pool = GeminiPoolLLM(
        _gemini_settings(gemini_repair_daily_limit=1),
        primary_clients=[primary],
        repair_client=repair,
    )

    # First normal call uses primary
    assert pool.generate_sql("上月毛利率是多少？", "", "") == "SELECT 1 AS from_primary"
    assert pool.last_model == "gemini-3.5-flash-lite"
    assert repair.calls == 0

    # First repair call escalates to gemini-4-hydrogen
    assert (
        pool.generate_sql(
            "上月毛利率是多少？",
            "",
            "",
            previous_sql="SELECT bad",
            error="no such column: bad",
        )
        == "SELECT 2 AS from_repair"
    )
    assert pool.last_model == "gemini-4-hydrogen"
    assert repair.calls == 1

    # Second repair call exceeds repair_daily_limit=1 and falls back to primary pool
    assert (
        pool.generate_sql(
            "上月毛利率是多少？",
            "",
            "",
            previous_sql="SELECT bad2",
            error="syntax error",
        )
        == "SELECT 1 AS from_primary"
    )
    assert pool.last_model == "gemini-3.5-flash-lite"
    assert repair.calls == 1 and primary.calls == 2


def test_gemini_pool_degrades_to_mock_when_budget_exhausted():
    primary = FakeCompatClient("gemini-3.5-flash-lite", sql="SELECT 1 AS gmv")
    pool = GeminiPoolLLM(
        _gemini_settings(gemini_daily_limit=0, gemini_repair_daily_limit=0),
        allow_mock_fallback=True,
        primary_clients=[primary],
        repair_client=None,
    )
    sql = pool.generate_sql(
        "上月 GMV 是多少？",
        "",
        "",
        fallback_analysis={"metrics": ["gmv"], "dimensions": [], "time_range": ["上月"]},
        fallback_period=(date(2026, 10, 1), date(2026, 10, 31)),
        fallback_aliases={"gmv": "gmv"},
    )
    assert "fact_orders" in sql
    assert pool.last_model == "mock (fallback)"
    assert primary.calls == 0

    strict_pool = GeminiPoolLLM(
        _gemini_settings(gemini_daily_limit=0, gemini_repair_daily_limit=0),
        allow_mock_fallback=False,
        primary_clients=[primary],
        repair_client=None,
    )
    with pytest.raises(RuntimeError, match="额度"):
        strict_pool.generate_sql("上月 GMV 是多少？", "", "")


def test_standalone_year_date_range_resolution():
    as_of = date(2026, 11, 18)
    assert resolve_date_range(as_of, ["2026年"]) == (date(2026, 1, 1), date(2026, 11, 18))
    assert resolve_date_range(as_of, ["2025年"]) == (date(2025, 1, 1), date(2025, 12, 31))
    assert resolve_date_range(as_of, ["2027年"]) is None


def test_diagnostic_followup_inherits_metric_and_time():
    layer = SemanticLayer(load_metrics(Settings().metrics_path))
    last_turn = {
        "question": "上月各渠道的退款率分别是多少？",
        "resolved_question": "上月各渠道的退款率分别是多少？",
        "route": "sql",
        "analysis": {
            "metrics": ["refund_rate"],
            "time_range": ["上月"],
            "dimensions": ["channel"],
        },
    }
    resolved, meta = resolve_followup("为什么官网这么高？", last_turn, layer)
    assert meta.get("from_session") is True
    assert "上月" in resolved and "退款率" in resolved and "为什么官网这么高" in resolved


def test_colloquial_query_fallback_and_mock_politeness():
    base = Settings(llm_mode="mock")
    schema = load_schema(base.db_path)
    metrics = load_metrics(base.metrics_path)

    # Polite Mock phrasing succeeds
    mock_result = AskPipeline(base, schema, metrics, MockLLM()).ask("麻烦帮我查一下上月各渠道退款率")
    assert mock_result["route"] == "sql" and not mock_result["error"] and mock_result["rows"]

    # Non-Mock LLM rescues colloquial freeform product-volume query
    fake = FakeCompatClient(
        "gemini-3.5-flash-lite",
        sql=(
            "SELECT p.name AS product_name, SUM(oi.quantity) AS total_qty "
            "FROM fact_orders o "
            "JOIN fact_order_items oi ON oi.order_id = o.order_id "
            "JOIN dim_products p ON p.product_id = oi.product_id "
            "WHERE o.status <> 'cancelled' AND o.date_id BETWEEN 20261001 AND 20261031 "
            "GROUP BY p.name ORDER BY total_qty DESC LIMIT 5"
        ),
        intent={"intent": "query", "metric": None},
    )
    pool = GeminiPoolLLM(
        _gemini_settings(),
        primary_clients=[fake],
        repair_client=None,
    )
    result = AskPipeline(_gemini_settings(), schema, metrics, pool).ask("上月销量前 5 的商品")
    assert result["route"] == "sql"
    assert not result["error"]
    assert result["analysis"]["reason"] == "query_fallback"
    assert len(result["rows"]) == 5
    assert result["model"] == "gemini-3.5-flash-lite"
    labels = {m["key"]: m["label"] for m in result["column_meta"]}
    assert labels["product_name"] == "商品名称" and labels["total_qty"] == "销量"

    # sales_caliber clarification must NOT burn an LLM intent-fallback call
    before_intent_calls = fake.intent_calls
    caliber = AskPipeline(_gemini_settings(), schema, metrics, pool).ask("上月销售额是多少？")
    assert caliber["route"] == "clarify" and caliber["analysis"]["reason"] == "sales_caliber"
    assert fake.intent_calls == before_intent_calls


def test_auth_session_and_data_catalog_and_vendor_echarts(settings):
    settings.guest_enabled = True
    with TestClient(create_app(settings)) as client:
        # Unauthenticated session check returns 200 {user: None} (no 401 console error)
        sess = client.get("/api/auth/session")
        assert sess.status_code == 200 and sess.json() == {"user": None}
        # Catalog requires login
        assert client.get("/api/data-catalog").status_code == 401
        # Local ECharts bundle is served directly
        vendor = client.get("/vendor/echarts.min.js")
        assert vendor.status_code == 200 and len(vendor.content) > 100_000

        # Guest can inspect read-only data catalog while /api/schema stays 403
        guest_user = client.post("/api/auth/guest").json()["user"]
        assert client.get("/api/auth/session").json()["user"] == guest_user
        assert client.get("/api/schema").status_code == 403

        catalog = client.get("/api/data-catalog")
        assert catalog.status_code == 200
        body = catalog.json()
        assert body["total"] == 10
        names = [t["name"] for t in body["tables"]]
        assert names[:3] == ["fact_order_items", "fact_orders", "fact_refunds"]
        fact_orders = next(t for t in body["tables"] if t["name"] == "fact_orders")
        assert fact_orders["kind"] == "fact" and fact_orders["rows"] > 0
        assert any(fk["table"] == "dim_channels" and fk["from"] == "channel_id" for fk in fact_orders["foreign_keys"])


def test_guest_live_gemini_mode_opt_in(settings, monkeypatch):
    fake = FakeCompatClient(
        "gemini-3.5-flash-lite",
        sql=(
            "SELECT ROUND(SUM(o.net_amount), 2) AS gmv FROM fact_orders o "
            "WHERE o.status <> 'cancelled' AND o.date_id BETWEEN 20261001 AND 20261031"
        ),
    )
    settings.llm_mode = "gemini"
    settings.gemini_api_key = "test-key"
    settings.guest_enabled = True
    settings.guest_live_llm = True

    def fake_build_llm(cfg):
        return GeminiPoolLLM(cfg, allow_mock_fallback=True, primary_clients=[fake], repair_client=None)

    monkeypatch.setattr("app.main.build_llm", fake_build_llm)
    with TestClient(create_app(settings)) as client:
        ready = client.get("/api/ready").json()
        assert ready["llm_mode"] == "gemini"
        assert ready["guest_llm_mode"] == "gemini"
        assert ready["tables"] == 10
        assert client.post("/api/auth/guest").status_code == 200
        data = client.post("/api/ask", json={"question": "上月 GMV 是多少？", "session_id": "live1"}).json()
        assert data["route"] == "sql" and not data["error"]
        assert data["model"] == "gemini-3.5-flash-lite"
        assert fake.calls == 1
