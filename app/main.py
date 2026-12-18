from __future__ import annotations

import asyncio
import json
import os
import queue
import re
import secrets
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .audit import AuditStore
from .auth import (
    COOKIE_NAME,
    GUEST_TTL_SECONDS,
    ROLE_RANK,
    ROLES,
    AuthStore,
    current_user,
    require_admin,
    require_analyst,
)
from .config import Settings
from .executor import execute_readonly
from .limits import RateLimiter
from .llm import GeminiPoolLLM, MockLLM, build_llm
from .metrics import load_metrics
from .observability import log_trace, recent_traces
from .ops import OpsMetrics
from .pipeline import AskPipeline
from .schema_catalog import TABLE_DESCRIPTIONS, load_schema
from .schemas import AskRequest, AskResponse
from .semantic_admin import load_metrics_text, save_metrics, validate_metrics_text

STATIC_DIR = Path(__file__).resolve().parent / "static"
VERSION = "1.0.0"
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
QUERY_FAILURE = "查询未完成，请调整问题或稍后重试。"
HIDDEN_METRIC_FIELDS = (
    "formula",
    "grain",
    "time_column",
    "source_tables",
    "dimensions",
    "synonyms",
    "require_cancelled_filter",
    "forbid_columns",
)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8, max_length=200)
    role: str = Field(default="viewer")


class UserActiveRequest(BaseModel):
    active: bool


class SemanticUpdateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=400_000)


def _client_ip(request: Request) -> str:
    """默认只信直连地址；只有显式开启 TRUST_FORWARDED_FOR（部署在可信代理后）
    才读取 X-Forwarded-For，避免伪造头部绕过登录限流、污染审计 IP。"""
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and settings.trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def _is_local(request: Request) -> bool:
    host = _client_ip(request)
    return host in ("127.0.0.1", "::1", "localhost")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    schema = load_schema(settings.db_path)
    metrics = load_metrics(settings.metrics_path)
    llm = build_llm(settings)
    pipeline = AskPipeline(settings, schema, metrics, llm)
    # 仅在明确开启的演示站允许访客查数。单独构建图，避免并发时切换正式用户的模型。
    guest_pipeline = None
    guest_llm_mode: str | None = None
    if settings.guest_enabled:
        if (
            settings.guest_live_llm
            and settings.llm_mode.lower() == "gemini"
            and settings.gemini_api_key
        ):
            if isinstance(llm, GeminiPoolLLM):
                guest_llm = GeminiPoolLLM(
                    settings,
                    allow_mock_fallback=True,
                    primary_clients=llm.primary_clients,
                    repair_client=llm.repair_client,
                )
                guest_llm.daily_budget = llm.daily_budget
                guest_llm.repair_budget = llm.repair_budget
                guest_llm._cooldowns = llm._cooldowns
                guest_llm._cooldown_lock = llm._cooldown_lock
            else:
                guest_llm = GeminiPoolLLM(settings, allow_mock_fallback=True)
            guest_pipeline = AskPipeline(settings, schema, metrics, guest_llm)
            guest_llm_mode = "gemini"
        else:
            guest_settings = replace(
                settings,
                llm_mode="mock",
                qwen_api_key="",
                deepseek_api_key="",
                gemini_api_key="",
            )
            guest_pipeline = AskPipeline(guest_settings, schema, metrics, MockLLM())
            guest_llm_mode = "mock"

    table_counts: dict[str, int] = {}
    for tbl in schema:
        cnt = execute_readonly(settings.db_path, f'SELECT COUNT(*) AS n FROM "{tbl}"', max_rows=1)
        table_counts[tbl] = int(cnt.rows[0]["n"]) if cnt.ok and cnt.rows else 0

    auth = AuthStore(settings.app_db_path, settings.session_days)
    audit = AuditStore(settings.app_db_path, settings.audit_retention_days)
    limiter = RateLimiter()
    ops = OpsMetrics()
    semantic_lock = threading.Lock()

    if auth.count_users() == 0:
        password = settings.admin_password or secrets.token_urlsafe(12)
        auth.create_user(settings.admin_username, password, "admin")
        if not settings.admin_password:
            password_file = settings.app_db_path.parent / "admin-initial-password.txt"
            password_file.write_text(
                f"username={settings.admin_username}\npassword={password}\n",
                encoding="utf-8",
            )
            print(
                f"[askdata] 已创建初始管理员 {settings.admin_username}，"
                f"随机口令写入 {password_file}"
            )
    auth.purge_expired_sessions()
    pipeline.memory.delete_guest_turns(auth.purge_guests(all_guests=not settings.guest_enabled))
    audit.purge()

    app = FastAPI(
        title="AskData",
        description="可审计的 Text-to-SQL 数据问数 Agent（私有化试点版）",
        version=VERSION,
    )
    app.state.settings = settings
    app.state.schema = schema
    app.state.metrics = metrics
    app.state.pipeline = pipeline
    app.state.guest_pipeline = guest_pipeline
    app.state.auth = auth
    app.state.audit = audit
    app.state.limiter = limiter
    app.state.ops = ops
    app.state.semantic_lock = semantic_lock

    @app.middleware("http")
    async def hardening(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > settings.max_body_bytes:
            return JSONResponse({"detail": "请求体过大"}, status_code=413)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "拒绝跨站请求"}, status_code=403)
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        ops.record_request(
            request.method,
            path,
            response.status_code,
            int((time.perf_counter() - started) * 1000),
        )
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'"
        )
        return response

    def _audit_ask(
        user: dict, ip: str, question: str, result: dict, request_id: str
    ) -> None:
        audit.record(
            user=user["username"],
            role=user["role"],
            action="ask",
            ip=ip,
            question=question,
            resolved_question=result.get("resolved_question", ""),
            route=result.get("route", ""),
            sql=result.get("sql") or "",
            row_count=int(result.get("row_count", 0) or 0),
            latency_ms=int(result.get("latency_ms", 0) or 0),
            error=result.get("error") or "",
            detail={
                "request_id": request_id,
                "model": result.get("model", ""),
                "metric_keys": result.get("metric_keys", []),
                "attempts": result.get("attempts", 0),
                "tokens": int((result.get("usage") or {}).get("prompt_tokens", 0))
                + int((result.get("usage") or {}).get("completion_tokens", 0)),
            },
        )

    def _scoped_session(user: dict, session_id: str | None) -> str | None:
        if session_id and not SESSION_ID_RE.fullmatch(session_id):
            raise HTTPException(status_code=400, detail="非法的会话 ID")
        return f"u{user['id']}:{session_id}" if session_id else None

    def _ask_pipeline(user: dict, ip: str) -> AskPipeline:
        selected = pipeline
        key = f"ask:{user['id']}"
        limit = settings.ask_rate_limit_per_min
        if user["role"] == "guest":
            if not settings.guest_enabled or guest_pipeline is None:
                raise HTTPException(status_code=403, detail="访客体验未开放")
            selected = guest_pipeline
            # 重新领取访客 Cookie 不能绕开问数限流。
            key = f"guest:ask:{ip}"
            if limit <= 0:
                limit = 30
        if not limiter.allow(key, limit, 60):
            raise HTTPException(status_code=429, detail="提问过于频繁，请稍后再试")
        return selected

    def _finish_guest(user: dict, token: str) -> None:
        # 退出或过期可能与正在执行的请求并发。清理比注销晚写入的记录。
        if user["role"] == "guest" and not auth.user_for_token(token):
            pipeline.memory.delete_guest_turns([user["id"]])

    def _redact(user: dict, result: dict) -> dict:
        """访客仅可查看本次已执行的 SQL 和步骤，查看者只保留业务结果。"""
        if ROLE_RANK.get(user["role"], 0) >= ROLE_RANK["analyst"]:
            return result
        result["raw_sql"] = ""
        result["guard_reason"] = ""
        result["selected_tables"] = []
        result["caliber_issues"] = []
        result["usage"] = {}
        if result.get("error"):
            result["error"] = QUERY_FAILURE
            result["answer"] = QUERY_FAILURE
        if user["role"] == "guest":
            allowed = {"name", "ms", "attempt", "rows", "ok", "route", "tables", "model"}
            result["spans"] = [
                {key: value for key, value in span.items() if key in allowed}
                for span in result.get("spans", [])
            ]
        else:
            result["spans"] = []
            result["trace"] = []
            result["attempts"] = 0
        if user["role"] != "guest" or not result.get("guard_ok") or result.get("error"):
            result["sql"] = None
            result["used_tables"] = []
        return result

    # ---------- 公共端点 ----------

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "service": "askdata", "version": VERSION}

    @app.get("/api/ready")
    def ready() -> dict:
        probe = execute_readonly(settings.db_path, "SELECT 1 AS ok", max_rows=1)
        db_ok = probe.error is None
        mode = settings.llm_mode.lower()
        llm_ok = mode == "mock" or bool(
            settings.gemini_api_key
            if mode == "gemini"
            else (
                settings.deepseek_api_key
                if mode == "deepseek"
                else settings.qwen_api_key
            )
        )
        return {
            "status": "ok" if db_ok and llm_ok else "degraded",
            "db": db_ok,
            "llm": llm_ok,
            "llm_mode": mode,
            "guest_enabled": settings.guest_enabled,
            "guest_llm_mode": guest_llm_mode if settings.guest_enabled else None,
            "metrics": len(pipeline.layer.metrics),
            "tables": len(schema),
            "data_as_of": pipeline.as_of,
        }

    def _set_login_cookie(
        response: Response, token: str, user: dict, ip: str, lifetime: int
    ) -> dict:
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=lifetime,
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            path="/",
        )
        ops.record_login("ok")
        audit.record(user=user["username"], role=user["role"], action="login", ip=ip)
        return {"user": user}

    @app.post("/api/auth/guest")
    def guest_login(request: Request, response: Response) -> dict:
        if not settings.guest_enabled or guest_pipeline is None:
            raise HTTPException(status_code=403, detail="访客体验未开放")
        ip = _client_ip(request)
        limit = settings.login_rate_limit_per_min
        if not limiter.allow(f"guest:login:{ip}", limit if limit > 0 else 5, 60):
            raise HTTPException(status_code=429, detail="访问过于频繁，请稍后再试")
        pipeline.memory.delete_guest_turns(auth.purge_guests())
        token, user = auth.create_guest_session()
        return _set_login_cookie(response, token, user, ip, GUEST_TTL_SECONDS)

    @app.post("/api/auth/login")
    def login(payload: LoginRequest, request: Request, response: Response) -> dict:
        ip = _client_ip(request)
        limit_key = f"login:{ip}"
        if limiter.is_blocked(limit_key, settings.login_rate_limit_per_min, 60):
            raise HTTPException(status_code=429, detail="登录尝试过于频繁，请稍后再试")
        user = auth.verify_login(payload.username, payload.password)
        if not user:
            limiter.hit(limit_key, 60)
            ops.record_login("fail")
            audit.record(
                user=payload.username[:64],
                role="",
                action="login_failed",
                ip=ip,
                error="bad_credentials",
            )
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        limiter.reset(limit_key)
        token = auth.create_session(user["id"], ip)
        return _set_login_cookie(response, token, user, ip, settings.session_days * 86400)

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response) -> dict:
        token = request.cookies.get(COOKIE_NAME)
        user = auth.user_for_token(token)
        guest_id = auth.delete_session(token)
        if guest_id is not None:
            pipeline.memory.delete_guest_turns([guest_id])
        response.delete_cookie(COOKIE_NAME, path="/")
        if user:
            audit.record(
                user=user["username"],
                role=user["role"],
                action="logout",
                ip=_client_ip(request),
            )
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(user: dict = Depends(current_user)) -> dict:
        return {"user": user}

    @app.get("/api/auth/session")
    def auth_session(request: Request) -> dict:
        token = request.cookies.get(COOKIE_NAME)
        user = auth.user_for_token(token)
        if user and user["role"] == "guest" and not settings.guest_enabled:
            user = None
        return {"user": user}

    # ---------- 业务端点 ----------

    @app.get("/api/data-catalog")
    def data_catalog(user: dict = Depends(current_user)) -> dict:
        items = []
        ordered = sorted(
            schema.keys(),
            key=lambda name: (0 if name.startswith("fact_") else 1, name),
        )
        for name in ordered:
            info = schema[name]
            items.append(
                {
                    "name": name,
                    "kind": "fact" if name.startswith("fact_") else "dim",
                    "description": TABLE_DESCRIPTIONS.get(name, ""),
                    "rows": table_counts.get(name, 0),
                    "columns": [
                        {
                            "name": col["name"],
                            "type": col["type"],
                            "pk": bool(col.get("pk")),
                        }
                        for col in info["columns"]
                    ],
                    "foreign_keys": list(info["foreign_keys"]),
                }
            )
        return {"tables": items, "total": len(items)}

    @app.get("/api/metrics")
    def metrics_view(user: dict = Depends(current_user)) -> dict:
        catalog = pipeline.layer.catalog()
        if ROLE_RANK.get(user["role"], 0) >= ROLE_RANK["analyst"]:
            return catalog
        catalog.pop("governance", None)
        catalog["dimensions"] = {
            key: {"label": item["label"]} for key, item in catalog["dimensions"].items()
        }
        for metric in catalog["metrics"]:
            for field in HIDDEN_METRIC_FIELDS:
                metric.pop(field, None)
        return catalog

    @app.get("/api/sessions")
    def sessions(user: dict = Depends(current_user)) -> dict:
        prefix = f"u{user['id']}:"
        items = pipeline.memory.list_sessions(prefix, limit=30)
        return {
            "sessions": [
                {
                    "id": item["session_id"][len(prefix):],
                    "turns": item["turns"],
                    "updated_at": item["updated_at"],
                    "title": item["title"],
                    "last_question": item["last_question"],
                }
                for item in items
            ]
        }

    @app.get("/api/sessions/{client_id}")
    def session_detail(client_id: str, user: dict = Depends(current_user)) -> dict:
        if not SESSION_ID_RE.match(client_id):
            raise HTTPException(status_code=400, detail="非法的会话 ID")
        turns = pipeline.memory.session_turns(f"u{user['id']}:{client_id}")
        views = []
        for turn in turns:
            view = turn.get("view")
            if view:
                views.append(_redact(user, {**view, "session_id": client_id}))
            else:
                views.append(
                    {
                        "question": turn["question"],
                        "route": turn["route"],
                        "answer": turn["answer"]
                        or "这是一条旧版会话记录，仅保留问题与结论；结果明细从新版本开始保存。",
                        "legacy": True,
                        "sql": None,
                        "columns": [],
                        "column_meta": [],
                        "rows": [],
                        "row_count": 0,
                        "data_as_of": "",
                        "error": None,
                    }
                )
        return {"turns": views}

    @app.delete("/api/sessions/{client_id}")
    def delete_session(client_id: str, user: dict = Depends(current_user)) -> dict:
        if not SESSION_ID_RE.match(client_id):
            raise HTTPException(status_code=400, detail="非法的会话 ID")
        removed = pipeline.memory.delete_session(f"u{user['id']}:{client_id}")
        return {"deleted": removed}

    @app.get("/api/schema")
    def schema_view(user: dict = Depends(require_analyst)) -> dict:
        return {"tables": sorted(schema.keys()), "schema": schema}

    @app.get("/api/traces")
    def traces(limit: int = 20, user: dict = Depends(require_analyst)) -> dict:
        return {"traces": recent_traces(limit)}

    @app.post("/api/ask", response_model=AskResponse)
    def ask(
        payload: AskRequest, request: Request, user: dict = Depends(current_user)
    ) -> AskResponse:
        ip = _client_ip(request)
        selected = _ask_pipeline(user, ip)
        try:
            result = selected.ask(
                payload.question, _scoped_session(user, payload.session_id)
            )
        finally:
            _finish_guest(user, request.state.auth_token)
        log_trace(payload.question, result)
        _audit_ask(user, ip, payload.question, result, request.state.request_id)
        ops.record_ask(result.get("route", ""), not result.get("error"), result.get("latency_ms", 0))
        result["session_id"] = payload.session_id or ""
        return AskResponse(**_redact(user, result))

    @app.post("/api/ask/stream")
    async def ask_stream(
        payload: AskRequest, request: Request, user: dict = Depends(current_user)
    ) -> StreamingResponse:
        ip = _client_ip(request)
        request_id = request.state.request_id
        selected = _ask_pipeline(user, ip)
        events: queue.Queue = queue.Queue()
        session_key = _scoped_session(user, payload.session_id)

        def sink(event: dict) -> None:
            if ROLE_RANK.get(user["role"], 0) < ROLE_RANK["analyst"]:
                event = {
                    key: value for key, value in event.items()
                    if key in {"type", "node", "attempt", "ok"}
                }
            events.put(event)

        def worker() -> None:
            try:
                try:
                    result = selected.ask(payload.question, session_key, sink)
                finally:
                    _finish_guest(user, request.state.auth_token)
                log_trace(payload.question, result)
                _audit_ask(user, ip, payload.question, result, request_id)
                ops.record_ask(
                    result.get("route", ""), not result.get("error"), result.get("latency_ms", 0)
                )
                result["session_id"] = payload.session_id or ""
                events.put({"type": "result", "data": _redact(user, result)})
            except Exception as exc:  # 流式接口也要把失败显式返回给前端
                audit.record(
                    user=user["username"],
                    role=user["role"],
                    action="ask",
                    ip=ip,
                    question=payload.question,
                    error=str(exc)[:500],
                    detail={"request_id": request_id},
                )
                ops.record_ask("error", False, 0)
                can_inspect = ROLE_RANK.get(user["role"], 0) >= ROLE_RANK["analyst"]
                events.put({"type": "error", "message": str(exc) if can_inspect else QUERY_FAILURE})
            finally:
                events.put(None)

        threading.Thread(target=worker, daemon=True).start()

        async def generator():
            while True:
                item = await asyncio.to_thread(events.get)
                if item is None:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---------- 管理端点 ----------

    @app.get("/api/admin/users")
    def list_users(user: dict = Depends(require_admin)) -> dict:
        return {"users": auth.list_users(), "roles": list(ROLES)}

    @app.post("/api/admin/users")
    def create_user(
        payload: UserCreateRequest, request: Request, user: dict = Depends(require_admin)
    ) -> dict:
        try:
            created = auth.create_user(payload.username, payload.password, payload.role)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        audit.record(
            user=user["username"],
            role=user["role"],
            action="user_create",
            ip=_client_ip(request),
            detail={"username": created["username"], "role": created["role"]},
        )
        return {"user": created}

    @app.patch("/api/admin/users/{user_id}")
    def update_user(
        user_id: int,
        payload: UserActiveRequest,
        request: Request,
        user: dict = Depends(require_admin),
    ) -> dict:
        if user_id == user["id"] and not payload.active:
            raise HTTPException(status_code=400, detail="不能停用当前登录账号")
        if not auth.set_active(user_id, payload.active):
            raise HTTPException(status_code=404, detail="用户不存在")
        audit.record(
            user=user["username"],
            role=user["role"],
            action="user_update",
            ip=_client_ip(request),
            detail={"user_id": user_id, "active": payload.active},
        )
        return {"ok": True}

    @app.get("/api/admin/audit")
    def audit_list(
        limit: int = 50,
        offset: int = 0,
        user_name: str | None = None,
        action: str | None = None,
        user: dict = Depends(require_admin),
    ) -> dict:
        return {
            "total": audit.count(),
            "items": audit.list(limit=limit, offset=offset, user=user_name, action=action),
        }

    @app.get("/api/admin/audit.csv")
    def audit_csv(user: dict = Depends(require_admin)) -> PlainTextResponse:
        return PlainTextResponse(
            audit.export_csv(),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": "attachment; filename=askdata-audit.csv"
            },
        )

    @app.get("/api/admin/semantic")
    def semantic_get(user: dict = Depends(require_admin)) -> dict:
        content = load_metrics_text(settings.metrics_path)
        return {
            "content": content,
            "metrics": len(pipeline.layer.metrics),
            "errors": validate_metrics_text(content),
            "backup_dir": str(settings.backup_dir),
        }

    @app.put("/api/admin/semantic")
    def semantic_put(
        payload: SemanticUpdateRequest,
        request: Request,
        user: dict = Depends(require_admin),
    ) -> dict:
        try:
            with semantic_lock:
                saved = save_metrics(settings, payload.content)
                pipeline.reload_semantic()
                if guest_pipeline is not None:
                    guest_pipeline.reload_semantic()
                app.state.metrics = pipeline.metrics
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        audit.record(
            user=user["username"],
            role=user["role"],
            action="semantic_update",
            ip=_client_ip(request),
            detail={
                "backup": saved.get("backup"),
                "metrics": len(pipeline.layer.metrics),
            },
        )
        return {
            "ok": True,
            "metrics": len(pipeline.layer.metrics),
            "backup": saved.get("backup"),
            "errors": [],
        }

    @app.get("/api/admin/stats")
    def stats(user: dict = Depends(require_admin)) -> dict:
        return {
            "audit_total": audit.count(),
            "users": len(auth.list_users()),
            "metrics": len(pipeline.layer.metrics),
            "uptime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    @app.get("/metrics")
    def metrics_text(request: Request) -> PlainTextResponse:
        if settings.metrics_token:
            header = request.headers.get("authorization", "")
            if header != f"Bearer {settings.metrics_token}":
                raise HTTPException(status_code=403, detail="metrics token 无效")
        elif not _is_local(request):
            raise HTTPException(
                status_code=403, detail="未配置 METRICS_TOKEN，仅允许本机访问"
            )
        return PlainTextResponse(ops.render(), media_type="text/plain; version=0.0.4")

    @app.get("/login", include_in_schema=False)
    @app.get("/admin", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app


if os.getenv("ASKDATA_SKIP_DEFAULT_APP") != "1":
    app = create_app()
