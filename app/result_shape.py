from __future__ import annotations

import re

MULTI_MONTH_RE = re.compile(r"\d{1,2}\s*月\s*(?:和|与|、|,)\s*\d{1,2}\s*月")
MONTH_COLUMN_RE = re.compile(r"month|月份|月", re.IGNORECASE)


def wants_month_pivot(question: str) -> bool:
    return bool(MULTI_MONTH_RE.search(question or ""))


def _is_number(value) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def _month_label(value) -> str:
    text = str(value).strip()
    return re.sub(r"[^0-9A-Za-z]+", "_", text).strip("_") or "month"


def _month_sort_key(label: str) -> tuple[int, str]:
    """按数值排序，避免 "10" 排在 "9" 前面（字符串比较的错误顺序）。"""
    digits = re.sub(r"\D", "", label)
    return (int(digits) if digits else 0, label)


def pivot_months(columns: list[str], rows: list[dict]) -> tuple[list[str], list[dict]]:
    if not columns or not rows:
        return columns, rows
    month_column = next(
        (
            column
            for column in columns
            if MONTH_COLUMN_RE.search(column)
            and len({str(row.get(column)) for row in rows}) <= 12
        ),
        None,
    )
    if not month_column:
        return columns, rows

    metric_columns = [
        column
        for column in columns
        if column != month_column
        and rows
        and all(row.get(column) is None or _is_number(row.get(column)) for row in rows)
    ]
    group_columns = [
        column for column in columns if column != month_column and column not in metric_columns
    ]
    if not metric_columns:
        return columns, rows

    months: list[str] = []
    for row in rows:
        label = _month_label(row.get(month_column))
        if label not in months:
            months.append(label)
    months.sort(key=_month_sort_key)

    grouped: dict[tuple, dict] = {}
    for row in rows:
        key = tuple(row.get(column) for column in group_columns)
        target = grouped.setdefault(
            key,
            {
                column: row.get(column) for column in group_columns
            },
        )
        for metric in metric_columns:
            target[f"{label_for(row.get(month_column))}_{metric}"] = row.get(metric)

    out_columns = list(group_columns)
    for month in months:
        for metric in metric_columns:
            out_columns.append(f"{month}_{metric}")
    for target in grouped.values():
        for column in out_columns:
            target.setdefault(column, None)
    return out_columns, list(grouped.values())


def label_for(value) -> str:
    return _month_label(value)
