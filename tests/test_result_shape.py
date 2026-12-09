from app.result_shape import pivot_months, wants_month_pivot


def test_detects_multi_month_question():
    assert wants_month_pivot("10 月和 11 月各区域退款率")
    assert not wants_month_pivot("上月 GMV 是多少？")
    assert not wants_month_pivot("8-10 月连续 3 个月 GMV 增长")


def test_pivot_long_month_table_to_one_row_per_group():
    columns = ["region_group", "month_num", "refund_rate"]
    rows = [
        {"region_group": "华东", "month_num": "2026-10", "refund_rate": 0.0658},
        {"region_group": "华东", "month_num": "2026-11", "refund_rate": 0.0276},
        {"region_group": "华中", "month_num": "2026-10", "refund_rate": 0.0},
    ]
    out_columns, out_rows = pivot_months(columns, rows)
    assert len(out_rows) == 2
    assert out_columns[0] == "region_group"
    first = out_rows[0]
    assert first["2026_10_refund_rate"] == 0.0658
    assert first["2026_11_refund_rate"] == 0.0276
    second = out_rows[1]
    assert second["2026_10_refund_rate"] == 0.0
    assert second["2026_11_refund_rate"] is None
