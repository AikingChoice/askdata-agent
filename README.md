# AskData

[![CI](https://github.com/AikingChoice/askdata-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/AikingChoice/askdata-agent/actions/workflows/ci.yml)

**在线演示（合成电商数据，支持一键游客只读体验）**：[https://askdata.aikingchoice.com](https://askdata.aikingchoice.com)

面向电商分析场景的 Text-to-SQL 数据 Agent：自然语言进，经过语义层、混合检索、SQL 生成、口径校验、只读执行，返回结果表、图表和可追溯的执行链路。

信息不足时先追问，超出数据范围或权限时拒答，口径问题直接答定义而不是硬写 SQL。

> 当前交付形态：单租户、单库、私有化试点包（本地账号 + 审计 + 在线语义层）。
> 数据为合成数据，不是生产 BI 平台。产品化边界见 [docs/PRODUCTIZATION.md](docs/PRODUCTIZATION.md)，部署见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)，验收见 [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)。

## 它解决什么问题

Text-to-SQL 的难点通常不是 SQL 语法，而是：

- 表多、列名含糊，模型选错表
- “销售额”没有统一口径，模型靠猜，同一个问题两次答案不一样
- 生成 SQL 越权、全表扫描、多语句执行
- 模型改了一版，不知道效果变好还是变坏
- 多轮追问时上下文丢失，用户得把条件重复一遍

AskData 把这些拆成独立节点，并把口径规则做成机器可校验的约束，而不是一段提示词。

## 核心能力

- **语义层**：`metrics.yml` 定义指标公式、粒度、来源表、时间列、可用维度和口径规则；生成前注入契约，生成后校验必需表、取消订单过滤、禁用列、维度取值
- **混合检索**：BM25 + TF-IDF 向量 + RRF 融合，检索表、指标定义和已验证的 Q→SQL 示例；表检索再用外键图补 JOIN 表
- **supervisor 分支**：`sql`（分析）、`knowledge`（指标口径问答）、`clarify`（信息不足）、`refuse`（越权/写操作/PII）；规则无法判定时用一次轻量 LLM 分类兜底（`ENABLE_INTENT_FALLBACK=0` 可关闭，关闭后完全离线）
- **多轮会话**：`session_id` 持久化到 SQLite，支持“那本月呢”“各区域呢”这类追问改写，服务重启后可继续
- **会话历史**：按用户隔离，标题沿用首问。可回看结果、切换图表与明细、核对计算依据或删除会话。
- **独立管理后台**：`/admin` 分概览、用户、语义层、审计；权限由角色决定，不靠界面开关
- **SQL 闸门**：SQLGlot AST、单条 SELECT、表白名单、禁注释、禁 DDL/DML、强制 LIMIT、只读连接
- **修复循环**：闸门、口径或执行失败后回灌错误和上一版 SQL，最多 3 次
- **可观测**：节点级 span、token 用量、可选单价成本、JSONL trace；`/api/traces` 可查
- **评估**：40 条 golden、15 条对抗用例、检索消融
- **流式输出**：`POST /api/ask/stream` 按节点推送 SSE
- **账号与角色**：本地账号（PBKDF2）、HttpOnly 会话 Cookie、viewer / analyst / admin 三级权限；viewer 拿不到 SQL 与轨迹
- **审计**：登录、问答、用户管理、语义层变更全量留痕（用户、IP、SQL、行数、耗时），管理员可查询与导出 CSV，保留期可配置
- **语义层在线管理**：管理员在线编辑 `metrics.yml`，保存前校验、自动备份旧版本、热加载生效
- **运维**：`/api/health`、`/api/ready`、Prometheus `/metrics`、请求 ID、限流、请求体上限、安全响应头、非 root 容器

## 工作流

```mermaid
flowchart LR
    U[用户] --> UI[前端]
    UI --> API[FastAPI /api/ask]
    API --> S[supervisor]
    S -->|sql| R[混合检索<br/>表/指标/示例]
    R --> G[生成 SQL]
    G --> Q[闸门 + 口径校验]
    Q -->|通过| X[只读执行]
    Q -->|失败| P[修复]
    X -->|成功| T[表格/图表]
    X -->|失败| P
    P --> G
    S -->|knowledge| K[按语义层回答口径]
    S -->|clarify/refuse| E[直接返回]
    S -.-> M[(会话记忆)]
```

## 快速开始

### 本地体验合成数据

在项目根目录运行以下命令即可体验。脚本用仓库内的合成数据创建临时数据库，仅监听本机，关闭后丢弃本次会话、日志与审计记录。已有账号和业务库不受影响。

```bash
uv run python scripts/preview.py
```

打开 [本地工作台](http://127.0.0.1:8765)，点击「一键游客体验」。系统会自动查询上月各渠道退款率。切换「图表」与「明细」，点「计算依据」核对口径，再追问「那本月呢？」。上月和本月以数据截止日为准。

访客模式默认关闭，**只在使用合成数据的独立演示实例开启**。每位访客获得有效期 1 小时的独立身份，可看自己的历史、SQL 与执行轨迹。默认情况下访客使用 Mock 生成示例 SQL（无需模型密钥）；配置 `ENABLE_GUEST_LIVE_LLM=1` 后可接入实测模型池（如 Gemini / Qwen / DeepSeek）在合成演示库上只读执行。

### 正式账号与模型

首次本地开发可运行 `uv sync --extra dev`。如需初始化默认合成库，仅在尚无 `data/askdata.db` 时执行 `uv run python scripts/load_db.py`。接入已有数据请参考[部署文档](docs/DEPLOYMENT.md)。

首次启动前将 `.env.example` 复制为 `.env`，设置 `ADMIN_PASSWORD`，保留 `ENABLE_GUEST_DEMO=0`。用 `uv run uvicorn app.main:app --port 8000` 启动，登录管理员账号后进入「管理后台 → 用户」创建 analyst / viewer 账号。未设置初始口令时，系统会生成随机口令并写入 `data/admin-initial-password.txt`。

如需使用 Qwen，在 `.env` 配置以下变量。

```bash
LLM_MODE=qwen
DASHSCOPE_API_KEY=...
QWEN_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
QWEN_MODEL=qwen3.5-omni-plus
```

未提供对应模型密钥时，正式账号也会退回 Mock。仅使用合成数据演示时可显式设置 `LLM_MODE=mock`。

## API

业务接口要求会话 Cookie。正式账号登录后可按以下方式提问。

```bash
curl -c cookies.txt -X POST http://127.0.0.1:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<ADMIN_PASSWORD>"}'

curl -b cookies.txt -X POST http://127.0.0.1:8000/api/ask \
  -H "Content-Type: application/json" \
  -d '{"question":"上月 GMV 是多少？","session_id":"demo-1"}'
```

返回字段：

- `route`：`sql` / `knowledge` / `clarify` / `refuse`
- `resolved_question`：多轮改写后的独立问题
- `metric_keys`、`caliber_issues`：绑定的指标与口径校验结果
- `column_meta`：结果列的业务标签与数字格式（`percent` / `currency` / `int` / `text`），供前端渲染
- `data_as_of` 为数据截止日期。成功执行且可确定单个统计区间时，`date_range` 返回 `{"start":"2026-10-01","end":"2026-10-31"}` 这样的起止日期（含首尾），否则为 `null`。
- `used_tables` 为成功执行的 SQL 引用的实际表，不含 CTE 别名。未执行、执行失败或 viewer 查询时返回空数组。`selected_tables` 记录检索候选表，仅 analyst / admin 可见。
- `sql` 为执行 SQL，viewer 不可见，访客仅可查看自己成功执行的 SQL。`raw_sql` 为模型原始 SQL，仅 analyst / admin 可见。
- `columns`、`rows`、`row_count`
- `spans` 为节点耗时，viewer 不可见。`usage` 含 token 用量和可选成本，仅 analyst / admin 可见。
- `attempts`、`trace`、`latency_ms`、`error`

其他接口：

- `POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me`
- `POST /api/auth/guest` 无需请求体。演示开关开启时返回 `user.role=guest` 并设置访客 Cookie，关闭时返回 403。
- `GET /api/sessions` 列出自己的会话，`title` 保留首问，`last_question` 记录末问。通过 `GET /api/sessions/{client_id}` 查看会话，通过 `DELETE /api/sessions/{client_id}` 删除。
- `GET /api/metrics`：语义层指标目录（登录用户）
- `GET /api/schema`、`GET /api/traces`：schema 与 trace（analyst / admin）
- `GET /api/admin/users`、`POST /api/admin/users`、`PATCH /api/admin/users/{id}`：用户管理（admin）
- `GET /api/admin/audit`、`GET /api/admin/audit.csv`：审计查询与导出（admin）
- `GET/PUT /api/admin/semantic`：语义层读取 / 校验并保存（admin）
- `POST /api/ask/stream`：SSE，按节点推送进度
- `GET /api/health`、`GET /api/ready`、`GET /metrics`。登录页从 `/api/ready` 的 `guest_enabled` 和 `guest_llm_mode` 读取演示配置。

## 数据

`data/` 下是确定性合成数据：

- 日期维 730 天，12 个区域，5 个渠道，20 个商品，60 个客户，6 个活动，14 个销售
- 438 个订单，1,014 条明细，58 条退款
- 含区域别名、空渠道、空退款原因、部分退款、复购偏置等脏数据

数据字典见 [docs/data_dictionary.md](docs/data_dictionary.md)。

## 评估

```bash
python scripts/run_eval.py
python scripts/eval_adversarial.py
python scripts/eval_schema_retrieval.py
```

最终一版（2026-11-06，`qwen3.5-omni-plus`）单次结果：

| 指标 | 结果 |
|---|---:|
| 路由准确率 | 100.0% |
| Valid SQL Rate | 100.0% |
| Execution Accuracy | 100.0% |
| 追问/拒答正确率 | 100.0% |
| simple / moderate / challenging EX | 100% / 100% / 100% |
| 修复触发 | 5 例，成功率 100% |
| 平均延迟 | 1437 ms |
| p95 延迟 | 2648 ms |

Qwen 首轮 EX 为 83.3%，补了确定性时间区间、中位数规则、结果整形和口径校验后到 100%；修复 5 例全部成功。**40 条样本很小，100% 不是线上准确率。**

其他评估：

- 安全：[docs/security_eval.md](docs/security_eval.md)，15/15 对抗用例拦截，12 条正常问题 0 误杀，危险 SQL 闸门 100% 拦截
- 检索：[docs/schema_retrieval_eval.md](docs/schema_retrieval_eval.md)，36 道多表测试题中，语义层必需表 + 混合检索 + 外键补全将 all-hit@5 由纯 BM25 的 80.6%（29/36）提升至 97.2%（35/36），all-hit@8 达 100%（36/36）
- 主报告：[docs/eval_report.md](docs/eval_report.md)

## 开发

```bash
uv run pytest -q
python scripts/demo.py          # 真实 Qwen
python scripts/demo.py --mock   # 不调用外部模型
python scripts/acceptance.py --base http://127.0.0.1:8000 --admin admin --password '<ADMIN_PASSWORD>'
```

CI 会灌库、跑测试、校验 gold SQL、跑路由、检索和安全评估。

## 部署

```bash
cp -n .env.example .env        # 设置初始管理员口令，按需配置模型
docker compose up -d --build
```

镜像以非 root（UID 10001）运行，首次启动自动初始化演示库；挂载 `./data` 持久化业务库、用户、审计与语义层备份。完整步骤、HTTPS、备份恢复、监控与故障排查见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)，验收清单见 [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)。

## 目录

```text
app/
  main.py              FastAPI、SSE、指标/trace 接口
  pipeline.py          LangGraph supervisor + 分析/知识分支
  semantic.py          路由、追问/拒答、注入拦截
  semantic_layer.py    指标契约、口径校验、维度取值校验
  hybrid.py            BM25 + TF-IDF 向量 + RRF
  schema_retrieval.py  表检索 + 外键图扩展
  exemplars.py         已验证 Q→SQL 示例检索
  time_ranges.py       日期区间确定性解析
  result_shape.py      多月份结果透视
  memory.py            SQLite 会话记忆
  followup.py          追问改写
  sql_guard.py         SQL 闸门
  executor.py          只读执行
  llm.py               Gemini / Qwen / DeepSeek / Mock
  auth.py              账号、会话、角色依赖
  audit.py             审计存储与导出
  limits.py            进程内限流
  ops.py               Prometheus 指标
  semantic_admin.py    metrics.yml 校验与保存
  observability.py     JSONL trace
  static/index.html    前端（登录 / 问数 / 追溯 / 审计 / 用户 / 语义层）
data/
  schema.sql           10 表 DDL
  seed.sql             种子数据
  metrics.yml          指标/维度/口径规则
  exemplars.jsonl      12 条已验证示例
  golden.jsonl         40 条评估集
  adversarial.jsonl    15 条对抗用例
docs/
  PRODUCTIZATION.md    产品化范围、角色、安全与验收标准
  DEPLOYMENT.md        私有化部署与运维手册
  ACCEPTANCE.md        交付验收清单
  eval_report.md       主评估
  security_eval.md     安全评估
  schema_retrieval_eval.md  检索消融
  data_dictionary.md   数据字典
scripts/
  load_db.py           灌库
  demo.py              演示
  acceptance.py        交付验收脚本
  backup.py            数据备份与轮换
  entrypoint.sh        容器入口
  build_golden.py      构建/校验 gold SQL
  run_eval.py          主评估
  eval_adversarial.py  对抗评估
  eval_schema_retrieval.py  检索评估
```

## 限制

- 合成数据，不代表真实业务分布；评估集只有 40 条，且经过多轮口径修正。
- 仅支持 SQLite 单库；接入 MySQL/PostgreSQL 需要实现适配层并单独验收。
- 单租户单实例，没有行/列级数据权限；所有登录用户看到同一份数据。
- 向量检索是本地 TF-IDF，不是 embedding 服务；生产可替换为 pgvector/OpenSearch。
- 语义层编辑无审批流，只有自动备份；审计存本地 SQLite，未做防篡改与外部归档。
- 未配置模型单价时成本显示为 0，token 用量仍真实记录。
- 注入拦截是正则 + 静态校验 + 只读白名单的组合，不构成形式化安全保证。
