# 部署手册（AskData v1.0 私有化试点包）

## 1. 前置条件

| 项 | 要求 |
|---|---|
| 服务器 | Linux x86_64，4 核 8G 起，20GB 可用磁盘 |
| 运行时 | Docker 24+ / Docker Compose v2 |
| 网络 | 能访问模型 API（或内网 OpenAI 兼容网关）；业务库只读账号 |
| 数据 | 一个 SQLite 业务库（v1.0 支持范围），配套 `metrics.yml` |

> v1.0 只支持 SQLite。接入 MySQL/PostgreSQL 需要先实现执行器与 schema 适配，并在客户环境做验收，见 `docs/PRODUCTIZATION.md`。

## 2. 首次部署

```bash
git clone <repo> askdata-agent
cd askdata-agent
cp .env.example .env
```

编辑 `.env`，至少设置：

```
LLM_MODE=qwen
DASHSCOPE_API_KEY=sk-...
ADMIN_PASSWORD=<至少 8 位，仅首次启动生效>
COOKIE_SECURE=1        # 走 HTTPS 时
```

启动：

```bash
sudo chown -R 10001:10001 data   # 容器以 UID 10001 运行
docker compose up -d --build
docker compose ps
curl -s http://127.0.0.1:8000/api/health
curl -s http://127.0.0.1:8000/api/ready
```

`/api/health` 返回 200 即存活；`/api/ready` 中 `db`、`llm` 都为 true 才可对外。

首次登录：

- 用户名：`ADMIN_USERNAME`（默认 `admin`）
- 密码：`ADMIN_PASSWORD`；未设置时会生成随机口令并写入 `data/admin-initial-password.txt`
- 登录后在右上角「用户」里创建 analyst / viewer 账号

## 3. 配置项

| 变量 | 默认 | 说明 |
|---|---|---|
| `LLM_MODE` | qwen | `qwen` / `deepseek` / `mock` |
| `DASHSCOPE_API_KEY` | 空 | Qwen Key，必填 |
| `QWEN_MODEL` | qwen3.5-omni-plus | 模型名 |
| `ADMIN_USERNAME` | admin | 初始管理员 |
| `ADMIN_PASSWORD` | 空 | 首次启动口令；不设则随机生成 |
| `AUTH_SESSION_DAYS` | 7 | 会话有效期 |
| `COOKIE_SECURE` | 0 | HTTPS 部署必须设 1 |
| `TRUST_FORWARDED_FOR` | 0 | 仅在可信反向代理后设 1，读取 `X-Forwarded-For` 作为客户端 IP |
| `APP_DB` | data/app.db | 用户/会话/审计库 |
| `AUDIT_RETENTION_DAYS` | 180 | 审计保留天数 |
| `ASK_RATE_LIMIT_PER_MIN` | 30 | 每用户每分钟提问上限 |
| `LOGIN_RATE_LIMIT_PER_MIN` | 5 | 每 IP 每分钟登录尝试上限 |
| `MAX_BODY_BYTES` | 1048576 | 请求体大小上限 |
| `METRICS_TOKEN` | 空 | `/metrics` Bearer Token；空时仅本机可访问 |
| `BACKUP_DIR` | data/backups | 语义层与备份目录 |

## 4. HTTPS 反向代理

Nginx 示例：

```nginx
server {
  listen 443 ssl;
  server_name askdata.example.com;
  ssl_certificate     /etc/ssl/fullchain.pem;
  ssl_certificate_key /etc/ssl/privkey.pem;

  location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;   # SSE 需要
  }
}
```

设置 `COOKIE_SECURE=1` 与 `TRUST_FORWARDED_FOR=1` 后重新 `docker compose up -d`。

## 5. 备份与恢复

```bash
# 备份（打包 data/，保留 7 份）
docker compose exec app python scripts/backup.py --keep 7

# 恢复
docker compose down
tar -xzf data/backups/askdata-data-YYYYmmdd-HHMMSS.tar.gz -C .
docker compose up -d
```

语义层每次保存都会自动备份到 `data/backups/metrics-*.yml`。

## 6. 升级

```bash
docker compose exec app python scripts/backup.py --keep 7
git pull
docker compose up -d --build
docker compose ps
```

## 7. 监控

Prometheus 抓取（设置 `METRICS_TOKEN` 后）：

```yaml
scrape_configs:
  - job_name: askdata
    authorization:
      credentials: <METRICS_TOKEN>
    static_configs:
      - targets: ["askdata.example.com:8000"]
```

关键指标：`askdata_ask_total{route,result}`、`askdata_ask_latency_ms_sum/count`、`askdata_http_requests_total{status=~"5.."}`、`askdata_login_total{result="fail"}`。

## 8. 接入客户数据

1. 将客户只读库放到 `data/`（SQLite 文件），或替换 `ASK_DATA_DB`
2. 按客户业务改写 `data/metrics.yml`（指标、来源表、时间列、维度、口径规则）
3. 登录管理员 →「语义层」→ 校验并保存（保存前会校验 YAML，旧版本自动备份）
4. 用 5–10 个已知答案的问题做验收对账，确认口径与数仓报表一致

## 9. 故障排查

| 现象 | 排查 |
|---|---|
| 一直 401 | 浏览器是否带 Cookie；`COOKIE_SECURE=1` 但未走 HTTPS |
| `/api/ready` llm=false | 模型 Key/网关不可达 |
| 查询超时 | 模型延迟或 SQL 扫描过大；调整 `ASK_TIMEOUT_SECONDS` |
| 数据库被锁 | 确认只读连接与 WAL；不要用写事务长期占用 |
| 审计写入失败 | `data/` 权限（容器 UID 10001）与磁盘空间 |
| 保存语义层 400 | 按返回的字段错误修正 YAML |

## 10. 安全基线（上线前逐条确认）

- [ ] 业务库使用只读账号，应用侧 SQL 闸门开启
- [ ] `ADMIN_PASSWORD` 已改为强口令，随机口令文件已删除
- [ ] `COOKIE_SECURE=1`，全站 HTTPS
- [ ] `METRICS_TOKEN` 已设置
- [ ] 审计保留天数符合客户合规要求
- [ ] 模型 API Key 只存在 `.env`，未写入镜像与日志
- [ ] `data/` 仅运维账号可读
