import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.config import Settings
from app.main import create_app

QUESTION = {"question": "上月 GMV 是多少？", "session_id": "shared-id"}


@pytest.fixture
def demo(settings):
    settings.guest_enabled = True
    return create_app(settings)


def test_guest_is_opt_in(settings, monkeypatch):
    monkeypatch.delenv("ENABLE_GUEST_DEMO", raising=False)
    assert not Settings().guest_enabled
    settings.guest_enabled = False
    with TestClient(create_app(settings)) as client:
        ready = client.get("/api/ready").json()
        assert ready["guest_enabled"] is False
        assert ready["guest_llm_mode"] is None
        assert client.post("/api/auth/guest").status_code == 403
        assert client.get("/api/auth/me").status_code == 401


def test_guest_history_and_sql_are_private(demo):
    with TestClient(demo) as first, TestClient(demo) as second:
        ready = first.get("/api/ready").json()
        assert ready["guest_enabled"] and ready["guest_llm_mode"] == "mock"
        response = first.post("/api/auth/guest")
        user = response.json()["user"]
        assert user["role"] == "guest" and user["id"] < 0
        assert first.get("/api/auth/me").json()["user"] == user
        cookie = response.headers["set-cookie"].lower()
        assert "max-age=3600" in cookie and "httponly" in cookie and "samesite=lax" in cookie
        other_user = second.post("/api/auth/guest").json()["user"]
        assert other_user["id"] != user["id"]
        assert demo.state.auth.count_users() == 1
        for path in ("/api/schema", "/api/traces", "/api/admin/users", "/api/admin/audit"):
            assert first.get(path).status_code == 403
        assert "fact_orders" not in first.get("/api/metrics").text
        data = first.post("/api/ask", json=QUESTION).json()
        assert data["guard_ok"] and data["spans"] and data["model"] == "mock"
        assert "fact_orders" in data["sql"] and "fact_orders" in data["used_tables"]
        assert data["date_range"] == {"start": "2026-10-01", "end": "2026-10-31"}
        assert not data["raw_sql"] and not data["selected_tables"]
        assert second.get("/api/sessions").json()["sessions"] == []
        assert second.get("/api/sessions/shared-id").json()["turns"] == []
        assert second.delete("/api/sessions/shared-id").json()["deleted"] == 0
        second.post("/api/ask", json={**QUESTION, "question": "退款率怎么算？"})
        history = first.get("/api/sessions/shared-id").json()["turns"]
        assert len(history) == 1 and history[0]["session_id"] == "shared-id"
        assert history[0]["sql"] == data["sql"] and history[0]["spans"]
        assert first.post("/api/auth/logout").status_code == 200
        assert first.get("/api/auth/me").status_code == 401
        assert not demo.state.pipeline.memory.list_sessions(f"u{user['id']}:")
        assert second.get("/api/sessions").json()["sessions"][0]["title"] == "退款率怎么算？"


def test_guest_never_calls_regular_model(settings, monkeypatch):
    class RegularModel:
        model = "regular"

        def generate_sql(self, *args, **kwargs):
            pytest.fail("访客请求不应调用正式模型")

    settings.guest_enabled = True
    settings.llm_mode = "qwen"
    monkeypatch.setattr("app.main.build_llm", lambda settings: RegularModel())
    with TestClient(create_app(settings)) as client:
        assert client.app.state.pipeline.llm.model == "regular"
        assert client.post("/api/auth/guest").status_code == 200
        assert client.post("/api/ask", json=QUESTION).json()["model"] == "mock"
        body = client.post("/api/ask/stream", json=QUESTION).text
        events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
        assert all("tables" not in event for event in events)
        result = events[-1]["data"]
        assert result["model"] == "mock" and result["spans"] and result["sql"]
        assert result["selected_tables"] == []


def test_guest_only_sees_sql_for_successful_queries(demo, monkeypatch):
    monkeypatch.setattr(
        demo.state.guest_pipeline.llm, "generate_sql",
        lambda *args, **kwargs: "SELECT * FROM secret_table",
    )
    with TestClient(demo) as client:
        client.post("/api/auth/guest")
        for response in (
            client.post("/api/ask", json=QUESTION),
            client.post("/api/ask/stream", json=QUESTION),
            client.get("/api/sessions/shared-id"),
        ):
            assert "secret_table" not in response.text
            assert "fact_orders" not in response.text
        turn = client.get("/api/sessions/shared-id").json()["turns"][0]
        assert turn["error"] and not turn["sql"] and not turn["used_tables"]
        assert turn["spans"] and all("reason" not in span for span in turn["spans"])


def test_guest_expires_and_history_is_purged(demo, monkeypatch):
    with TestClient(demo) as client:
        guest_id = client.post("/api/auth/guest").json()["user"]["id"]
        client.post("/api/ask", json=QUESTION)
        prefix = f"u{guest_id}:"
        assert demo.state.pipeline.memory.list_sessions(prefix)
        later = auth.utcnow() + timedelta(hours=2)
        monkeypatch.setattr(auth, "utcnow", lambda: later)
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/guest").status_code == 200
        assert not demo.state.pipeline.memory.list_sessions(prefix)


@pytest.mark.parametrize("endpoint", ["/api/ask", "/api/ask/stream"])
def test_guest_logout_during_query_removes_late_turn(demo, monkeypatch, endpoint):
    with TestClient(demo) as client:
        guest_id = client.post("/api/auth/guest").json()["user"]["id"]
        token = client.cookies.get(auth.COOKIE_NAME)
        pipeline = demo.state.guest_pipeline
        original_ask = pipeline.ask

        def finish_after_logout(*args):
            demo.state.auth.delete_session(token)
            return original_ask(*args)

        monkeypatch.setattr(pipeline, "ask", finish_after_logout)
        assert client.post(endpoint, json=QUESTION).status_code == 200
        assert not pipeline.memory.list_sessions(f"u{guest_id}:")


def test_disabling_demo_revokes_existing_cookies(demo, settings):
    with TestClient(demo) as client:
        client.post("/api/auth/guest")
        client.post("/api/ask", json=QUESTION)
        settings.guest_enabled = False
        assert client.get("/api/sessions").status_code == 401
        create_app(settings)
        settings.guest_enabled = True
        assert client.get("/api/auth/me").status_code == 401


def test_guest_login_and_ask_are_rate_limited_by_ip(demo, settings):
    settings.login_rate_limit_per_min = 2
    settings.ask_rate_limit_per_min = 1
    with TestClient(demo) as client:
        assert client.post("/api/auth/guest").status_code == 200
        assert client.post("/api/ask", json=QUESTION).status_code == 200
        assert client.post("/api/auth/guest").status_code == 200
        assert client.post("/api/ask/stream", json=QUESTION).status_code == 429
        assert client.post("/api/auth/guest").status_code == 429
