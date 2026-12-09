def test_semantic_get_returns_content(admin):
    data = admin.get("/api/admin/semantic").json()
    assert "gmv" in data["content"]
    assert data["errors"] == []
    assert data["metrics"] == 13


def test_semantic_rejects_invalid_yaml(admin, settings):
    before = settings.metrics_path.read_text(encoding="utf-8")
    response = admin.put(
        "/api/admin/semantic", json={"content": "version: [oops"}
    )
    assert response.status_code == 400
    assert settings.metrics_path.read_text(encoding="utf-8") == before


def test_semantic_rejects_unknown_caliber_rule(admin):
    content = admin.get("/api/admin/semantic").json()["content"]
    broken = content.replace("caliber_rules:\n", "caliber_rules:\n  ghost_metric:\n    require_tables: [fact_orders]\n", 1)
    response = admin.put("/api/admin/semantic", json={"content": broken})
    assert response.status_code == 400
    assert "ghost_metric" in response.json()["detail"]


def test_semantic_update_hot_reloads_and_backs_up(admin, settings):
    content = admin.get("/api/admin/semantic").json()["content"]
    updated = content.replace("label: GMV", "label: GMV 总额", 1)
    response = admin.put("/api/admin/semantic", json={"content": updated})
    assert response.status_code == 200
    assert response.json()["backup"]
    assert settings.backup_dir.exists()
    assert list(settings.backup_dir.glob("metrics-*.yml"))
    catalog = admin.get("/api/metrics").json()
    gmv = next(metric for metric in catalog["metrics"] if metric["key"] == "gmv")
    assert gmv["label"] == "GMV 总额"


def test_semantic_update_is_audited(admin):
    content = admin.get("/api/admin/semantic").json()["content"]
    admin.put("/api/admin/semantic", json={"content": content})
    items = admin.get("/api/admin/audit?action=semantic_update").json()["items"]
    assert items and items[0]["user"] == "admin"
