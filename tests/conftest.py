import os

os.environ.setdefault("ASKDATA_SKIP_DEFAULT_APP", "1")

import shutil

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "admin-test-123"


@pytest.fixture()
def settings(tmp_path):
    metrics = tmp_path / "metrics.yml"
    shutil.copy(Settings().metrics_path, metrics)
    return Settings(
        llm_mode="mock",
        app_db_path=tmp_path / "app.db",
        session_db_path=tmp_path / "sessions.db",
        backup_dir=tmp_path / "backups",
        metrics_path=metrics,
        admin_username="admin",
        admin_password=ADMIN_PASSWORD,
        ask_rate_limit_per_min=100,
        login_rate_limit_per_min=100,
    )


@pytest.fixture()
def app(settings):
    return create_app(settings)


@pytest.fixture()
def anon(app):
    with TestClient(app) as client:
        yield client


@pytest.fixture()
def admin(app):
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        )
        assert response.status_code == 200
        yield client
