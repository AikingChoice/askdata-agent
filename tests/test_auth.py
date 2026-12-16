from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "admin-test-123"


def test_protected_endpoints_require_login(anon):
    assert anon.get("/api/metrics").status_code == 401
    assert anon.get("/api/schema").status_code == 401
    assert anon.get("/api/traces").status_code == 401
    assert anon.get("/api/admin/users").status_code == 401
    assert anon.post("/api/ask", json={"question": "上月 GMV"}).status_code == 401


def test_login_sets_httponly_cookie(anon):
    response = anon.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200
    assert response.json()["user"]["role"] == "admin"
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert anon.get("/api/auth/me").json()["user"]["username"] == "admin"


def test_bad_login_is_audited(admin):
    response = admin.post(
        "/api/auth/login", json={"username": "admin", "password": "wrong-pass-1"}
    )
    assert response.status_code == 401
    items = admin.get("/api/admin/audit?action=login_failed").json()["items"]
    assert items and items[0]["user"] == "admin"


def test_viewer_cannot_reach_admin_endpoints(admin):
    created = admin.post(
        "/api/admin/users",
        json={"username": "viewer1", "password": "viewer-pass-1", "role": "viewer"},
    )
    assert created.status_code == 200
    with TestClient(admin.app) as viewer:
        login = viewer.post(
            "/api/auth/login",
            json={"username": "viewer1", "password": "viewer-pass-1"},
        )
        assert login.status_code == 200
        assert viewer.get("/api/metrics").status_code == 200
        viewer_catalog = viewer.get("/api/metrics").json()
        assert all("table" not in item for item in viewer_catalog["dimensions"].values())
        gmv = next(metric for metric in viewer_catalog["metrics"] if metric["key"] == "gmv")
        assert "formula" not in gmv and "source_tables" not in gmv
        ask = viewer.post("/api/ask", json={"question": "上月 GMV 是多少？"})
        assert ask.status_code == 200
        assert ask.json()["sql"] is None
        assert not ask.json()["used_tables"]
        assert ask.json()["spans"] == []
        assert ask.json()["rows"][0]["gmv"]
        assert viewer.get("/api/admin/users").status_code == 403
        assert viewer.get("/api/schema").status_code == 403
        assert viewer.get("/api/traces").status_code == 403
        assert viewer.get("/api/admin/audit").status_code == 403
        with viewer.stream(
            "POST", "/api/ask/stream", json={"question": "上月 GMV 是多少？"}
        ) as stream:
            body = "".join(stream.iter_text())
        assert "fact_orders" not in body
        assert '"sql"' not in body or '"sql": null' in body


def test_viewer_never_gets_technical_errors(admin, monkeypatch):
    admin.post(
        "/api/admin/users",
        json={"username": "reader", "password": "reader-pass", "role": "viewer"},
    )
    pipeline = admin.app.state.pipeline
    with TestClient(admin.app) as viewer:
        viewer.post("/api/auth/login", json={"username": "reader", "password": "reader-pass"})
        payload = {"question": "上月 GMV 是多少？", "session_id": "failed"}
        monkeypatch.setattr(
            pipeline.llm, "generate_sql", lambda *args, **kwargs: "SELECT * FROM secret_table"
        )
        failed = viewer.post("/api/ask", json=payload)
        assert failed.json()["error"]
        assert failed.json()["guard_reason"] == ""
        for response in (
            failed,
            viewer.post("/api/ask/stream", json=payload),
            viewer.get("/api/sessions/failed"),
        ):
            assert "secret_table" not in response.text
            assert "fact_orders" not in response.text
            assert "SELECT" not in response.text

        def fail(*args):
            raise RuntimeError("SELECT * FROM secret_table")

        monkeypatch.setattr(pipeline, "ask", fail)
        stream = viewer.post("/api/ask/stream", json=payload)
        assert '"type": "error"' in stream.text
        assert "secret_table" not in stream.text


def test_analyst_sees_sql_but_cannot_manage(admin):
    admin.post(
        "/api/admin/users",
        json={"username": "analyst1", "password": "analyst-pass-1", "role": "analyst"},
    )
    with TestClient(admin.app) as analyst:
        analyst.post(
            "/api/auth/login",
            json={"username": "analyst1", "password": "analyst-pass-1"},
        )
        ask = analyst.post("/api/ask", json={"question": "上月 GMV 是多少？"})
        assert ask.status_code == 200
        assert ask.json()["sql"]
        assert analyst.get("/api/schema").status_code == 200
        analyst_catalog = analyst.get("/api/metrics").json()
        gmv = next(metric for metric in analyst_catalog["metrics"] if metric["key"] == "gmv")
        assert gmv["formula"]
        assert analyst.get("/api/admin/users").status_code == 403
        assert analyst.get("/api/admin/semantic").status_code == 403


def test_logout_invalidates_session(admin):
    assert admin.get("/api/auth/me").status_code == 200
    assert admin.post("/api/auth/logout").status_code == 200
    assert admin.get("/api/auth/me").status_code == 401


def test_deactivated_user_loses_access(admin):
    admin.post(
        "/api/admin/users",
        json={"username": "viewer2", "password": "viewer-pass-2", "role": "viewer"},
    )
    users = admin.get("/api/admin/users").json()["users"]
    viewer = next(item for item in users if item["username"] == "viewer2")
    with TestClient(admin.app) as client:
        client.post(
            "/api/auth/login",
            json={"username": "viewer2", "password": "viewer-pass-2"},
        )
        assert client.get("/api/auth/me").status_code == 200
        response = admin.patch(
            f"/api/admin/users/{viewer['id']}", json={"active": False}
        )
        assert response.status_code == 200
        assert client.get("/api/auth/me").status_code == 401


def test_cannot_deactivate_self(admin):
    users = admin.get("/api/admin/users").json()["users"]
    me = next(item for item in users if item["username"] == "admin")
    response = admin.patch(f"/api/admin/users/{me['id']}", json={"active": False})
    assert response.status_code == 400


def test_login_rate_limit(tmp_path):
    settings = Settings(
        llm_mode="mock",
        app_db_path=tmp_path / "app.db",
        admin_password=ADMIN_PASSWORD,
        login_rate_limit_per_min=3,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        for _ in range(3):
            assert (
                client.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "bad-password"},
                ).status_code
                == 401
            )
        assert (
            client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "bad-password"},
            ).status_code
            == 429
        )


def test_bootstrap_writes_password_when_missing(tmp_path):
    settings = Settings(
        llm_mode="mock",
        app_db_path=tmp_path / "app.db",
        admin_username="admin",
        admin_password="",
    )
    with TestClient(create_app(settings)) as client:
        password_file = tmp_path / "admin-initial-password.txt"
        assert password_file.exists()
        text = password_file.read_text(encoding="utf-8")
        password = text.split("password=", 1)[1].strip()
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": password}
        )
        assert response.status_code == 200
