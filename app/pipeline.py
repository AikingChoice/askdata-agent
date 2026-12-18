from __future__ import annotations

import operator
import re
import time
from datetime import date
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

from .config import Settings
from .exemplars import ExemplarIndex, format_exemplars, load_exemplars
from .executor import execute_readonly
from .followup import resolve_followup
from .llm import GeminiPoolLLM, MockLLM, OpenAICompatLLM
from .memory import ConversationStore
from .metrics import load_metrics
from .schema_catalog import format_schema
from .result_shape import pivot_months, wants_month_pivot
from .schema_retrieval import retrieve_tables
from .semantic import Analysis, analyze_question
from .semantic_layer import SemanticLayer, sql_date_range
from .sql_guard import guard_sql
from .time_ranges import build_time_ranges, format_time_ranges, resolve_date_range

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_DIMENSION_VALUES = 500


class AskState(TypedDict, total=False):
    question: str
    resolved_question: str
    session_id: str
    route: str
    answer: str
    analysis: dict
    selected_tables: list[str]
    used_tables: list[str]
    expected_period: tuple[date, date] | None
    date_range: dict[str, str] | None
    schema_text: str
    metrics_text: str
    examples_text: str
    history_text: str
    metric_keys: list[str]
    raw_sql: str
    sql: str | None
    guard_ok: bool
    guard_reason: str
    caliber_issues: list[dict]
    columns: list[str]
    rows: list[dict]
    row_count: int
    truncated: bool
    error: str | None
    last_error: str
    attempts: int
    max_attempts: int
    trace: list[str]
    spans: Annotated[list[dict], operator.add]
    llm_calls: Annotated[list[dict], operator.add]
    event_sink: object


class AskPipeline:
    def __init__(self, settings: Settings, schema: dict, metrics: dict, llm):
        self.settings = settings
        self.schema = schema
        self.metrics = metrics
        self.llm = llm
        self.layer = SemanticLayer(metrics)
        self.dimension_values = self._load_dimension_values()
        self.layer = SemanticLayer(metrics, self.dimension_values)
        self.exemplars = ExemplarIndex(load_exemplars(settings.exemplars_path))
        self.memory = ConversationStore(settings.session_db_path)
        self.as_of = self._data_as_of()
        self.time_ranges_text = format_time_ranges(
            build_time_ranges(date.fromisoformat(self.as_of))
        )
        self.graph = self._build_graph()

    def reload_semantic(self) -> None:
        self.metrics = load_metrics(self.settings.metrics_path)
        self.layer = SemanticLayer(self.metrics)
        self.dimension_values = self._load_dimension_values()
        self.layer = SemanticLayer(self.metrics, self.dimension_values)

    def _load_dimension_values(self) -> dict[str, set[str]]:
        """从语义层的维度定义推导取值集合，不再硬编码表名。

        三条保护：
        - 只处理字符串列：数值列的取值校验没有意义（check() 只看字符串字面量）；
        - 结果被 LIMIT 截断时整列丢弃：不完整的集合会误杀合法取值；
        - 表名/列名来自可编辑的 metrics.yml，逐个校验标识符合法且在 schema 白名单内。
        """
        values: dict[str, set[str]] = {}
        seen: set[str] = set()
        for key in self.layer.dimensions:
            column = self.layer.dimension_column(key)
            if not column:
                continue
            table, _, name = column.rpartition(".")
            table, name = table.strip('"'), name.strip('"')
            if not table or not name or table not in self.schema:
                continue
            if not (IDENT_RE.match(table) and IDENT_RE.match(name)):
                continue
            name_lower = name.lower()
            if name_lower in seen:
                continue
            declared = next(
                (
                    str(item.get("type", "")).upper()
                    for item in self.schema[table]["columns"]
                    if item["name"].lower() == name_lower
                ),
                "",
            )
            if "INT" in declared or "REAL" in declared or "NUM" in declared:
                continue
            seen.add(name_lower)
            execution = execute_readonly(
                self.settings.db_path,
                f'SELECT DISTINCT "{name}" AS v FROM "{table}" '
                f'WHERE "{name}" IS NOT NULL LIMIT {MAX_DIMENSION_VALUES + 1}',
                max_rows=MAX_DIMENSION_VALUES + 1,
            )
            if execution.error or execution.truncated:
                continue
            found = {
                str(row["v"]) for row in execution.rows if row.get("v") is not None
            }
            if found:
                values[name_lower] = found
        return values

    def _data_as_of(self) -> str:
        execution = execute_readonly(
            self.settings.db_path,
            "SELECT MAX(date_id) AS d FROM fact_orders",
            max_rows=1,
        )
        value = execution.rows[0]["d"] if execution.rows else None
        text = str(value or "")
        if len(text) == 8:
            return f"{text[:4]}-{text[4:6]}-{text[6:]}"
        return text or "未知"

    def _build_graph(self):
        graph = StateGraph(AskState)
        graph.add_node("analyze", self._analyze)
        graph.add_node("knowledge", self._knowledge)
        graph.add_node("retrieve", self._retrieve)
        graph.add_node("generate", self._generate)
        graph.add_node("guard", self._guard)
        graph.add_node("execute", self._execute)
        graph.add_node("repair", self._repair)

        graph.add_edge(START, "analyze")
        graph.add_conditional_edges(
            "analyze",
            self._after_analyze,
            {"retrieve": "retrieve", "knowledge": "knowledge", END: END},
        )
        graph.add_edge("knowledge", END)
        graph.add_edge("retrieve", "generate")
        graph.add_edge("generate", "guard")
        graph.add_conditional_edges(
            "guard",
            self._after_guard,
            {"execute": "execute", "repair": "repair", END: END},
        )
        graph.add_conditional_edges(
            "execute",
            self._after_execute,
            {"repair": "repair", END: END},
        )
        graph.add_edge("repair", "generate")
        return graph.compile()

    @staticmethod
    def _trace(state: AskState, name: str) -> list[str]:
        return state.get("trace", []) + [name]

    @staticmethod
    def _span(name: str, started: float, **extra) -> dict:
        return {"name": name, "ms": int((time.perf_counter() - started) * 1000), **extra}

    @staticmethod
    def _emit(state: AskState, event: dict) -> None:
        sink = state.get("event_sink")
        if sink:
            sink(event)

    def _analyze(self, state: AskState) -> dict:
        started = time.perf_counter()
        question = state.get("resolved_question") or state["question"]
        analysis = analyze_question(question, self.metrics, self.layer)
        calls: list[dict] = []
        applied = False
        fallback = self._intent_fallback(analysis, question)
        if fallback:
            analysis, call, applied = fallback
            calls = [call]
        period = None
        if analysis.route == "sql":
            demo = isinstance(self.llm, MockLLM)
            if demo and not analysis.time_range:
                analysis.time_range = ["上月"]
            period = resolve_date_range(date.fromisoformat(self.as_of), analysis.time_range)
            if demo:
                reason = self.llm.clarification(state["question"], analysis, self.layer.aliases)
                if not reason and period is None:
                    if re.search(r"每[个月日天周]|各月|按[月日周]|趋势", state["question"]):
                        reason = (
                            "当前为离线演示模式，暂不支持按月/按日趋势查询；"
                            "可以试问「上月各渠道退款率」或「本月各品类销售额 Top 3」。"
                        )
                    else:
                        reason = (
                            f"演示库数据截至 {self.as_of}，请选择一个有效统计周期，"
                            "例如「上月各渠道退款率」或「本月 GMV」。"
                        )
                if reason:
                    analysis = Analysis("clarify", reason="demo_scope", answer=reason)
        span = self._span(
            "analyze",
            started,
            route=analysis.route,
            reason=analysis.reason,
            **({"fallback": True} if calls else {}),
            **({"fallback_applied": True} if applied else {}),
        )
        self._emit(state, {"type": "node", "node": "analyze", "route": analysis.route})
        details = analysis.as_dict()
        if analysis.route == "sql" and isinstance(self.llm, MockLLM):
            # 前端仅在拿到全部分组时才能按金额重算全店退款率。
            details["top_n"] = self.llm.top_n(question)
        return {
            "route": analysis.route,
            "answer": analysis.answer,
            "analysis": details,
            "expected_period": period,
            "metric_keys": analysis.metrics,
            "trace": self._trace(state, "analyze"),
            "spans": [span],
            "llm_calls": calls,
        }

    def _intent_fallback(
        self, analysis: Analysis, question: str
    ) -> tuple[Analysis, dict, bool] | None:
        """规则无法判定时，用一次轻量 LLM 分类兜底；失败则保持规则结果。"""
        if (
            analysis.route != "clarify"
            or analysis.reason == "sales_caliber"
            or not self.settings.enable_intent_fallback
        ):
            return None
        classify = getattr(self.llm, "classify_intent", None)
        if not callable(classify):
            return None
        metrics_text = "\n".join(
            f"- {contract.key}: {contract.label} — {contract.definition}"
            for contract in self.layer.metrics.values()
        )
        started = time.perf_counter()
        try:
            result = classify(question, metrics_text)
        except Exception:
            return None
        usage = dict(getattr(self.llm, "last_usage", {}) or {})
        call = {
            "attempt": 0,
            "stage": "intent",
            **usage,
            "cost_usd": self._cost(usage),
            "ms": int((time.perf_counter() - started) * 1000),
        }
        intent = str((result or {}).get("intent", "")).lower()
        metric = (result or {}).get("metric")
        if intent == "definition" and metric in self.layer.metrics:
            return (
                Analysis(
                    "knowledge",
                    reason="definition_fallback",
                    metric=metric,
                    metrics=[metric],
                ),
                call,
                True,
            )
        if intent in ("out_of_scope", "unsupported"):
            return (
                Analysis(
                    "refuse",
                    reason="out_of_scope",
                    answer="我只能回答与当前数据指标相关的问题。可以问我：GMV、订单数、退款率等。",
                ),
                call,
                True,
            )
        if (
            intent == "query"
            and analysis.reason == "missing_metric"
            and not isinstance(self.llm, MockLLM)
        ):
            if metric in self.layer.metrics:
                bound = self.layer.bind([metric], analysis.dimensions)
                if analysis.time_range or analysis.dimensions:
                    return (
                        Analysis(
                            "sql",
                            reason="query_fallback",
                            metric=bound[0],
                            metrics=bound,
                            time_range=analysis.time_range,
                            dimensions=analysis.dimensions,
                        ),
                        call,
                        True,
                    )
                return (
                    Analysis(
                        "clarify",
                        reason="missing_time_or_dimension",
                        answer="请补充时间范围（如上月/本月）或维度（如区域/渠道/品类）。",
                        metric=bound[0],
                        metrics=bound,
                        time_range=analysis.time_range,
                        dimensions=analysis.dimensions,
                    ),
                    call,
                    True,
                )
            if analysis.time_range or analysis.dimensions:
                return (
                    Analysis(
                        "sql",
                        reason="query_fallback",
                        metric=None,
                        metrics=[],
                        time_range=analysis.time_range,
                        dimensions=analysis.dimensions,
                    ),
                    call,
                    True,
                )
        return analysis, call, False

    def _after_analyze(self, state: AskState) -> str:
        if state.get("route") == "sql":
            return "retrieve"
        if state.get("route") == "knowledge":
            return "knowledge"
        return END

    def _knowledge(self, state: AskState) -> dict:
        started = time.perf_counter()
        analysis = state.get("analysis", {})
        keys = analysis.get("metrics", [])
        if analysis.get("reason") == "metric_catalog":
            lines = ["目前可以查询这些指标："]
            for contract in self.layer.metrics.values():
                lines.append(f"- {contract.label}：{contract.definition}")
            lines.append("可以直接问数，例如：上月 GMV、本月各渠道订单数。")
            answer = "\n".join(lines)
        else:
            answer = self.layer.describe(keys)
        span = self._span("knowledge", started, metrics=keys)
        self._emit(state, {"type": "node", "node": "knowledge"})
        return {
            "answer": answer,
            "trace": self._trace(state, "knowledge"),
            "spans": [span],
        }

    def _retrieve(self, state: AskState) -> dict:
        started = time.perf_counter()
        question = state.get("resolved_question") or state["question"]
        metric_keys = state.get("metric_keys", [])
        analysis = state.get("analysis", {})
        dimensions = analysis.get("dimensions", [])
        time_range = analysis.get("time_range", [])
        required = self.layer.required_tables(metric_keys, dimensions, time_range)
        selected = retrieve_tables(
            question,
            self.schema,
            top_k=self.settings.retrieval_top_k,
            mode=self.settings.retrieval_mode,
            required_tables=required,
        )
        contract_text = self.layer.prompt_contract(metric_keys, dimensions, time_range)
        if period := state.get("expected_period"):
            start, end = period
            contract_text += f"\n本次统计范围（含首尾）：{start:%Y%m%d} 至 {end:%Y%m%d}。"
        related = [
            key for key in self.layer.retrieve(question, k=3) if key not in metric_keys
        ]
        if related:
            contract_text += "\n\n## 语义层检索命中的相关指标\n"
            contract_text += "\n".join(
                f"- {self.layer.metrics[key].label}（{key}）："
                f"{self.layer.metrics[key].definition}"
                for key in related
            )
        metrics_text = (
            f"数据截止：{self.as_of}（来自 fact_orders 最大 date_id）\n\n"
            f"{self.time_ranges_text}\n\n{contract_text}"
        )

        exemplars = []
        if self.settings.enable_exemplars and self.settings.max_exemplars > 0:
            exemplars = self.exemplars.search(question, k=self.settings.max_exemplars)
        span = self._span(
            "retrieve",
            started,
            tables=len(selected),
            exemplars=[item.id for item in exemplars],
            metric_docs=related,
        )
        self._emit(state, {"type": "node", "node": "retrieve", "tables": selected})
        return {
            "selected_tables": selected,
            "schema_text": format_schema(self.schema, selected),
            "metrics_text": metrics_text,
            "examples_text": format_exemplars(exemplars),
            "trace": self._trace(state, "retrieve"),
            "spans": [span],
        }

    def _generate(self, state: AskState) -> dict:
        attempts = state.get("attempts", 0) + 1
        previous_sql = state.get("raw_sql") or None
        error = state.get("last_error") or None
        started = time.perf_counter()
        try:
            extra_args: dict = {}
            if isinstance(self.llm, MockLLM):
                extra_args = {"analysis": state["analysis"], "period": state["expected_period"]}
            elif isinstance(self.llm, GeminiPoolLLM):
                extra_args = {
                    "history_text": state.get("history_text", ""),
                    "fallback_analysis": state.get("analysis"),
                    "fallback_period": state.get("expected_period"),
                    "fallback_aliases": self.layer.aliases,
                }
            elif isinstance(self.llm, OpenAICompatLLM):
                extra_args = {"history_text": state.get("history_text", "")}
            raw_sql = self.llm.generate_sql(
                state.get("resolved_question") or state["question"],
                state["schema_text"],
                state["metrics_text"],
                previous_sql=previous_sql,
                error=error,
                examples_text=state.get("examples_text", ""),
                **extra_args,
            )
        except Exception as exc:
            message = f"LLM error: {exc}"
            span = self._span("generate", started, attempt=attempts, error=True)
            return {
                "attempts": attempts,
                "raw_sql": "",
                "last_error": message,
                "error": message,
                "trace": self._trace(state, "generate"),
                "spans": [span],
            }
        usage = dict(getattr(self.llm, "last_usage", {}) or {})
        used_model = usage.get("model") or getattr(self.llm, "last_model", None) or getattr(self.llm, "model", "")
        call = {"attempt": attempts, **usage, "cost_usd": self._cost(usage)}
        if used_model:
            call["model"] = used_model
        span = self._span("generate", started, **call)
        self._emit(state, {"type": "node", "node": "generate", "attempt": attempts})
        return {
            "attempts": attempts,
            "raw_sql": raw_sql,
            "trace": self._trace(state, "generate"),
            "spans": [span],
            "llm_calls": [call],
        }

    def _cost(self, usage: dict) -> float:
        if not usage:
            return 0.0
        return round(
            usage.get("prompt_tokens", 0)
            / 1_000_000
            * self.settings.llm_price_input_per_1m
            + usage.get("completion_tokens", 0)
            / 1_000_000
            * self.settings.llm_price_output_per_1m,
            6,
        )

    def _guard(self, state: AskState) -> dict:
        started = time.perf_counter()
        self._emit(state, {"type": "node", "node": "guard"})
        raw_sql = state.get("raw_sql", "")
        if not raw_sql and state.get("error"):
            reason = state["error"]
            return {
                "guard_ok": False,
                "guard_reason": reason,
                "sql": None,
                "last_error": reason,
                "trace": self._trace(state, "guard"),
                "spans": [self._span("guard", started, ok=False)],
            }

        result = guard_sql(raw_sql, set(self.schema.keys()))
        if not result.ok:
            return {
                "guard_ok": False,
                "guard_reason": result.reason,
                "sql": None,
                "last_error": result.reason,
                "trace": self._trace(state, "guard"),
                "spans": [self._span("guard", started, ok=False, reason=result.reason)],
            }

        metric_keys = state.get("metric_keys", [])
        dimensions = state.get("analysis", {}).get("dimensions", [])
        question = state.get("resolved_question") or state["question"]
        period = sql_date_range(result.sql)
        issues = self.layer.check(
            result.sql, metric_keys, dimensions, question=question,
            expected_period=state.get("expected_period"), actual_period=period,
        )
        hard = [issue for issue in issues if issue.hard]
        if hard:
            reason = "口径校验失败：" + "；".join(issue.message for issue in hard)
            return {
                "guard_ok": False,
                "guard_reason": reason,
                "sql": None,
                "last_error": reason,
                "caliber_issues": [issue.as_dict() for issue in issues],
                "trace": self._trace(state, "guard"),
                "spans": [self._span("guard", started, ok=False, reason="caliber")],
            }
        return {
            "guard_ok": True,
            "guard_reason": result.reason,
            "sql": result.sql,
            "used_tables": result.tables,
            "date_range": (
                {"start": period[0].isoformat(), "end": period[1].isoformat()}
                if period else None
            ),
            "last_error": "",
            "error": None,
            "caliber_issues": [issue.as_dict() for issue in issues],
            "trace": self._trace(state, "guard"),
            "spans": [self._span("guard", started, ok=True)],
        }

    def _execute(self, state: AskState) -> dict:
        started = time.perf_counter()
        execution = execute_readonly(
            self.settings.db_path,
            state.get("sql") or "",
            max_rows=200,
            timeout_ms=int(self.settings.timeout_seconds * 1000),
        )
        columns = execution.columns
        rows = execution.rows
        question = state.get("resolved_question") or state["question"]
        if execution.error is None and wants_month_pivot(question):
            columns, rows = pivot_months(columns, rows)
        span = self._span(
            "execute", started, rows=len(rows), error=execution.error
        )
        self._emit(
            state, {"type": "node", "node": "execute", "rows": len(rows)}
        )
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": execution.truncated,
            "error": execution.error,
            "last_error": execution.error or "",
            "trace": self._trace(state, "execute"),
            "spans": [span],
        }

    def _repair(self, state: AskState) -> dict:
        self._emit(state, {"type": "node", "node": "repair"})
        return {
            "trace": self._trace(state, "repair"),
            "spans": [{"name": "repair", "ms": 0}],
        }

    def _after_guard(self, state: AskState) -> str:
        if state.get("guard_ok"):
            return "execute"
        if state.get("attempts", 0) < state.get("max_attempts", 3):
            return "repair"
        return END

    def _after_execute(self, state: AskState) -> str:
        if not state.get("error"):
            return END
        if state.get("attempts", 0) < state.get("max_attempts", 3):
            return "repair"
        return END

    def _last_context(self, session_id: str | None) -> dict | None:
        if not session_id:
            return None
        history = self.memory.history(session_id, limit=5)
        for turn in reversed(history):
            if turn["analysis"].get("metrics"):
                return turn
        return None

    def _history_text(self, session_id: str | None) -> str:
        if not session_id or isinstance(self.llm, MockLLM):
            return ""
        turns = self.memory.session_turns(session_id)[-2:]
        lines = []
        for turn in turns:
            q = turn.get("resolved_question") or turn.get("question") or ""
            sql = (turn.get("sql") or "").strip().replace("\n", " ")
            if q:
                lines.append(f"- 问：{q}" + (f" | SQL: {sql[:240]}" if sql else ""))
        return "\n".join(lines)

    def ask(self, question: str, session_id: str | None = None, event_sink=None) -> dict:
        started = time.perf_counter()
        resolved, inherited = resolve_followup(
            question, self._last_context(session_id), self.layer
        )
        history_text = self._history_text(session_id)
        result = self.graph.invoke(
            {
                "question": question,
                "resolved_question": resolved,
                "session_id": session_id or "",
                "route": "",
                "answer": "",
                "analysis": {},
                "selected_tables": [],
                "schema_text": "",
                "metrics_text": "",
                "examples_text": "",
                "history_text": history_text,
                "metric_keys": [],
                "raw_sql": "",
                "sql": None,
                "guard_ok": False,
                "guard_reason": "",
                "caliber_issues": [],
                "columns": [],
                "rows": [],
                "row_count": 0,
                "truncated": False,
                "error": None,
                "last_error": "",
                "attempts": 0,
                "max_attempts": self.settings.repair_max_attempts,
                "trace": [],
                "spans": [],
                "llm_calls": [],
                "event_sink": event_sink,
            }
        )
        error = result.get("error")
        route = result.get("route", "sql")
        if route != "sql":
            error = None
        elif not error and not result.get("guard_ok"):
            error = result.get("last_error") or "query failed"
        rows = result.get("rows", [])
        columns = result.get("columns", [])
        llm_calls = result.get("llm_calls", [])
        actual_model = (
            next((c.get("model") for c in reversed(llm_calls) if c.get("model")), None)
            or getattr(self.llm, "model", "unknown")
        )
        response = {
            "question": question,
            "resolved_question": resolved,
            "session_id": session_id or "",
            "inherited_context": inherited,
            "route": route,
            "answer": result.get("answer", ""),
            "analysis": result.get("analysis", {}),
            "metric_keys": result.get("metric_keys", []),
            "selected_tables": result.get("selected_tables", []),
            "used_tables": result.get("used_tables", []) if not error else [],
            "date_range": result.get("date_range") if not error else None,
            "raw_sql": result.get("raw_sql", ""),
            "sql": result.get("sql"),
            "guard_ok": bool(result.get("guard_ok", False)),
            "guard_reason": result.get("guard_reason", ""),
            "caliber_issues": result.get("caliber_issues", []),
            "columns": result.get("columns", []),
            "column_meta": self.layer.column_meta(columns, rows),
            "data_as_of": self.as_of,
            "rows": rows,
            "row_count": len(rows),
            "truncated": bool(result.get("truncated", False)),
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "model": actual_model,
            "attempts": result.get("attempts", 0),
            "trace": result.get("trace", []),
            "spans": result.get("spans", []),
            "usage": {
                "prompt_tokens": sum(call.get("prompt_tokens", 0) for call in llm_calls),
                "completion_tokens": sum(
                    call.get("completion_tokens", 0) for call in llm_calls
                ),
                "calls": len(llm_calls),
                "cost_usd": round(
                    sum(call.get("cost_usd", 0.0) for call in llm_calls), 6
                ),
            },
            "error": error,
        }
        if session_id:
            self.memory.append(
                session_id,
                question,
                resolved,
                route,
                response["analysis"],
                response["sql"],
                response["answer"],
                response=response,
            )
        return response
