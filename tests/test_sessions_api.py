from fastapi.testclient import TestClient

ADMIN_PASSWORD = "admin-test-123"


def make_user(admin, username, role):
    response = admin.post(
        "/api/admin/users",
        json={"username": username, "password": f"{username}-pass-1", "role": role},
    )
    assert response.status_code == 200
    client = TestClient(admin.app)
    login = client.post(
        "/api/auth/login", json={"username": username, "password": f"{username}-pass-1"}
    )
    assert login.status_code == 200
    return client


def test_sessions_list_and_detail(admin):
    admin.post(
        "/api/ask",
        json={"question": "上月 GMV 是多少？", "session_id": "hist-1"},
    )
    admin.post(
        "/api/ask",
        json={"question": "那各区域呢", "session_id": "hist-1"},
    )
    listing = admin.get("/api/sessions").json()["sessions"]
    item = next(session for session in listing if session["id"] == "hist-1")
    assert item["turns"] == 2
    assert item["title"] == "上月 GMV 是多少？"
    assert item["last_question"] == "那各区域呢"

    detail = admin.get("/api/sessions/hist-1").json()["turns"]
    assert len(detail) == 2
    assert detail[0]["question"] == "上月 GMV 是多少？"
    assert detail[0]["rows"]
    assert detail[0]["column_meta"]


def test_sessions_are_scoped_per_user(admin):
    admin.post(
        "/api/ask", json={"question": "上月 GMV 是多少？", "session_id": "shared-id"}
    )
    viewer = make_user(admin, "viewer_hist", "viewer")
    assert viewer.get("/api/sessions").json()["sessions"] == []
    viewer.post(
        "/api/ask", json={"question": "上月 GMV 是多少？", "session_id": "shared-id"}
    )
    viewer_sessions = viewer.get("/api/sessions").json()["sessions"]
    assert len(viewer_sessions) == 1
    admin_sessions = admin.get("/api/sessions").json()["sessions"]
    assert len(admin_sessions) == 1


def test_history_is_redacted_for_viewer(admin):
    viewer = make_user(admin, "viewer_hist2", "viewer")
    viewer.post(
        "/api/ask", json={"question": "上月 GMV 是多少？", "session_id": "v-hist"}
    )
    turns = viewer.get("/api/sessions/v-hist").json()["turns"]
    assert turns[0]["sql"] is None
    assert not turns[0].get("spans")


def test_delete_session(admin):
    admin.post(
        "/api/ask", json={"question": "上月 GMV 是多少？", "session_id": "to-delete"}
    )
    assert admin.delete("/api/sessions/to-delete").status_code == 200
    assert admin.get("/api/sessions").json()["sessions"] == []


def test_page_routes(anon):
    assert anon.get("/login").status_code == 200
    assert anon.get("/admin").status_code == 200
