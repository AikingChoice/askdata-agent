from app.audit import AuditStore


def test_ask_is_audited(admin):
    response = admin.post(
        "/api/ask", json={"question": "上月 GMV 是多少？", "session_id": "s1"}
    )
    assert response.status_code == 200
    data = admin.get("/api/admin/audit?action=ask").json()
    assert data["total"] >= 1
    item = data["items"][0]
    assert item["user"] == "admin"
    assert item["role"] == "admin"
    assert item["route"] == "sql"
    assert "fact_orders" in item["sql"]
    assert item["row_count"] == 1
    assert item["latency_ms"] >= 0
    assert "request_id" in item["detail"]


def test_audit_csv_export(admin):
    admin.post("/api/ask", json={"question": "各渠道退款率"})
    response = admin.get("/api/admin/audit.csv")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    text = response.text
    assert "question" in text.splitlines()[0]
    assert "各渠道退款率" in text


def test_login_events_are_audited(admin):
    items = admin.get("/api/admin/audit?action=login").json()["items"]
    assert items and items[0]["user"] == "admin"


def test_audit_purge_respects_retention(tmp_path):
    store = AuditStore(tmp_path / "audit.db", retention_days=0)
    store.record(user="u", role="viewer", action="ask", question="q")
    assert store.count() == 1
    assert store.purge() == 1
    assert store.count() == 0
