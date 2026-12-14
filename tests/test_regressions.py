"""边界回归用例：

1. 多月份透视的数值排序（9 月不排在 10/11 月之后）
2. 闰年 2/29 落到平年时的安全日期裁剪
3. 限流器空闲 key 回收与回收后限流一致性
4. 维度取值推导自动跳过数值列
"""

from datetime import date

from collections import deque
import time

from app.limits import RateLimiter
from app.result_shape import pivot_months
from app.time_ranges import build_time_ranges


def test_pivot_orders_single_digit_months_numerically():
    columns = ["region_group", "month", "gmv"]
    rows = [
        {"region_group": "华东", "month": 9, "gmv": 100},
        {"region_group": "华东", "month": 10, "gmv": 200},
        {"region_group": "华东", "month": 11, "gmv": 300},
    ]
    out_columns, out_rows = pivot_months(columns, rows)

    assert out_columns == ["region_group", "9_gmv", "10_gmv", "11_gmv"]
    assert out_rows[0]["9_gmv"] == 100
    assert out_rows[0]["11_gmv"] == 300


def test_pivot_orders_cross_year_months():
    columns = ["region_group", "month_num", "gmv"]
    rows = [
        {"region_group": "华东", "month_num": "2025-12", "gmv": 1.0},
        {"region_group": "华东", "month_num": "2026-01", "gmv": 2.0},
        {"region_group": "华东", "month_num": "2026-02", "gmv": 3.0},
    ]
    out_columns, _ = pivot_months(columns, rows)

    assert out_columns == [
        "region_group",
        "2025_12_gmv",
        "2026_01_gmv",
        "2026_02_gmv",
    ]


def test_time_ranges_handles_leap_day_as_of():
    ranges = build_time_ranges(date(2024, 3, 15))
    assert ranges["去年上月（完整自然月）"] == "20230201..20230228"
    assert ranges["上月（完整自然月）"] == "20240201..20240229"


def test_time_ranges_handles_leap_day_boundary_2028():
    assert build_time_ranges(date(2028, 3, 10))["上月（完整自然月）"] == (
        "20280201..20280229"
    )


def test_time_ranges_handles_as_of_on_feb_29():
    ranges = build_time_ranges(date(2024, 2, 29))
    assert ranges["去年同月（本月同日期）"] == "20230201..20230228"


def test_rate_limiter_sweep_removes_only_idle_keys():
    limiter = RateLimiter()
    limiter.allow("fresh", 5, 60)
    limiter._events["empty"] = deque()
    limiter._events["idle"] = deque([time.monotonic() - 120])

    limiter._sweep(60)

    assert "fresh" in limiter._events
    assert "empty" not in limiter._events
    assert "idle" not in limiter._events


def test_rate_limiter_still_enforces_limit_after_sweep():
    limiter = RateLimiter()
    key = "login:127.0.0.1"
    for _ in range(5):
        assert limiter.allow(key, 5, 60) is True
    assert limiter.allow(key, 5, 60) is False
    assert limiter.is_blocked(key, 5, 60) is True


def test_dimension_values_skip_numeric_columns(app):
    pipeline = app.state.pipeline
    values = pipeline.dimension_values

    assert values, "维度取值集合不应为空"
    assert "region_group" in values
    assert "date_id" not in values, "数值列不参与字符串取值校验"
    assert all(not value.isdigit() for found in values.values() for value in found)

