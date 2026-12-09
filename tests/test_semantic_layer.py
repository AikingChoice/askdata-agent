from app.config import Settings
from app.metrics import load_metrics
from app.semantic_layer import SemanticLayer


def layer() -> SemanticLayer:
    return SemanticLayer(load_metrics(Settings().metrics_path))


def test_longest_alias_wins_for_derived_metric():
    assert layer().match("各品类销售额") == ["category_gmv"]


def test_multi_metric_question():
    assert layer().match("GMV 和订单数是多少") == ["gmv", "order_count"]


def test_category_grain_upgrades_metric():
    assert layer().bind(["gmv"], ["category"]) == ["category_gmv"]
    assert layer().bind(["gross_margin"], ["brand"]) == ["category_gross_margin"]
    assert layer().bind(["gmv"], ["region"]) == ["gmv"]


def test_prompt_contract_carries_formula_and_filters():
    text = layer().prompt_contract(["gmv"], ["region"], ["上月"])
    assert "SUM(CASE WHEN o.status <> 'cancelled' THEN o.net_amount ELSE 0 END)" in text
    assert "dim_regions.region_group" in text
    assert "必需过滤" in text


def test_caliber_missing_cancelled_filter():
    issues = layer().check("SELECT SUM(net_amount) FROM fact_orders", ["gmv"])
    assert any(issue.hard and issue.code == "missing_cancelled_filter" for issue in issues)


def test_caliber_forbidden_column():
    sql = "SELECT SUM(amount) FROM fact_orders WHERE status <> 'cancelled'"
    issues = layer().check(sql, ["gmv"])
    assert any(issue.hard and issue.code == "forbidden_column" for issue in issues)


def test_caliber_missing_table():
    sql = "SELECT SUM(net_amount) FROM fact_orders WHERE status <> 'cancelled'"
    issues = layer().check(sql, ["net_revenue"])
    assert any(issue.hard and issue.code == "missing_table" for issue in issues)


def test_caliber_accepts_derived_category_metric():
    sql = (
        "SELECT p.category, SUM(oi.amount) FROM fact_orders o "
        "JOIN fact_order_items oi ON oi.order_id = o.order_id "
        "JOIN dim_products p ON p.product_id = oi.product_id "
        "WHERE o.status <> 'cancelled' GROUP BY p.category"
    )
    issues = layer().check(sql, ["category_gmv"], ["category"])
    assert not [issue for issue in issues if issue.hard]


def test_caliber_flags_cost_proration():
    sql = (
        "WITH r AS (SELECT SUM(net_amount) AS revenue FROM fact_orders WHERE status <> 'cancelled'), "
        "c AS (SELECT SUM(quantity * cost) AS cost FROM fact_order_items) "
        "SELECT (revenue - cost * revenue / revenue) / revenue FROM r, c"
    )
    issues = layer().check(sql, ["gross_margin"])
    assert any(issue.code == "cost_proration" for issue in issues)


def test_median_rejects_avg():
    sql = (
        "SELECT channel_name, AVG(net_amount) FROM fact_orders o "
        "JOIN dim_channels c ON c.channel_id = o.channel_id "
        "WHERE o.status <> 'cancelled' GROUP BY channel_name"
    )
    issues = layer().check(sql, ["aov"], question="各渠道客单价中位数")
    assert any(issue.code == "median_uses_avg" and issue.hard for issue in issues)


def test_invalid_dimension_value_is_hard():
    guarded = SemanticLayer(
        load_metrics(Settings().metrics_path),
        {"region_group": {"华东", "华北", "华南"}},
    )
    sql = (
        "SELECT r.city, COUNT(DISTINCT o.order_id) FROM fact_orders o "
        "JOIN dim_regions r ON r.region_id = o.region_id "
        "WHERE r.region_group = '华东区' AND o.status <> 'cancelled' "
        "GROUP BY r.city"
    )
    issues = guarded.check(sql, ["order_count"], ["city"])
    assert any(issue.code == "invalid_dimension_value" and issue.hard for issue in issues)


def test_dimension_not_grouped_is_soft():
    sql = (
        "SELECT SUM(oi.amount) FROM fact_orders o "
        "JOIN fact_order_items oi ON oi.order_id = o.order_id "
        "JOIN dim_products p ON p.product_id = oi.product_id "
        "WHERE o.status <> 'cancelled' GROUP BY p.brand"
    )
    issues = layer().check(sql, ["category_gmv"], ["category"])
    assert issues and all(not issue.hard for issue in issues)


def test_catalog_exposes_governance():
    catalog = layer().catalog()
    assert catalog["version"] == 2
    assert catalog["governance"]["owner"] == "data-platform"
    assert len(catalog["metrics"]) >= 13
    assert any(metric["format"] == "percent" for metric in catalog["metrics"])


def test_column_meta_maps_labels_and_formats():
    meta = layer().column_meta(["channel_name", "refund_rate"], [{"channel_name": "官网", "refund_rate": 0.1}])
    assert meta[0] == {"key": "channel_name", "label": "渠道", "format": "text"}
    assert meta[1] == {"key": "refund_rate", "label": "退款率", "format": "percent"}


def test_column_meta_handles_pivot_columns():
    meta = layer().column_meta(["2025_10_gmv", "2025_10_refund_rate"], [{"2025_10_gmv": 1.0, "2025_10_refund_rate": 0.1}])
    assert meta[0]["label"] == "2025年10月 GMV"
    assert meta[0]["format"] == "currency"
    assert meta[1]["label"] == "2025年10月 退款率"
    assert meta[1]["format"] == "percent"


def test_describe_is_user_facing():
    text = layer().describe(["refund_rate"])
    assert "退款率" in text
    assert "SQL 表达式" not in text
    assert "metric:" not in text
