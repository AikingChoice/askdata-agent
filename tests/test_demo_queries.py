from datetime import date

import pytest

from app.llm import MockLLM
from app.metrics import load_metrics
from app.pipeline import AskPipeline
from app.schema_catalog import load_schema
from app.semantic_layer import sql_date_range
from app.time_ranges import detect_time_terms, resolve_date_range


@pytest.fixture()
def demo(settings):
    return AskPipeline(
        settings, load_schema(settings.db_path), load_metrics(settings.metrics_path), MockLLM()
    )


def test_channel_refunds_include_unassigned_and_reconcile_to_total(demo):
    result = demo.ask("各渠道退款率")
    assert result["guard_ok"] and result["attempts"] == 1
    assert result["analysis"]["top_n"] is None
    assert result["date_range"] == {"start": "2026-10-01", "end": "2026-10-31"}
    assert set(result["used_tables"]) == {"fact_orders", "dim_channels", "fact_refunds"}
    assert result["columns"] == ["channel_name", "refund_rate", "order_count", "gmv", "refund_amount"]
    assert result["column_meta"][1]["format"] == "percent"
    rows = result["rows"]
    assert rows[0] == {
        "channel_name": "官网", "refund_rate": 0.1229, "order_count": 9,
        "gmv": 15195.02, "refund_amount": 1867.56,
    }
    assert rows[-1]["channel_name"] == "未标注"
    assert rows[-1]["gmv"] == 315.93
    assert sum(row["order_count"] for row in rows) == 50
    assert sum(row["gmv"] for row in rows) == pytest.approx(61609.57)
    assert sum(row["refund_amount"] for row in rows) == pytest.approx(3401.01)
    assert demo.ask("上月退款率")["rows"] == [{"refund_rate": 0.0552}]


def test_ranked_groups_are_not_store_totals(demo):
    for query in ("上月退款率最高的 3 个渠道", "上月各渠道退款率 Top 3"):
        result = demo.ask(query)
        assert result["analysis"]["top_n"] == 3
        assert result["row_count"] == 3
        assert result["rows"][0]["channel_name"] == "官网"


def test_category_top_three_uses_items_and_retains_rank_on_followup(demo):
    result = demo.ask("本月各品类销售额 top 3", "category")
    assert result["date_range"] == {"start": "2026-11-01", "end": "2026-11-05"}
    assert result["columns"] == ["category", "category_gmv", "order_count"]
    assert result["rows"] == [
        {"category": "智能穿戴", "category_gmv": 6017.99, "order_count": 5},
        {"category": "显示", "category_gmv": 5472.91, "order_count": 6},
        {"category": "存储", "category_gmv": 3814.14, "order_count": 6},
    ]
    assert set(result["used_tables"]) == {"fact_orders", "fact_order_items", "dim_products"}
    prior = demo.ask("那上月呢？", "category")
    assert prior["row_count"] == 3
    assert prior["rows"][0]["category"] == "显示"
    assert prior["rows"][0]["category_gmv"] == 23781.18
    assert demo.ask("本月销售额最高的三个品类")["rows"] == result["rows"]


def test_explicit_month_survives_dimension_change_and_followup(demo):
    first = demo.ask("10 月哪个渠道退款率最高？", "change")
    assert first["rows"][0]["channel_name"] == "官网"
    region = demo.ask("按区域看呢？", "change")
    assert region["resolved_question"] == "10月 各区域 退款率"
    assert region["date_range"] == first["date_range"]
    assert region["rows"][0]["region_group"] == "华东"
    assert region["rows"][0]["refund_rate"] == 0.0658
    changed = demo.ask("那 11 月呢？", "change")
    assert changed["date_range"] == {"start": "2026-11-01", "end": "2026-11-05"}
    assert changed["rows"][0]["refund_rate"] == 0.0276
    assert demo.ask("退款率怎么算？", "change")["route"] == "knowledge"


def test_demo_periods_and_metric_switches(demo):
    assert demo.ask("本月 GMV")["rows"] == [{"gmv": 24989.88}]
    assert demo.ask("2026年10月各渠道 GMV")["rows"][0] == {"channel_name": "App", "gmv": 29116.83}
    assert demo.ask("2026-11-05 订单数")["rows"] == [{"order_count": 3}]
    assert demo.ask("上月销售额是多少？", "caliber")["route"] == "clarify"
    assert demo.ask("净收入", "caliber")["rows"] == [{"net_revenue": 58208.56}]


def test_guided_conversations_over_http(admin):
    def ask(question, session):
        response = admin.post("/api/ask", json={"question": question, "session_id": session})
        assert response.status_code == 200
        data = response.json()
        assert data["error"] is None
        if data["route"] == "sql":
            assert data["guard_ok"] and data["used_tables"] and data["date_range"]
        return data

    assert ask("上月各渠道的退款率分别是多少？", "rates")["rows"][0]["refund_rate"] == 0.1229
    assert ask("那本月呢？", "rates")["rows"][0]["refund_rate"] == 0.1004
    region = ask("按区域看", "rates")
    assert region["date_range"]["end"] == "2026-11-05"
    assert region["rows"][0]["region_group"] == "华东"
    assert ask("退款率怎么算的？", "rates")["route"] == "knowledge"
    assert ask("本月各品类销售额 Top 3", "rank")["row_count"] == 3
    assert ask("上月各品类销售额 Top 3", "rank")["rows"][0]["category"] == "显示"
    assert ask("上月销售额是多少？", "sales")["analysis"]["reason"] == "sales_caliber"
    assert ask("上月净收入是多少？", "sales")["rows"] == [{"net_revenue": 58208.56}]
    assert ask("上月 GMV 是多少？", "gmv")["rows"] == [{"gmv": 61609.57}]
    assert ask("那各渠道呢？", "gmv")["rows"][0] == {"channel_name": "App", "gmv": 29116.83}


def test_unsupported_requests_stop_before_sql(demo):
    for question in (
        "本月各品类退款率", "上月复购率", "上月 GMV 环比", "2026年12月订单数",
        "上月北京 GMV", "上月订单数超过 5 单的渠道", "上月各渠道客单价中位数",
    ):
        result = demo.ask(question)
        assert result["route"] == "clarify" and result["answer"]
        assert result["analysis"]["reason"] == "demo_scope"
        assert result["sql"] is None and result["error"] is None
        assert result["date_range"] is None and result["used_tables"] == []
        assert result["trace"] == ["analyze"]
    demo.ask("上月各渠道退款率", "filter")
    assert demo.ask("那官网呢", "filter")["analysis"]["reason"] == "demo_scope"
    assert demo.ask("2020年1月 GMV")["rows"] == []


def test_date_range_tracks_cutoff_and_leap_year():
    cutoff = date(2024, 3, 4)
    assert resolve_date_range(cutoff, ["上月"]) == (date(2024, 2, 1), date(2024, 2, 29))
    assert resolve_date_range(cutoff, detect_time_terms("3 月订单数")) == (date(2024, 3, 1), cutoff)
    assert resolve_date_range(cutoff, ["2月30日"]) is None


def test_date_range_reports_only_a_definite_interval():
    assert sql_date_range("SELECT 1 WHERE date_id >= 20261001 AND date_id < 20261101") == (
        date(2026, 10, 1), date(2026, 10, 31)
    )
    assert sql_date_range("SELECT 1 WHERE date_id = 20261001 OR date_id = 20261003") is None
    assert sql_date_range("SELECT 1 WHERE c IS NOT NULL AND date_id = 20261001") == (
        date(2026, 10, 1), date(2026, 10, 1)
    )
    assert sql_date_range("SELECT 1") is None


def test_missing_group_and_wrong_month_cannot_pass_as_verified(demo):
    sql = (
        "WITH refunds AS (SELECT order_id, SUM(refund_amount) AS amount "
        "FROM fact_refunds GROUP BY order_id) "
        "SELECT SUM(f.amount)/SUM(o.net_amount) FROM fact_orders o "
        "LEFT JOIN refunds f ON f.order_id=o.order_id "
        "WHERE o.status <> 'cancelled' AND o.date_id BETWEEN 20261001 AND 20261031"
    )
    issues = demo.layer.check(
        sql, ["refund_rate"], ["channel"], question="本月各渠道退款率",
        expected_period=(date(2026, 11, 1), date(2026, 11, 5)),
        actual_period=sql_date_range(sql),
    )
    assert {item.code for item in issues if item.hard} == {
        "dimension_not_grouped", "date_range_mismatch"
    }
