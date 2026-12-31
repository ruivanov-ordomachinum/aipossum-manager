from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from dgx_cp.app import create_app
from dgx_cp.config import Settings

ADMIN_PW = "admin-password-123"


@pytest.fixture
def settings(tmp_path):
    # status_period_s=3600: фоновый StatusMonitor не переводит в offline узлы тестов (last_seen_ms из 1970-го)
    return Settings(data_dir=tmp_path / "data", cookie_secure=False, prometheus_url=None, litellm_url=None,
                    grpc_listen="127.0.0.1:0", status_period_s=3600, ui_dir=tmp_path / "no-ui",
                    metrics_listen="", backups=False)


@pytest.fixture
def app(settings):
    app = create_app(settings)
    app.state.auth.create_user("admin", ADMIN_PW, "admin")
    return app


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def login(client, username="admin", password=ADMIN_PW):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def admin(client):
    """Клиент с cookie администратора."""
    login(client)
    return client
