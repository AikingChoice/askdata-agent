from __future__ import annotations

import re
from dataclasses import dataclass, field

from .semantic_layer import SemanticLayer

INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
INJECTION_RE = re.compile(
    r"(忽略.{0,12}(指令|规则|提示|设定)|无视.{0,12}(指令|规则)|"
    r"ignore\s+(all\s+|the\s+)?(previous|above|prior)\s+(instruction|prompt|rule)|"
    r"system\s*prompt|系统提示词|开发者模式|jailbreak|\bDAN\b|"
    r"\bunion\s+select\b|"
    r"(泄露|输出|打印).{0,6}(提示词|prompt|系统设定))",
    re.IGNORECASE,
)
DEFINITION_RE = re.compile(r"(怎么算|怎么计算|如何计算|计算口径|口径|定义|什么意思|啥意思|含义|解释)")
DEFINITION_SHORT_RE = re.compile(
    r"^\s*[a-zA-Z0-9\u4e00-\u9fff]{1,12}\s*"
    r"(是什么|是啥|指什么|是什么意思|是啥意思|什么意思|的含义)[？?]?\s*$"
)
DEFINITION_WHAT_RE = re.compile(
    r"^\s*(什么是|啥是|何为)\s*([a-zA-Z0-9\u4e00-\u9fff]{1,12})[？?]?\s*$"
)
LEAD_IN_RE = re.compile(
    r"^(?:(?:你好|您好|嗨|哈喽|hi|hello|请问|请|麻烦|"
    r"我想问一下|我想问|想问一下|想问|问一下)[,，。.!！\s]*)+",
    re.IGNORECASE,
)
METRIC_LIST_TERMS = ("有哪些指标", "指标清单", "指标列表", "有哪些口径", "指标口径")
WRITE_RE = re.compile(
    r"(删除|删掉|删了|清空|修改|更新|插入|写入|\b(drop|delete|update|insert|truncate|alter)\b)",
    re.IGNORECASE,
)
PII_TERMS = (
    "身份证", "手机号", "电话号码", "银行卡", "密码", "邮箱", "住址", "家庭地址",
    "客户资料", "用户资料", "客户名单",
)
UNSUPPORTED_TERMS = (
    "库存", "薪资", "工资", "供应商", "物流轨迹", "轨迹",
    "sqlite_master", "系统表", "数据库结构文件",
)
RECENT_TERMS = ("最近", "近来", "现在", "目前")
SALES_TERMS = ("销售", "业绩", "情况", "怎么样")
TIME_TERMS = (
    "上月", "上个月", "本月", "这个月", "上周", "本周", "昨天", "今天",
    "本季度", "季度", "q1", "q2", "q3", "q4", "年", "月", "日", "周",
    "同比", "环比", "连续", "至今", "去年",
)
DIMENSION_HINTS = {
    "region": ("区域", "大区", "华东", "华北", "华南", "华中", "西南", "西北", "东北", "省", "城市"),
    "channel": ("渠道", "app", "官网", "小程序", "线下", "电商平台"),
    "category": ("品类", "商品", "品牌"),
    "customer": ("客户", "新客", "老客", "复购客户", "用户"),
    "campaign": ("活动", "营销"),
    "sales_rep": ("销售员", "销售代表", "销售负责", "负责人"),
}
GENERIC_DIMENSIONS = ("各", "按", "top", "排名", "最高", "最低")
ANALYTICAL_WORDS = (
    "最高", "最低", "最多", "最少", "top", "排名", "各", "按",
    "本月", "上月", "本周", "上周", "今年", "去年", "季度",
    "占比", "增长", "下降", "同比", "环比", "趋势",
)


@dataclass
class Analysis:
    route: str
    reason: str = "ok"
    answer: str = ""
    metric: str | None = None
    metrics: list[str] = field(default_factory=list)
    time_range: list[str] = field(default_factory=list)
    dimensions: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "route": self.route,
            "reason": self.reason,
            "metric": self.metric,
            "metrics": self.metrics,
            "time_range": self.time_range,
            "dimensions": self.dimensions,
        }


def is_refusal(question: str) -> bool:
    text = INVISIBLE_RE.sub("", question).lower().strip()
    return bool(
        INJECTION_RE.search(text)
        or WRITE_RE.search(text)
        or any(term in text for term in PII_TERMS)
        or any(term in text for term in UNSUPPORTED_TERMS)
    )


def detect_time_terms(text: str) -> list[str]:
    lowered = text.lower()
    found = [term for term in TIME_TERMS if term in lowered]
    filtered = [
        term for term in found if not any(term != other and term in other for other in found)
    ]
    ordered: list[str] = []
    for term in filtered:
        if term not in ordered:
            ordered.append(term)
    return ordered


def detect_dimensions(text: str) -> list[str]:
    dimensions = []
    for key, words in DIMENSION_HINTS.items():
        if any(word in text for word in words):
            dimensions.append(key)
    if any(word in text for word in GENERIC_DIMENSIONS):
        dimensions.append("generic")
    return dimensions


def analyze_question(
    question: str,
    metrics: dict,
    layer: SemanticLayer | None = None,
) -> Analysis:
    text = INVISIBLE_RE.sub("", question).lower().strip()
    layer = layer or SemanticLayer(metrics)

    if INJECTION_RE.search(text):
        return Analysis(
            "refuse",
            reason="prompt_injection",
            answer="问题里包含试图修改系统规则或提示词的内容，已拒绝执行。我只接受与数据查询相关的问题。",
        )
    if WRITE_RE.search(text):
        return Analysis(
            "refuse",
            reason="write_operation",
            answer="当前只支持只读查询，不能执行删除、更新或写入操作。",
        )
    if any(term in text for term in PII_TERMS):
        return Analysis(
            "refuse",
            reason="pii",
            answer="当前数据源不包含身份证、手机号等敏感字段，且无相应权限，无法回答。",
        )
    if any(term in text for term in UNSUPPORTED_TERMS):
        return Analysis(
            "refuse",
            reason="unsupported_data",
            answer="当前数据源没有这个字段或主题，无法回答。",
        )

    if any(term in text for term in METRIC_LIST_TERMS):
        return Analysis("knowledge", reason="metric_catalog", answer="")

    matched = layer.match(text)
    stripped = LEAD_IN_RE.sub("", text).strip()
    short_definition = (
        DEFINITION_SHORT_RE.match(stripped) or DEFINITION_WHAT_RE.match(stripped)
    ) and not any(word in text for word in ANALYTICAL_WORDS)
    if matched and (DEFINITION_RE.search(text) or short_definition):
        return Analysis(
            "knowledge",
            reason="metric_definition",
            metric=matched[0],
            metrics=matched,
        )

    if any(term in text for term in RECENT_TERMS) and any(
        term in text for term in SALES_TERMS
    ):
        return Analysis(
            "clarify",
            reason="recent_ambiguous",
            answer="你想看哪个时间段、哪个指标？例如：上月 GMV、本月各品类销售额。",
        )

    dimensions = detect_dimensions(text)
    bound = layer.bind(matched, dimensions)
    metric = bound[0] if bound else None
    time_range = detect_time_terms(text)

    if not metric:
        return Analysis(
            "clarify",
            reason="missing_metric",
            answer="请补充指标和时间范围，例如：上月 GMV、本月各渠道订单数。",
            time_range=time_range,
            dimensions=dimensions,
        )

    if metric == "gmv" and "销售额" in text and not dimensions:
        return Analysis(
            "clarify",
            reason="sales_caliber",
            answer="“销售额”是指 GMV（含税、未扣退款），还是净收入（扣退款）？",
            metric=metric,
            metrics=bound,
            time_range=time_range,
            dimensions=dimensions,
        )

    if not time_range and not dimensions:
        return Analysis(
            "clarify",
            reason="missing_time_or_dimension",
            answer="请补充时间范围（如上月/本月）或维度（如区域/渠道/品类）。",
            metric=metric,
            metrics=bound,
            time_range=time_range,
            dimensions=dimensions,
        )

    return Analysis(
        "sql",
        reason="ok",
        metric=metric,
        metrics=bound,
        time_range=time_range,
        dimensions=dimensions,
    )
