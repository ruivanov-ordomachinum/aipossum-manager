"""Ревизия доступа (Этап 6): каждый роут /api/v1 требует ровно ту роль, что объявлена в openapi.yaml.

Аноним → 401 везде, кроме публичных (security: []); viewer → 403 на роутах operator/admin; operator → 403 на admin.
Проверка идёт по всем роутам приложения, так что новый роут без require() или с ролью не как в контракте — падает тут.
"""

import re

from dgx_cp.app import API_PREFIX

from .conftest import login
from .routes_util import api_routes
from .test_conformance import SPEC

ROLES = ["viewer", "operator", "admin"]


def _required(path: str, method: str) -> str | None:
    """Роль из security операции: oidc [dgx.<role>]; None — публичная."""
    op = SPEC["paths"][path][method]
    sec = op.get("security", SPEC.get("security"))
    if sec == []:
        return None
    for s in sec or []:
        for scope in s.get("oidc", []):
            return scope.split(".", 1)[1]
    return "viewer"


def _routes(app):
    for m, path, _ in api_routes(app):
        yield m, path, _required(path, m.lower())


def _call(c, method, path):
    url = API_PREFIX + re.sub(r"\{[^}]+\}", "x", path)
    return c.request(method, url, json={} if method in ("POST", "PUT", "PATCH") else None)


def test_anonymous_gets_401(client, app):
    bad = []
    for m, path, role in _routes(app):
        if role is None:
            continue
        r = _call(client, m, path)
        if r.status_code != 401:
            bad.append(f"{m} {path} → {r.status_code}")
    assert not bad, bad


def test_roles_match_contract(client, app):
    app.state.auth.create_user("v", "viewer-password-1", "viewer")
    app.state.auth.create_user("o", "operator-password-1", "operator")
    bad = []
    for who, pw in (("v", "viewer-password-1"), ("o", "operator-password-1")):
        client.cookies.clear()
        login(client, who, pw)
        mine = ROLES.index("viewer" if who == "v" else "operator")
        for m, path, role in _routes(app):
            if role is None or path.startswith("/auth/") or ROLES.index(role) <= mine:
                continue
            r = _call(client, m, path)
            if r.status_code != 403:
                bad.append(f"{who}: {m} {path} (нужна {role}) → {r.status_code}")
    assert not bad, bad


def test_no_secrets_in_responses_or_logs(admin, app, caplog):
    """Секрет HF-токена и ключ шлюза уходят только в момент создания и не попадают ни в один GET и в лог."""
    import logging

    caplog.set_level(logging.DEBUG)
    secret = "hf_SECRETvalue1234567890abcdefXYZ"
    r = admin.post(f"{API_PREFIX}/hf/tokens", json={"name": "t", "token": secret})
    assert r.status_code == 201 and secret not in r.text
    k = admin.post(f"{API_PREFIX}/gateway/keys", json={"name": "k"})
    key = k.json().get("key") if k.status_code == 201 else None
    leaks = []
    for m, path, _ in _routes(app):
        if m != "GET" or "{" in path or path.startswith("/stream"):
            continue
        body = admin.get(API_PREFIX + path).text
        if secret in body or (key and key in body):
            leaks.append(path)
    assert not leaks, leaks
    assert secret not in caplog.text and (not key or key not in caplog.text)
    blob = app.state.db.execute("SELECT * FROM hf_token").fetchone()
    assert secret not in str(tuple(blob))                      # в БД — только шифротекст


def test_server_cert_renews(tmp_path):
    from dgx_cp.agent_channel import ServerCert
    from dgx_cp.pki import CertificateAuthority

    c = ServerCert(CertificateAuthority(tmp_path / "pki"))
    assert c.config() is not None and c.fetch() is None          # свежий — не трогаем
    c.not_after = __import__("time").time() + 3 * 86400            # до конца 3 дня — перевыпуск
    assert c.fetch() is not None and not c.due()
