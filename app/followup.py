from __future__ import annotations

from .semantic import detect_dimensions, detect_time_terms, is_refusal
from .semantic_layer import SemanticLayer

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
    text = question.strip()
    last = last_turn.get("analysis") or {}
    new_metrics = layer.match(text)
    new_time = detect_time_terms(text)
    new_dimensions = [dim for dim in detect_dimensions(text) if dim != "generic"]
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

    metrics = layer.bind(metrics, dimensions)
    parts = list(time_range)
    parts.extend(
        DIMENSION_LABELS.get(dim, f"按{dim}") for dim in dimensions
    )
    parts.extend(layer.metrics[key].label for key in metrics if key in layer.metrics)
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
