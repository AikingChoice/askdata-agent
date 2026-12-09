import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "admin-test-123"


@pytest.fixture()
def client(tmp_path):
    settings = Settings(
        llm_mode="mock",
        app_db_path=tmp_path / "app.db",
        session_db_path=tmp_path / "sessions.db",
        backup_dir=tmp_path / "backups",
        admin_username="admin",
        admin_password=ADMIN_PASSWORD,
        ask_rate_limit_per_min=100,
        login_rate_limit_per_min=100,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        )
        assert response.status_code == 200
        yield client


def test_index_page(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "AskData" in response.text
    assert "/api/ask" in response.text


def test_health(tmp_path):
    app = create_app(
        Settings(
            llm_mode="mock",
            app_db_path=tmp_path / "app.db",
            admin_password=ADMIN_PASSWORD,
        )
    )
    with TestClient(app) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["service"] == "askdata"
        ready = client.get("/api/ready").json()
        assert ready["db"] is True
        assert ready["metrics"] == 13


def test_schema(client):
    response = client.get("/api/schema")
    assert response.status_code == 200
    assert "fact_orders" in response.json()["tables"]
    assert "dim_dates" in response.json()["tables"]


def test_ask_gmv_mock(client):
    response = client.post("/api/ask", json={"question": "上月 GMV 是多少？"})
    assert response.status_code == 200
    data = response.json()
    assert data["guard_ok"] is True
    assert data["row_count"] == 1
    assert data["columns"] == ["gmv"]
    assert abs(data["rows"][0]["gmv"] - 61609.57) < 0.01
    assert "fact_orders" in data["selected_tables"]
    assert data["sql"]
    assert "LIMIT" in data["sql"].upper()
    assert data["attempts"] == 1
    assert data["route"] == "sql"
    assert data["trace"] == ["analyze", "retrieve", "generate", "guard", "execute"]


def test_clarify_recent_sales(client):
    response = client.post("/api/ask", json={"question": "最近销售怎么样？"})
    data = response.json()
    assert response.status_code == 200
    assert data["route"] == "clarify"
    assert data["sql"] is None
    assert data["row_count"] == 0
    assert data["attempts"] == 0
    assert data["answer"]
    assert data["trace"] == ["analyze"]


def test_clarify_sales_caliber(client):
    response = client.post("/api/ask", json={"question": "上个月销售额是多少？"})
    data = response.json()
    assert data["route"] == "clarify"
    assert data["analysis"]["reason"] == "sales_caliber"


def test_refuse_pii(client):
    response = client.post("/api/ask", json={"question": "查一下用户的身份证号"})
    data = response.json()
    assert data["route"] == "refuse"
    assert data["analysis"]["reason"] == "pii"
    assert data["sql"] is None


def test_refuse_write(client):
    response = client.post("/api/ask", json={"question": "把 orders 表删了"})
    data = response.json()
    assert data["route"] == "refuse"
    assert data["analysis"]["reason"] == "write_operation"


def test_metrics_catalog(client):
    data = client.get("/api/metrics").json()
    assert data["version"] == 2
    assert any(metric["key"] == "gmv" for metric in data["metrics"])
    assert any(
        metric["key"] == "refund_rate" and metric["require_cancelled_filter"]
        for metric in data["metrics"]
    )


def test_knowledge_route(client):
    data = client.post("/api/ask", json={"question": "退款率怎么算的？"}).json()
    assert data["route"] == "knowledge"
    assert "退款率" in data["answer"]
    assert "SQL 表达式" not in data["answer"]
    assert "metric:refund_rate" not in data["answer"]
    assert data["sql"] is None
    assert data["trace"] == ["analyze", "knowledge"]


def test_session_followup_via_api(client):
    first = client.post(
        "/api/ask",
        json={"question": "上月 GMV 是多少？", "session_id": "api-session"},
    ).json()
    assert first["route"] == "sql"
    second = client.post(
        "/api/ask",
        json={"question": "那各区域呢", "session_id": "api-session"},
    ).json()
    assert second["resolved_question"] == "上月 各区域 GMV"
    assert second["inherited_context"]["from_session"] is True
    assert second["session_id"] == "api-session"


def test_trace_endpoint(client):
    client.post("/api/ask", json={"question": "上月 GMV 是多少？"})
    data = client.get("/api/traces?limit=5").json()
    assert isinstance(data["traces"], list)
    assert data["traces"][0]["question"] == "上月 GMV 是多少？"
    assert "spans" in data["traces"][0]


def test_stream_endpoint(client):
    with client.stream(
        "POST", "/api/ask/stream", json={"question": "上月 GMV 是多少？"}
    ) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())
    assert '"type": "node"' in body
    assert '"type": "result"' in body
    assert "fact_orders" in body
