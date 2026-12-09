from dataclasses import replace

from fastapi.testclient import TestClient

from app.main import create_app

ADMIN_PASSWORD = "admin-test-123"


def test_ask_rate_limit(settings):
    limited = replace(settings, ask_rate_limit_per_min=1)
    app = create_app(limited)
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        )
        assert login.status_code == 200
        assert (
            client.post("/api/ask", json={"question": "上月 GMV 是多少？"}).status_code
            == 200
        )
        assert (
            client.post("/api/ask", json={"question": "上月 GMV 是多少？"}).status_code
            == 429
        )


def test_security_headers_and_request_id(anon):
    response = anon.get("/api/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-request-id"]


def test_body_size_limit(settings):
    limited = replace(settings, max_body_bytes=200)
    app = create_app(limited)
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "x" * 500},
        )
        assert response.status_code == 413


def test_metrics_endpoint_local_only(app):
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = client.get("/metrics")
    assert response.status_code == 200
    assert "askdata_http_requests_total" in response.text
