from __future__ import annotations

import re

from .semantic import DEFINITION_RE, METRIC_LIST_TERMS, detect_dimensions, is_refusal
from .semantic_layer import SemanticLayer
from .time_ranges import detect_time_terms

CONTINUATION_PREFIXES = ("那", "呢", "换成", "改成", "再看", "继续", "还有", "这个", "该")
DIMENSION_LABELS = {
    "region": "各区域",
    "city": "各城市",
    "channel": "各渠道",
    "category": "各品类",
    "brand": "各品牌",
    "customer": "各客户分层",
    "customer_segment": "各客户分层",
    "campaign": "各活动",
    "sales_rep": "各销售员",
}


def _is_fragment(text: str, has_metric: bool, has_time: bool, has_dimension: bool) -> bool:
    stripped = text.strip()
    if stripped.startswith(CONTINUATION_PREFIXES) or stripped.endswith("呢"):
        return True
    return len(stripped) <= 6 and (has_metric or has_time or has_dimension)


def resolve_followup(
    question: str,
    last_turn: dict | None,
    layer: SemanticLayer,
) -> tuple[str, dict]:
    """把“那本月呢 / 各区域呢”改写成可独立分析的问题。"""
    if not last_turn or is_refusal(question):
        return question, {}
    text = question.strip().lower().rstrip("？?。！!")
    if DEFINITION_RE.search(text) or any(term in text for term in METRIC_LIST_TERMS):
        return question, {}
    if "是什么" in text or "什么是" in text or "是啥" in text:
        return question, {}
    last = last_turn.get("analysis") or {}
    new_metrics = layer.match(text)
    new_time = detect_time_terms(text)
    new_dimensions = [dim for dim in detect_dimensions(text) if dim != "generic"]
    if new_metrics and (new_time or new_dimensions):
        # 完整问题保留原文，避免丢掉排名、过滤条件或时间范围。
        if new_time or not last.get("time_range"):
            return question, {}
        if not text.startswith(CONTINUATION_PREFIXES) and not text.endswith("呢"):
            return question, {}
    if not new_metrics and re.search(r"为什么|为啥|原因", text) and last.get("metrics"):
        last_time = list(last.get("time_range", []))
        last_metrics = [key for key in last.get("metrics", []) if key in layer.metrics]
        if last_metrics:
            prefix = "" if new_time else " ".join(last_time)
            metric_label = layer.metrics[last_metrics[0]].label
            standalone = f"{prefix} {metric_label} {question.strip()}".strip()
            return standalone, {
                "from_session": True,
                "previous_question": last_turn.get("question", ""),
                "metric_keys": last_metrics,
                "time_range": new_time or last_time,
                "dimensions": new_dimensions or list(last.get("dimensions", [])),
            }
    if not (new_metrics or new_time or new_dimensions):
        return question, {}
    fragment = _is_fragment(text, bool(new_metrics), bool(new_time), bool(new_dimensions))
    if not fragment:
        return question, {}

    last_metrics = [key for key in last.get("metrics", []) if key in layer.metrics]
    last_time = list(last.get("time_range", []))
    last_dimensions = [dim for dim in last.get("dimensions", []) if dim != "generic"]

    metrics = new_metrics or last_metrics
    time_range = new_time or last_time
    if new_dimensions:
        dimensions = new_dimensions
    elif new_metrics:
        dimensions = []
    else:
        dimensions = last_dimensions
    if not metrics:
        return question, {}

    if not new_metrics and not {"category", "brand"}.intersection(dimensions):
        base = {value: key for key, value in layer.GRAIN_UPGRADES.items()}
        metrics = [base.get(key, key) for key in metrics]
    metrics = layer.bind(metrics, dimensions)
    parts = list(time_range)
    for dim in dimensions:
        if dim == "category" and "category_gmv" in metrics:
            continue
        parts.append(DIMENSION_LABELS.get(dim, f"按{dim}"))
    parts.extend(layer.metrics[key].label for key in metrics if key in layer.metrics)
    ranking = re.search(r"top\s*\d+|前[一二三四五六七八九十\d]+", text)
    if not ranking and not new_metrics and not new_dimensions:
        ranking = re.search(
            r"top\s*\d+|前[一二三四五六七八九十\d]+", last_turn.get("resolved_question", ""), re.I
        )
    if ranking:
        parts.append(ranking[0])
    standalone = " ".join(part for part in parts if part)
    if not standalone or standalone == question:
        return question, {}

    return standalone, {
        "from_session": True,
        "previous_question": last_turn.get("question", ""),
        "metric_keys": metrics,
        "time_range": time_range,
        "dimensions": dimensions,
    }
