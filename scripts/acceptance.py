from __future__ import annotations

"""交付验收脚本：对运行中的 AskData 实例跑一遍关键检查。

用法：
    python scripts/acceptance.py --base http://127.0.0.1:8000 \
        --admin admin --password '<ADMIN_PASSWORD>' [--create-viewer]
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

PASSED: list[str] = []
FAILED: list[str] = []


class Headers(dict):
    def get(self, key, default=None):
        for name, value in self.items():
            if name.lower() == key.lower():
                return value
        return default


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(CookieJar())
        )

    def request(self, method: str, path: str, payload: dict | None = None):
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        try:
            with self.opener.open(request, timeout=60) as response:
                body = response.read().decode("utf-8")
                message = response.headers
                result = Headers({key: value for key, value in message.items()})
                cookies = message.get_all("Set-Cookie") or []
                if cookies:
                    result["Set-Cookie"] = "; ".join(cookies)
                return response.status, body, result
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), Headers(dict(exc.headers))


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        PASSED.append(name)
        print(f"PASS  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name} {detail}")


def json_of(body: str) -> dict:
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return {}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--admin", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--viewer", default="")
    parser.add_argument("--viewer-password", default="")
    args = parser.parse_args()

    anon = Client(args.base)

    status, body, _ = anon.request("GET", "/api/health")
    check("健康检查", status == 200 and json_of(body).get("status") == "ok", body[:200])

    status, body, _ = anon.request("GET", "/api/ready")
    ready = json_of(body)
    check("就绪检查（db + llm）", status == 200 and ready.get("db") and ready.get("llm"), body[:200])

    status, _, headers = anon.request("GET", "/api/metrics")
    check("未登录访问业务接口被拒绝", status == 401, str(status))
    check("安全响应头", headers.get("X-Frame-Options") == "DENY", str(headers))

    status, _, _ = anon.request(
        "POST", "/api/auth/login", {"username": args.admin, "password": "wrong-password"}
    )
    check("错误口令被拒绝", status == 401, str(status))

    admin = Client(args.base)
    status, body, headers = admin.request(
        "POST", "/api/auth/login", {"username": args.admin, "password": args.password}
    )
    check("管理员登录", status == 200, body[:200])
    check(
        "会话 Cookie 为 HttpOnly",
        "httponly" in headers.get("Set-Cookie", "").lower(),
        headers.get("Set-Cookie", ""),
    )

    status, body, _ = admin.request("GET", "/api/auth/me")
    check("读取当前用户", status == 200 and json_of(body).get("user", {}).get("role") == "admin")

    status, body, _ = admin.request(
        "POST", "/api/ask", {"question": "上月 GMV 是多少？", "session_id": "acceptance"}
    )
    result = json_of(body)
    check("管理员问数", status == 200 and result.get("route") == "sql", body[:200])
    check("结果带口径元信息", bool(result.get("column_meta")) and bool(result.get("data_as_of")))

    status, body, _ = admin.request("GET", "/api/admin/audit?limit=5&action=ask")
    audit = json_of(body)
    check("审计写入", status == 200 and audit.get("items"), body[:200])

    status, body, _ = admin.request("GET", "/api/admin/audit.csv")
    check("审计导出 CSV", status == 200 and "question" in body.splitlines()[0])

    status, body, _ = admin.request("GET", "/api/admin/semantic")
    check("读取语义层", status == 200 and "metrics" in json_of(body))

    status, body, _ = admin.request(
        "PUT", "/api/admin/semantic", {"content": "version: [broken"}
    )
    check("非法语义层被拒绝", status == 400, str(status))

    if args.viewer and args.viewer_password:
        viewer = Client(args.base)
        status, body, _ = viewer.request(
            "POST",
            "/api/auth/login",
            {"username": args.viewer, "password": args.viewer_password},
        )
        check("业务用户登录", status == 200, body[:200])
        status, body, _ = viewer.request(
            "POST", "/api/ask", {"question": "上月 GMV 是多少？"}
        )
        viewer_result = json_of(body)
        check(
            "业务用户看不到 SQL",
            status == 200 and viewer_result.get("sql") is None,
            body[:200],
        )
        status, _, _ = viewer.request("GET", "/api/admin/users")
        check("业务用户不能管理用户", status == 403, str(status))
        status, _, _ = viewer.request("GET", "/api/admin/audit")
        check("业务用户不能看审计", status == 403, str(status))

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
