from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

import sqlglot
from sqlglot import exp

from .hybrid import HybridIndex


def sql_date_range(sql: str) -> tuple[date, date] | None:
    """从最终 SQL 中识别一个明确的日期闭区间，不用问题中的期望值冒充执行范围。"""
    tree = sqlglot.parse_one(sql, read="sqlite")
    bounds: dict[str, date] = {}
    dates = {"date_id", "refund_date_id", "register_date_id"}
    for where in tree.find_all(exp.Where):
        for cond in where.find_all(exp.Between, exp.EQ, exp.GTE, exp.GT, exp.LTE, exp.LT):
            if not isinstance(cond.this, exp.Column) or cond.this.name.lower() not in dates:
                continue
            if cond.find_ancestor(exp.Or, exp.Not, exp.Where) is not where:
                return None
            if isinstance(cond, exp.Between):
                values = {"start": cond.args["low"], "end": cond.args["high"]}
            elif isinstance(cond, exp.EQ):
                values = {"start": cond.expression, "end": cond.expression}
            else:
                key = "start" if isinstance(cond, (exp.GT, exp.GTE)) else "end"
                values = {key: cond.expression}
            for key, value in values.items():
                if key in bounds or not isinstance(value, exp.Literal):
                    return None
                try:
                    day = date.fromisoformat(str(value.this))
                    if isinstance(cond, exp.GT):
                        day += timedelta(days=1)
                    if isinstance(cond, exp.LT):
                        day -= timedelta(days=1)
                except (ValueError, OverflowError):
                    return None
                bounds[key] = day
    return (bounds["start"], bounds["end"]) if len(bounds) == 2 else None


@dataclass(frozen=True)
class MetricContract:
    key: str
    label: str
    definition: str
    formula: str
    grain: str
    time_column: str
    source_tables: tuple[str, ...]
    dimensions: tuple[str, ...]
    synonyms: tuple[str, ...]
    caveats: str
    require_cancelled_filter: bool
    forbid_columns: tuple[str, ...]
    display_format: str = "number"


@dataclass(frozen=True)
class CaliberIssue:
    metric: str
    code: str
    message: str
    hard: bool

    def as_dict(self) -> dict:
        return {
            "metric": self.metric,
            "code": self.code,
            "message": self.message,
            "hard": self.hard,
        }


def _infer_format(rows: list[dict] | None, column: str) -> str:
    values = [row.get(column) for row in (rows or [])]
    values = [value for value in values if value is not None]
    if values and all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in values
    ):
        return "number"
    return "text"


class SemanticLayer:
    """把 metrics.yml 从提示词文本升级为可绑定、可校验的指标契约。"""

    GRAIN_UPGRADES = {
        "gmv": "category_gmv",
        "gross_margin": "category_gross_margin",
    }

    def __init__(self, document: dict, dimension_values: dict[str, set[str]] | None = None):
        self.document = document
        self.dimension_values = {
            key.lower(): values for key, values in (dimension_values or {}).items()
        }
        self.dimensions: dict[str, dict] = document.get("dimensions", {})
        rules = document.get("caliber_rules", {})
        self.metrics: dict[str, MetricContract] = {}
        for section in ("metrics", "derived_metrics", "supporting_measures"):
            for key, item in document.get(section, {}).items():
                rule = rules.get(key, {})
                self.metrics[key] = MetricContract(
                    key=key,
                    label=item.get("label", key),
                    definition=item.get("definition", ""),
                    formula=item.get("formula", "").strip(),
                    grain=item.get("grain", ""),
                    time_column=item.get("time_column", ""),
                    source_tables=tuple(item.get("source_tables", [])),
                    dimensions=tuple(item.get("dimensions", [])),
                    synonyms=tuple(item.get("synonyms", [])),
                    caveats=item.get("caveats", ""),
                    require_cancelled_filter=bool(rule.get("require_cancelled_filter", False)),
                    forbid_columns=tuple(rule.get("forbid_columns", [])),
                    display_format=str(item.get("format", "number")),
                )
        self.aliases = self._build_aliases()
        self.column_labels = self._build_column_labels()

    def _build_aliases(self) -> dict[str, str]:
        aliases: dict[str, str] = {}
        for key, contract in self.metrics.items():
            for alias in (key, contract.label, *contract.synonyms):
                if alias:
                    aliases[str(alias).lower()] = key
        return aliases

    _DEFAULT_COLUMN_LABELS: dict[str, str] = {
        "month": "月份",
        "year_month": "月份",
        "month_num": "月份",
        "year_num": "年份",
        "date": "日期",
        "full_date": "日期",
        "product_name": "商品名称",
        "quantity": "销量",
        "total_quantity": "销量",
        "total_qty": "销量",
        "sales_volume": "销量",
        "sales_qty": "销量",
        "unit_count": "销量",
        "refund_reason": "退款原因",
        "refund_count": "退款单数",
        "total_refund": "退款金额",
        "total_sales": "销售额",
        "gross_profit": "毛利",
        "customer_count": "客户数",
        "order_cnt": "订单数",
    }

    def _build_column_labels(self) -> dict[str, str]:
        labels: dict[str, str] = dict(self._DEFAULT_COLUMN_LABELS)
        for key, item in self.dimensions.items():
            column = self.dimension_column(key)
            if not column:
                continue
            name = column.split(".")[-1].lower()
            labels[name] = item.get("label") or name
            for name_, label in (item.get("column_labels") or {}).items():
                labels[str(name_).lower()] = str(label)
        return labels

    def match(self, text: str) -> list[str]:
        """最长别名优先，返回互不重叠的指标，支持一题多指标。"""
        lowered = (text or "").lower()
        spans: list[tuple[int, int, str]] = []
        for alias in sorted(self.aliases, key=len, reverse=True):
            start = lowered.find(alias)
            while start != -1:
                end = start + len(alias)
                if not any(not (end <= s or start >= e) for s, e, _ in spans):
                    spans.append((start, end, self.aliases[alias]))
                    break
                start = lowered.find(alias, start + 1)
        spans.sort()
        keys: list[str] = []
        for _, _, key in spans:
            if key not in keys:
                keys.append(key)
        return keys

    def bind(self, metric_keys: list[str], dimensions: list[str] | None = None) -> list[str]:
        """品类/品牌粒度自动切换到明细口径指标，避免订单金额 JOIN 明细后 fan-out。"""
        item_level = {"category", "brand"} & set(dimensions or [])
        bound: list[str] = []
        for key in metric_keys:
            upgrade = self.GRAIN_UPGRADES.get(key) if item_level else None
            resolved = upgrade if upgrade in self.metrics else key
            if resolved not in bound:
                bound.append(resolved)
        return bound

    def contract(self, key: str) -> MetricContract | None:
        return self.metrics.get(key)

    def required_tables(
        self,
        metric_keys: list[str] | tuple[str, ...],
        dimension_keys: list[str] | tuple[str, ...] | None = None,
        time_range: list[str] | tuple[str, ...] | None = None,
    ) -> list[str]:
        """从已绑定的指标与维度契约中提取确定性必需表，供选表阶段优先置顶。"""
        tables: list[str] = []

        def add(name: str | None) -> None:
            if name and name not in tables:
                tables.append(name)

        for key in metric_keys:
            contract = self.metrics.get(key)
            if contract:
                for table in contract.source_tables:
                    add(table)
        for dim in dimension_keys or ():
            info = self.dimensions.get(dim)
            if not info and dim == "customer":
                info = self.dimensions.get("customer_segment")
            if info:
                add(info.get("table"))
        if time_range:
            date_info = self.dimensions.get("date") or {}
            add(date_info.get("table"))
        return tables

    def metric_documents(self) -> list[tuple[str, str]]:
        documents = []
        for contract in self.metrics.values():
            text = " ".join(
                [
                    contract.key,
                    contract.label,
                    contract.definition,
                    contract.formula,
                    " ".join(contract.synonyms),
                    contract.caveats,
                    " ".join(contract.source_tables),
                    contract.grain,
                ]
            )
            documents.append((contract.key, text))
        return documents

    def retrieve(self, question: str, k: int = 3) -> list[str]:
        index = HybridIndex(self.metric_documents())
        return [hit.doc_id for hit in index.search(question, k=k, mode="hybrid")]

    def dimension_column(self, key: str) -> str | None:
        dimension = self.dimensions.get(key)
        if not dimension:
            return None
        column = (
            dimension.get("group_by")
            or dimension.get("name_column")
            or dimension.get("key")
        )
        table = dimension.get("table")
        return f"{table}.{column}" if table and column else column

    def prompt_contract(
        self,
        metric_keys: list[str],
        dimension_keys: list[str],
        time_range: list[str] | None = None,
    ) -> str:
        contracts = [self.metrics[key] for key in metric_keys if key in self.metrics]
        if not contracts:
            return "（未绑定到语义层指标，请按 schema 与常识选择最小口径，并在结果中标注。）"

        lines = ["## 指标契约（语义层解析结果，公式/过滤/表必须一致）"]
        for contract in contracts:
            lines.append(f"### {contract.label} ({contract.key})")
            lines.append(f"定义：{contract.definition}")
            lines.append(f"SQL 表达式：{contract.formula}")
            if contract.grain:
                lines.append(f"粒度：{contract.grain}")
            if contract.time_column:
                lines.append(f"时间列：{contract.time_column}")
            lines.append(f"必需表：{', '.join(contract.source_tables)}")
            if contract.require_cancelled_filter:
                lines.append("必需过滤：排除 status = 'cancelled'（保留该字面量）")
            if contract.forbid_columns:
                lines.append(f"禁止使用列：{', '.join(contract.forbid_columns)}")
            if contract.caveats:
                lines.append(f"注意：{contract.caveats}")

        usable = [key for key in dimension_keys if key in self.dimensions]
        if usable:
            lines.append("## 维度映射（GROUP BY 必须用业务列）")
            for key in usable:
                column = self.dimension_column(key)
                if column:
                    lines.append(f"- {key} -> {column}")
        if time_range:
            lines.append(f"## 时间线索\n- {'、'.join(time_range)}")

        others = [key for key in self.metrics if key not in metric_keys]
        if others:
            lines.append("## 其他可用指标（仅名称，未绑定不要展开）")
            lines.append(", ".join(others))
        return "\n".join(lines)

    def check(
        self,
        sql: str,
        metric_keys: list[str],
        dimension_keys: list[str] | None = None,
        question: str = "",
        expected_period: tuple[date, date] | None = None,
        actual_period: tuple[date, date] | None = None,
    ) -> list[CaliberIssue]:
        contracts = [self.metrics[key] for key in metric_keys if key in self.metrics]
        if not sql:
            return []
        try:
            tree = sqlglot.parse_one(sql, read="sqlite")
        except sqlglot.errors.ParseError:
            return []

        tables = {table.name.lower() for table in tree.find_all(exp.Table)}
        columns = {column.name.lower() for column in tree.find_all(exp.Column)}
        literals = {
            literal.this.lower()
            for literal in tree.find_all(exp.Literal)
            if literal.is_string
        }

        issues: list[CaliberIssue] = []
        uses_ranking = re.search(r"row_number\s*\(", sql, re.IGNORECASE)
        if (
            "中位数" in (question or "")
            and re.search(r"\bavg\s*\(", sql, re.IGNORECASE)
            and not uses_ranking
        ):
            issues.append(
                CaliberIssue(
                    "median",
                    "median_uses_avg",
                    "中位数不能用 AVG 计算，请用排序 + 窗口函数或子查询",
                    True,
                )
            )
        for contract in contracts:
            missing = [
                table for table in contract.source_tables if table.lower() not in tables
            ]
            if missing:
                issues.append(
                    CaliberIssue(
                        contract.key,
                        "missing_table",
                        f"{contract.label} 口径缺少表：{', '.join(missing)}",
                        True,
                    )
                )
            if contract.require_cancelled_filter and "cancelled" not in literals:
                issues.append(
                    CaliberIssue(
                        contract.key,
                        "missing_cancelled_filter",
                        f"{contract.label} 必须排除取消订单（status <> 'cancelled'）",
                        True,
                    )
                )
            forbidden = [column for column in contract.forbid_columns if column in columns]
            if forbidden:
                issues.append(
                    CaliberIssue(
                        contract.key,
                        "forbidden_column",
                        f"{contract.label} 口径不允许使用列：{', '.join(forbidden)}",
                        True,
                    )
                )

        issues.extend(self._check_cost_proration(tree, contracts))
        issues.extend(self._check_dimension_values(tree))
        issues.extend(self._check_dimensions(tree, dimension_keys or [], question))
        if expected_period:
            # 复杂同比、条件聚合等表达式不能简单推断区间；可确定的错误必须修复。
            date_columns = {
                "date_id", "refund_date_id", "register_date_id", "date_value",
                "year_num", "month_num", "quarter_num", "week_num",
            }
            has_filter = any(
                col.name.lower() in date_columns and col.find_ancestor(exp.Where, exp.If, exp.Having)
                for col in tree.find_all(exp.Column)
            )
            if (actual_period and actual_period != expected_period) or not has_filter:
                start, end = expected_period
                issues.append(CaliberIssue(
                    "date", "date_range_mismatch",
                    f"应按指定时间范围过滤：{start:%Y%m%d} 至 {end:%Y%m%d}", True,
                ))
        return issues

    def _check_dimension_values(self, tree) -> list[CaliberIssue]:
        if not self.dimension_values:
            return []
        issues: list[CaliberIssue] = []
        seen: set[tuple[str, str]] = set()
        for node in tree.find_all(exp.EQ, exp.NEQ):
            sides = ((node.this, node.expression), (node.expression, node.this))
            for column, literal in sides:
                if not isinstance(column, exp.Column) or not isinstance(literal, exp.Literal):
                    continue
                if not literal.is_string:
                    continue
                value = str(literal.this)
                allowed = self.dimension_values.get(column.name.lower())
                if allowed and value not in allowed and (column.name, value) not in seen:
                    seen.add((column.name, value))
                    issues.append(
                        CaliberIssue(
                            column.name,
                            "invalid_dimension_value",
                            f"{column.name} 取值 {value!r} 不在允许集合内："
                            f"{', '.join(sorted(allowed)[:8])}",
                            True,
                        )
                    )
        for node in tree.find_all(exp.In):
            if not isinstance(node.this, exp.Column):
                continue
            allowed = self.dimension_values.get(node.this.name.lower())
            if not allowed:
                continue
            for literal in node.expressions:
                if not isinstance(literal, exp.Literal) or not literal.is_string:
                    continue
                value = str(literal.this)
                if value not in allowed and (node.this.name, value) not in seen:
                    seen.add((node.this.name, value))
                    issues.append(
                        CaliberIssue(
                            node.this.name,
                            "invalid_dimension_value",
                            f"{node.this.name} 取值 {value!r} 不在允许集合内："
                            f"{', '.join(sorted(allowed)[:8])}",
                            True,
                        )
                    )
        return issues

    def _check_cost_proration(self, tree, contracts: list[MetricContract]) -> list[CaliberIssue]:
        margin_metrics = {
            "gross_margin",
            "category_gross_margin",
        } & {contract.key for contract in contracts}
        if not margin_metrics:
            return []
        for division in tree.find_all(exp.Div):
            numerator = division.this
            if not isinstance(numerator, exp.Mul):
                continue
            children = [numerator.this, numerator.expression]
            flags = [
                any("cost" in column.name.lower() for column in child.find_all(exp.Column))
                or (isinstance(child, exp.Column) and "cost" in child.name.lower())
                for child in children
            ]
            scaled = any(flags) and any(
                not flags[index] and not isinstance(children[index], exp.Literal)
                for index in range(len(children))
            )
            if scaled:
                return [
                    CaliberIssue(
                        sorted(margin_metrics)[0],
                        "cost_proration",
                        "毛利率口径不允许把成本按退款/收入比例分摊，成本按明细原值计算",
                        True,
                    )
                ]
        return []

    def _check_dimensions(self, tree, dimension_keys: list[str], question: str) -> list[CaliberIssue]:
        grouped = {
            column.name.lower()
            for group in tree.find_all(exp.Group)
            for column in group.find_all(exp.Column)
        }
        issues: list[CaliberIssue] = []
        for key in dimension_keys:
            if key == "date":
                continue
            column = self.dimension_column(key)
            if not column:
                continue
            name = column.split(".")[-1].lower()
            if name not in grouped:
                # 指定单个取值（如“官网 GMV”）只须过滤；明确要求分组时禁止用总数替代。
                label = self.dimensions[key].get("label", "")
                explicit = label and re.search(
                    rf"(?:各个?|按|不同|哪个|每个){re.escape(label)}|{re.escape(label)}(?:对比|排名|分组)",
                    question,
                )
                filtered = any(
                    col.name.lower() == name and col.find_ancestor(exp.Where)
                    for col in tree.find_all(exp.Column)
                )
                hard = bool(explicit) or (not grouped and not filtered)
                issues.append(
                    CaliberIssue(
                        key,
                        "dimension_not_grouped",
                        f"维度 {key} 需要按 {column} 分组（当前 GROUP BY 未包含）",
                        hard,
                    )
                )
        return issues

    @staticmethod
    def _month_display(token: str) -> str:
        match = re.fullmatch(r"(\d{4})_(\d{1,2})", token)
        if match:
            return f"{match.group(1)}年{int(match.group(2))}月"
        if re.fullmatch(r"\d{1,2}", token):
            return f"{int(token)}月"
        return token.replace("_", "-")

    def column_meta(
        self, columns: list[str], rows: list[dict] | None = None
    ) -> list[dict]:
        """把 SQL 结果列映射成展示用的业务标签与数字格式。"""
        meta: list[dict] = []
        for column in columns:
            lower = column.lower()
            contract = self.metrics.get(lower)
            label = contract.label if contract else self.column_labels.get(lower, column)
            display_format = contract.display_format if contract else ""
            if contract is None:
                for key in sorted(self.metrics, key=len, reverse=True):
                    suffix = f"_{key}"
                    if column.endswith(suffix) and len(column) > len(suffix):
                        pivot_contract = self.metrics[key]
                        label = f"{self._month_display(column[:-len(suffix)])} {pivot_contract.label}"
                        display_format = pivot_contract.display_format
                        break
            if not display_format:
                display_format = _infer_format(rows, column)
            meta.append({"key": column, "label": label, "format": display_format})
        return meta

    def describe(self, keys: list[str]) -> str:
        contracts = [self.metrics[key] for key in keys if key in self.metrics]
        if not contracts:
            return "没有找到对应的指标口径。"
        blocks = []
        for contract in contracts:
            lines = [contract.label, f"定义：{contract.definition}"]
            if contract.require_cancelled_filter:
                lines.append("统计范围：只统计未取消订单。")
            if contract.caveats:
                lines.append(f"口径说明：{contract.caveats}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def catalog(self) -> dict:
        return {
            "version": self.document.get("version", 1),
            "governance": self.document.get("governance", {}),
            "dimensions": {
                key: {
                    "label": item.get("label", key),
                    "table": item.get("table"),
                    "column": self.dimension_column(key),
                    "synonyms": item.get("synonyms", []),
                    "values": sorted(
                        self.dimension_values.get(
                            (self.dimension_column(key) or "").split(".")[-1], set()
                        )
                    ),
                }
                for key, item in self.dimensions.items()
            },
            "metrics": [
                {
                    "key": contract.key,
                    "label": contract.label,
                    "format": contract.display_format,
                    "definition": contract.definition,
                    "formula": contract.formula,
                    "grain": contract.grain,
                    "source_tables": list(contract.source_tables),
                    "dimensions": list(contract.dimensions),
                    "synonyms": list(contract.synonyms),
                    "caveats": contract.caveats,
                    "require_cancelled_filter": contract.require_cancelled_filter,
                    "forbid_columns": list(contract.forbid_columns),
                }
                for contract in self.metrics.values()
            ],
        }
