# 需求来源与实现对照

> 这份文档说明项目为什么长成现在这样：需求来自公开的真实招聘帖，不是自拟的功能清单。
> 需要说清楚的是：**这是按公开 JD 做的参考实现，不是与该客户的真实合约，也没有真实客户数据。**

## 1. 采用的需求

**主规格**：Upwork `Lead Data & AI Platform Engineer (Agentic Analytics)`
<https://www.upwork.com/jobs/Lead-Data-Platform-Engineer-Agentic-Analytics_~022117918531823661661/>

- $50–90/hr，Expert，3–6 个月，30+ hrs/week
- 核心要求：数据平台 + 受治理的语义层 + LangGraph 多 Agent + RAG 混合检索 + 受控 text-to-SQL + 工具调用/持久状态 + 评估/tracing/成本 + 权限与安全 + SSE/FastAPI

**子规格**：Upwork `Need Senior data engineer to build semantic layer`（DealOwl）
<https://www.upwork.com/jobs/Need-Senior-data-engineer-span-class-highlight-span-build-semantic-layer_~022112117523009442908/>

- 固定价 $300，要求：本体/语义层、NL-to-SQL/GraphQL、schema linking、guardrails、评估
- 采用它的“语义层 + 校验”部分；预算与要求明显错配，不作为报价参考

选这两条的原因：它们聚焦于 ChatBI / 数据分析 Agent 的核心工程链路（Python + FastAPI + LangGraph + RAG + SQL + Docker + 评估），而不是离线 ETL（Airflow/dbt/数仓）或纯模型训练。

## 2. 技术栈与工程取舍

| 工程能力 | 本项目 | 说明 |
|---|---|---|
| Python / FastAPI | 是 | `app/main.py`，同步接口 + SSE |
| LangGraph 编排 | 是 | `app/pipeline.py`，supervisor 分支 + 修复环 |
| RAG / 混合检索 | 是 | BM25 + TF-IDF 向量 + RRF；指标文档与已验证 SQL 示例 |
| 指标口径 / 语义层 | 是 | `metrics.yml` v2 + `app/semantic_layer.py`，生成后口径校验 |
| PostgreSQL / MySQL | 部分 | 试点包默认 SQLite，DDL 为可移植子集；生产替换点见限制 |
| Redis / 消息队列 | 否 | 单实例部署暂不需要；会话落 SQLite |
| Docker | 是 | `Dockerfile` / `docker-compose.yml` |
| Kubernetes / Helm | 否 | 单机私有化试点阶段未引入 |
| SSE / 流式输出 | 是 | `POST /api/ask/stream` |
| 评估 / tracing / 成本 | 是 | 40 条评估 + span/token + JSONL trace |
| 权限 / 多租户 | 部分 | 已支持本地登录、三角色鉴权与表白名单；未做多租户与 RLS |

## 3. JD 条目 → 实现 → 证据

| JD 要求 | 实现 | 证据 |
|---|---|---|
| governed semantic layer，统一指标定义 | `data/metrics.yml` v2：公式、粒度、来源表、时间列、维度白名单、口径规则、治理元数据 | `GET /api/metrics`；`tests/test_semantic_layer.py` |
| 指标口径不可被模型自由发挥 | 生成前注入指标契约；生成后校验必需表、取消订单过滤、禁用列、维度取值 | `SemanticLayer.check()`；Q016/Q026 的修复案例 |
| schema linking | BM25 + TF-IDF 向量 RRF，再用外键图扩展 | `app/hybrid.py`、`app/schema_retrieval.py`；all-hit@8 = 100% |
| RAG / hybrid search | 指标文档检索 + 已验证 Q→SQL 示例检索，带 RRF 排名 | `app/exemplars.py`；`docs/schema_retrieval_eval.md` |
| LangGraph supervisor / 多 Agent | supervisor 路由到分析分支与知识分支；分析分支含 generate/guard/execute/repair | `docs/eval_report.md` 的 trace；前端路由徽标 |
| 多轮上下文与持久状态 | `session_id` + SQLite 会话表 + 确定性追问改写 | `tests/test_session.py`；`POST /api/ask` 的 `resolved_question` |
| 工具调用与有界执行 | 单条 SELECT、最多 3 次修复、超时、行数上限 | `app/sql_guard.py`、`app/executor.py` |
| 安全与越权防护 | 只读连接、`query_only`、表白名单、禁注释/多语句/DDL、注入模式拦截 | `docs/security_eval.md`：15/15 拦截，0 误杀 |
| 评估与 tracing | 40 条 golden；节点 span、token、可选单价成本；JSONL trace | `docs/eval_report.md`；`GET /api/traces` |
| 成本优化 | token 计量 + 单价可配置；推理模型 `max_tokens` 调到 8000 避免思考占满预算 | `app/llm.py`、`app/config.py` |
| HITL 审批 | 未做 | 本项目只读，没有影响外部系统的动作；写操作在路由层直接拒答 |
| 多租户隔离 | 未做 | 单租户单实例（支持本地多用户角色鉴权）；生产多租户需要 RLS/租户列 |
| AWS / OpenSearch / K8s | 未做 | 用本地 SQLite 与本地向量替代；接口可替换，但不声称已实现 |

## 4. 可复现的证据

```bash
python scripts/load_db.py --fresh
python -m pytest -q                    # 108 tests
python scripts/run_eval.py             # 40 条真实模型评估
python scripts/eval_adversarial.py     # 注入/越权/危险 SQL
python scripts/eval_schema_retrieval.py
```

最终一版（2026-11-06，`qwen3.5-omni-plus`）单次结果：

- 路由 100%，Valid SQL 100%，EX 100%，追问/拒答 100%
- 修复触发 5 例，成功率 100%
- 平均延迟 1437 ms，p95 2648 ms

Qwen 首轮 EX 为 83.3%，失败集中在时间窗口、中位数和结果形态；补了确定性日期区间、中位数规则、结果整形与口径/取值校验后才到 100%。**不主张“稳定 100%”**：40 条样本小，评估集也经过多轮口径修正。

## 5. 边界表述

可以准确地说：

- 按一份公开的 Agentic Analytics JD 实现了语义层、NL2SQL、混合检索、多轮、评估与可观测
- 指标口径是机器可校验的，不只是 prompt 里的一段说明
- 在 40 条自建评估集上做过真实模型评估和安全回归

不能说：

- 服务过真实客户、处理过真实生产数据
- 达到了生产级多租户/权限/高可用
- 100% 是线上准确率，或能泛化到未见过的数据集
