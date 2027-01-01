"""Адрес клиента и страница запроса: ограничитель входа не обходится заголовком, чужой origin не шлёт команды."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from dgx_cp.app import create_app
from dgx_cp.cli import main

BAD = {"username": "admin", "password": "bad-password-1"}
HOST = "https://spark:8443"


def _fails(c, headers):
    return [c.post("/api/v1/auth/login", json=BAD, headers=h).status_code for h in headers]


@pytest.mark.parametrize("header", ["X-Real-IP", "X-Forwarded-For", "Forwarded"])
def test_login_limit_ignores_client_headers(app, header):
    c = TestClient(app)
    assert _fails(c, [{header: f"9.9.9.{i}"} for i in range(6)]) == [401] * 5 + [429]


def test_trusted_proxy_gives_client_address(settings):
    app = create_app(dataclasses.replace(settings, trusted_proxies="10.0.0.5, 10.1.0.0/16"))
    app.state.auth.create_user("admin", "admin-password-123", "admin")
    for proxy in ("10.0.0.5", "10.1.2.3"):              # за прокси — разные клиенты, счётчики раздельные
        c = TestClient(app, client=(proxy, 1))
        assert _fails(c, [{"X-Forwarded-For": f"{proxy}9"[-9:] + f".{i}"} for i in range(6)]) == [401] * 6
    c = TestClient(app, client=("10.0.0.6", 1))         # не прокси — заголовок не читается
    assert _fails(c, [{"X-Forwarded-For": f"9.9.9.{i}"} for i in range(6)]) == [401] * 5 + [429]


def _post(app, admin, headers):
    c = TestClient(app, base_url=HOST)
    c.cookies.set("dgx_session", admin.cookies["dgx_session"])
    return c.post("/api/v1/access-keys", json={"name": "k"}, headers=headers).status_code


def test_foreign_origin_rejected(app, admin):
    assert _post(app, admin, {"Origin": HOST}) == 201
    assert _post(app, admin, {}) == 201                                          # curl, скрипты
    assert _post(app, admin, {"Origin": HOST, "Sec-Fetch-Site": "same-origin"}) == 201
    for h in ({"Origin": "https://spark:8444"}, {"Origin": "null"}, {"Origin": "https://evil.example"},
              {"Origin": "https://spark:8444", "Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"}):
        assert _post(app, admin, h) == 403, h


def test_origin_guard_covers_bodyless_and_spares_bearer_and_get(app, admin):
    c = TestClient(app, base_url=HOST)
    evil = {"Origin": "https://spark:8444"}
    tok = app.state.auth.local_admin_token()
    assert c.post("/api/v1/weights/scan", headers={**evil, "Authorization": f"Bearer {tok}"}).status_code == 409
    c.cookies.set("dgx_session", admin.cookies["dgx_session"])
    assert c.post("/api/v1/weights/scan", headers=evil).status_code == 403
    assert c.get("/api/v1/nodes", headers=evil).status_code == 200


def test_admin_token_after_password_change(app, admin, settings, monkeypatch, capsys):
    """Скрипты узла не зависят от admin.pw: пароль сменён — токен всё равно выдаётся."""
    monkeypatch.setenv("DGX_DATA_DIR", str(settings.data_dir))
    uid = admin.get("/api/v1/auth/me").json()["id"]
    assert admin.patch(f"/api/v1/users/{uid}", json={"password": "another-password-1"}).status_code == 200
    capsys.readouterr()
    assert main(["admin-token"]) == 0
    tok = capsys.readouterr().out.strip()
    r = TestClient(app).get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json()["username"] == "admin"


def test_admin_token_needs_install(tmp_path, monkeypatch):
    monkeypatch.setenv("DGX_DATA_DIR", str(tmp_path / "none"))
    assert main(["admin-token"]) == 1 and not (tmp_path / "none").exists()


def test_create_admin_if_missing(tmp_path, monkeypatch, capsys):
    import io
    monkeypatch.setenv("DGX_DATA_DIR", str(tmp_path / "d"))
    args = ["create-admin", "--if-missing", "--password-stdin"]
    monkeypatch.setattr("sys.stdin", io.StringIO("first-password-123\n"))
    assert main(args) == 0 and "created" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(""))          # пароль не читается
    assert main(args) == 0 and "already exists" in capsys.readouterr().out
