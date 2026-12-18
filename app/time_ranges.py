from __future__ import annotations

import re
from datetime import date, timedelta

DATE_TERM_RE = re.compile(
    r"(?<!\d)(?:\d{4}\s*年\s*)?\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?"
    r"|(?<!\d)\d{4}\s*年(?!\s*\d{1,2}\s*月)"
    r"|(?<!\d)\d{4}-\d{1,2}(?:-\d{1,2})?(?!\d)"
    r"|(?<!\d)\d{8}(?!\d)"
    r"|上月同期|去年上月|去年同月|上个月|这个月|上月|本月|上周|本周|昨天|今天"
    r"|上季度|本季度|最?近\s*\d+\s*天|今年|去年|[同环]比|至今|q[1-4]|季度|年|月|日|周",
    re.IGNORECASE,
)


def detect_time_terms(text: str) -> list[str]:
    # 保留完整的月份和日期，供追问继承。例如“10 月”不能只留下一个“月”。
    return [re.sub(r"\s+", "", term) for term in DATE_TERM_RE.findall(text)]


def resolve_date_range(as_of: date, terms: list[str]) -> tuple[date, date] | None:
    """只解析可确定的单个闭区间。多期对比等复杂请求交给模型。"""
    if len(terms) != 1:
        return None
    term = {"上个月": "上月", "这个月": "本月"}.get(terms[0], terms[0])
    for name, value in build_time_ranges(as_of).items():
        if name.split("（")[0] == term:
            start, end = value.split("..")
            return date.fromisoformat(start), date.fromisoformat(end)
    recent = re.fullmatch(r"最?近(\d{1,3})天", term)
    if recent and int(recent[1]):
        return as_of - timedelta(days=int(recent[1]) - 1), as_of
    if term in ("今年", "去年"):
        year = as_of.year - (term == "去年")
        return date(year, 1, 1), min(date(year, 12, 31), as_of)
    year_only = re.fullmatch(r"(\d{4})年", term)
    if year_only:
        year = int(year_only[1])
        if year > as_of.year:
            return None
        return date(year, 1, 1), min(date(year, 12, 31), as_of)
    try:
        if re.fullmatch(r"\d{8}", term):
            start = date.fromisoformat(term)
            return (start, start) if start <= as_of else None
        normalized = term.replace("年", "-").replace("月", "-").rstrip("日号-")
        match = re.fullmatch(r"(?:(\d{4})-)?(\d{1,2})(?:-(\d{1,2}))?", normalized)
        if not match:
            return None
        year, month, day = match.groups()
        start = date(int(year or as_of.year), int(month), int(day or 1))
        if start > as_of:
            return None
        return start, start if day else min(_month_end(start), as_of)
    except ValueError:
        return None


def _fmt(value: date) -> str:
    return value.strftime("%Y%m%d")


def _month_start(value: date) -> date:
    return value.replace(day=1)


def _month_end(value: date) -> date:
    if value.month == 12:
        return value.replace(day=31)
    return value.replace(day=1, month=value.month + 1) - timedelta(days=1)


def _shift_month(value: date, months: int) -> date:
    month_index = value.year * 12 + (value.month - 1) + months
    year, month = divmod(month_index, 12)
    return date(year, month + 1, 1)


def _safe_date(year: int, month: int, day: int) -> date:
    """按目标月份的实际天数裁剪日期，避免闰年 2/29 落到平年时抛 ValueError。"""
    first = date(year, month, 1)
    return date(year, month, min(day, _month_end(first).day))


def build_time_ranges(as_of: date) -> dict[str, str]:
    monday = as_of - timedelta(days=as_of.weekday())
    last_week_end = monday - timedelta(days=1)
    last_week_start = last_week_end - timedelta(days=6)

    this_month_start = _month_start(as_of)
    last_month_start = _shift_month(this_month_start, -1)
    last_month_end = this_month_start - timedelta(days=1)

    quarter_start_month = ((as_of.month - 1) // 3) * 3 + 1
    quarter_start = date(as_of.year, quarter_start_month, 1)
    prev_quarter_end = quarter_start - timedelta(days=1)
    prev_quarter_start = date(
        prev_quarter_end.year, ((prev_quarter_end.month - 1) // 3) * 3 + 1, 1
    )

    last_year_month_start = date(as_of.year - 1, as_of.month, 1)
    last_year_month_end = _safe_date(as_of.year - 1, as_of.month, as_of.day)
    last_month_same_days = _safe_date(
        last_month_start.year, last_month_start.month, as_of.day
    )
    prev_year_last_month_start = date(
        last_month_start.year - 1, last_month_start.month, 1
    )
    prev_year_last_month_end = _month_end(prev_year_last_month_start)

    return {
        "今天": f"{_fmt(as_of)}..{_fmt(as_of)}",
        "昨天": f"{_fmt(as_of - timedelta(days=1))}..{_fmt(as_of - timedelta(days=1))}",
        "最近7天": f"{_fmt(as_of - timedelta(days=6))}..{_fmt(as_of)}",
        "本周（周一至截止）": f"{_fmt(monday)}..{_fmt(as_of)}",
        "上周（完整自然周）": f"{_fmt(last_week_start)}..{_fmt(last_week_end)}",
        "本月（月初至截止）": f"{_fmt(this_month_start)}..{_fmt(as_of)}",
        "上月（完整自然月）": f"{_fmt(last_month_start)}..{_fmt(last_month_end)}",
        "上月同期（同日期）": f"{_fmt(last_month_start)}..{_fmt(last_month_same_days)}",
        "本季度（季度初至截止）": f"{_fmt(quarter_start)}..{_fmt(as_of)}",
        "上季度（完整季度）": f"{_fmt(prev_quarter_start)}..{_fmt(prev_quarter_end)}",
        "去年同月（本月同日期）": f"{_fmt(last_year_month_start)}..{_fmt(last_year_month_end)}",
        "去年上月（完整自然月）": f"{_fmt(prev_year_last_month_start)}..{_fmt(prev_year_last_month_end)}",
    }


def format_time_ranges(ranges: dict[str, str]) -> str:
    lines = ["## 已解析时间区间（date_id 为 YYYYMMDD，直接使用，不要自行推算）"]
    for label, value in ranges.items():
        lines.append(f"- {label}: {value}")
    return "\n".join(lines)
