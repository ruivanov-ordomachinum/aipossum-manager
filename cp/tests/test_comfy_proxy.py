"""Прокси ComfyUI на своём порту: вход по cookie дашборда (operator+), ключи агентов с allowlist, WebSocket."""

from __future__ import annotations

import asyncio
import re
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from dgx_cp.comfy_proxy import comfy_listen, create_comfy_app
from dgx_cp.db import now_ms, tx

from .conftest import login


async def _index(_: Request):
    return HTMLResponse("<title>ComfyUI</title>")


async def _echo(request: Request):
    return JSONResponse({"method": request.method, "raw": request.scope["raw_path"].decode(),
                         "query": request.url.query, "body": (await request.body()).decode(),
                         "headers": {k: v for k, v in request.headers.items()}})


async def _ws(ws):
    await ws.accept()
    await ws.send_text("hello")
    await ws.send_text("echo:" + await ws.receive_text())
    await ws.send_bytes(b"\x01\x02preview")
    await ws.close()


@pytest.fixture(scope="module")
def fake_comfy():
    """Поддельный ComfyUI на 127.0.0.1:<порт> (uvicorn в отдельном потоке)."""
    up = Starlette(routes=[Route("/", _index), WebSocketRoute("/ws", _ws), WebSocketRoute("/api/ws", _ws),
                           Route("/{p:path}", _echo, methods=["GET", "POST", "DELETE"])])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(up, lifespan="off", log_config=None, access_log=False))
    th = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    th.start()
    while not server.started:
        time.sleep(0.02)
    yield sock.getsockname()[1]
    server.should_exit = True
    th.join(timeout=5)


def _model(app, port, name="comfy", status="serving"):
    con = app.state.db
    with tx(con):
        con.execute("INSERT OR IGNORE INTO environment (id, key, engine, version) VALUES ('e-comfy',"
                    " 'comfyui:0.9.2-gb10.1', 'comfyui', '0.9.2-gb10.1')")
        con.execute("INSERT INTO model (id, name, status, task, env_key, port, created_at_ms, updated_at_ms)"
                    " VALUES (?,?,?,?,?,?,?,?)", (name, name, status, "chat_completions", "comfyui:0.9.2-gb10.1",
                                                    port, now_ms(), now_ms()))


@pytest.fixture
def proxy(app, admin, fake_comfy):
    _model(app, fake_comfy)
    with TestClient(create_comfy_app(app)) as c:
        yield c


def test_login_required_and_roles(app, admin, proxy):
    r = proxy.get("/comfy/", headers={"accept": "text/html"})
    assert r.status_code == 401 and "Sign in to AIPossum Manager" in r.text
    assert proxy.get("/comfy/prompt").status_code == 401
    app.state.auth.create_user("viewer", "viewer-password-1", "viewer")
    v = TestClient(app)                                                   # без lifespan: тот же CP, что у admin
    login(v, "viewer", "viewer-password-1")
    proxy.cookies.set("dgx_session", v.cookies["dgx_session"])
    assert proxy.get("/comfy/").status_code == 403                        # viewer — не оператор
    proxy.cookies.set("dgx_session", admin.cookies["dgx_session"])
    assert proxy.get("/comfy/").text == "<title>ComfyUI</title>"
    assert proxy.get("/comfy", follow_redirects=False).headers["location"] == "/comfy/"
    assert "comfy" in proxy.get("/").text                                  # список экземпляров


def test_headers_path_and_csrf(admin, proxy):
    proxy.cookies.set("dgx_session", admin.cookies["dgx_session"])
    r = proxy.get("/comfy/api/userdata/workflows%2Fa%20b.json?full_info=true").json()
    assert r["raw"] == "/api/userdata/workflows%2Fa%20b.json" and r["query"] == "full_info=true"
    assert not {"cookie", "authorization", "origin"} & set(r["headers"])  # секреты и Origin в ComfyUI не уходят
    ok = {"origin": "http://testserver"}
    assert proxy.post("/comfy/prompt", json={"prompt": {}}, headers=ok).json()["body"] == '{"prompt":{}}'
    assert proxy.post("/comfy/prompt", json={}, headers={"origin": "http://192.168.1.10:4000"}).status_code == 403
    assert proxy.post("/comfy/prompt", json={}).status_code == 403          # POST с cookie без Origin


def test_agent_keys(app, admin, proxy):
    r = admin.post("/api/v1/access-keys", json={"name": "batch agent", "expires_days": 30})
    assert r.status_code == 201, r.text
    k = r.json()
    assert k["key"].startswith("dgxk_") and "key_sha256" not in k
    listed = admin.get("/api/v1/access-keys").json()
    assert [x["name"] for x in listed] == ["batch agent"] and "key" not in listed[0] and "key_sha256" not in listed[0]
    h = {"authorization": f"Bearer {k['key']}"}
    assert proxy.post("/comfy/api/prompt", json={"prompt": {}}, headers=h).status_code == 200
    assert proxy.get("/comfy/history/abc-1", headers=h).status_code == 200
    assert proxy.get("/comfy/view?filename=x.png&type=output", headers=h).status_code == 200
    assert proxy.post("/comfy/upload/image", files={"image": ("a.png", b"png")}, headers=h).status_code == 200
    assert proxy.get("/comfy/", headers=h).status_code == 403                 # страница UI — не для ключа
    assert proxy.post("/comfy/api/settings/x", json={}, headers=h).status_code == 403
    assert proxy.post("/comfy/userdata/workflows%2Fx.json", content=b"{}", headers=h).status_code == 403
    assert proxy.get("/comfy/manager/queue/start", headers=h).status_code == 403
    assert proxy.get("/", headers=h).status_code == 403
    assert proxy.get("/comfy/prompt", headers={"authorization": "Bearer dgxk_nope"}).status_code == 401
    assert admin.delete(f"/api/v1/access-keys/{k['id']}").status_code == 204
    assert proxy.get("/comfy/prompt", headers=h).status_code == 401           # отозван
    assert admin.get("/api/v1/access-keys").json() == []


def test_expired_key_and_disabled_owner(app, admin, proxy):
    app.state.auth.create_user("op", "operator-password1", "operator")
    o = TestClient(app)
    if True:
        login(o, "op", "operator-password1")
        key = o.post("/api/v1/access-keys", json={"name": "op-key"}).json()["key"]
        assert admin.get("/api/v1/access-keys").json()[0]["owner"] == "op"   # админ видит все ключи
        h = {"authorization": f"Bearer {key}"}
        assert proxy.get("/comfy/prompt", headers=h).status_code == 200
        uid = app.state.db.execute("SELECT id FROM app_user WHERE username='op'").fetchone()["id"]
        admin.patch(f"/api/v1/users/{uid}", json={"disabled": True})
        assert proxy.get("/comfy/prompt", headers=h).status_code == 401      # владелец отключён
        admin.patch(f"/api/v1/users/{uid}", json={"disabled": False})
        with tx(app.state.db):
            app.state.db.execute("UPDATE access_key SET expires_at_ms=1")
        assert proxy.get("/comfy/prompt", headers=h).status_code == 401      # истёк


def test_pages_speak_the_users_language(app, admin, proxy):
    """Страницы прокси живут вне дашборда: язык — из настроек пользователя, до входа — из браузера, иначе английский."""
    from dgx_cp import comfy_texts

    html = {"accept": "text/html"}
    assert "anmelden" in proxy.get("/comfy/", headers={**html, "accept-language": "de-AT,de;q=0.9,en;q=0.5"}).text
    assert "Войти" in proxy.get("/comfy/", headers={**html, "accept-language": "ru"}).text
    assert "Sign in" in proxy.get("/comfy/", headers={**html, "accept-language": "tlh;q=x,,"}).text
    admin.patch("/api/v1/auth/me/prefs", json={"lang": "fr"})
    proxy.cookies.set("dgx_session", admin.cookies["dgx_session"])
    assert "introuvable" in proxy.get("/nope/", headers={"accept-language": "de"}).text
    holes = {k: sorted(re.findall(r"{\w+}", v["en"])) for k, v in comfy_texts.TEXTS.items()}
    for key, by_lang in comfy_texts.TEXTS.items():
        assert set(by_lang) == set(comfy_texts.LANGS), key
        for lang, text in by_lang.items():
            assert sorted(re.findall(r"{\w+}", text)) == holes[key], (key, lang)


def test_not_serving(app, admin, proxy):
    _model(app, 1, name="comfy-off", status="stopped")
    proxy.cookies.set("dgx_session", admin.cookies["dgx_session"])
    r = proxy.get("/comfy-off/")
    assert r.status_code == 503 and "is not running" in r.text
    assert proxy.get("/nope/").status_code == 404
    _model(app, 1, name="comfy-dead")                                        # «работает», но порт не отвечает
    assert proxy.get("/comfy-dead/").status_code == 502


def _leave(ws):
    """Клиент уходит и ждёт, пока прокси закроет обе стороны: иначе TestClient отменяет его посреди закрытия (гонка)."""
    ws.close()
    assert ws.receive()["type"] == "websocket.close"


def test_websocket(admin, proxy):
    with pytest.raises(WebSocketDisconnect):
        with proxy.websocket_connect("/comfy/ws?clientId=1") as ws:          # без входа
            ws.receive_text()
    proxy.cookies.set("dgx_session", admin.cookies["dgx_session"])
    with pytest.raises(WebSocketDisconnect):
        with proxy.websocket_connect("/comfy/ws", headers={"origin": "http://evil.example"}) as ws:
            ws.receive_text()
    with proxy.websocket_connect("/comfy/ws?clientId=1", headers={"origin": "http://testserver"}) as ws:
        assert ws.receive_text() == "hello"
        ws.send_text("hi")
        assert ws.receive_text() == "echo:hi"
        assert ws.receive_bytes() == b"\x01\x02preview"
        _leave(ws)
    proxy.cookies.clear()
    key = admin.post("/api/v1/access-keys", json={"name": "ws"}).json()["key"]
    with proxy.websocket_connect("/comfy/api/ws", headers={"authorization": f"Bearer {key}"}) as ws:
        assert ws.receive_text() == "hello"
        _leave(ws)


def test_listen_default(monkeypatch):
    monkeypatch.delenv("DGX_COMFY_LISTEN", raising=False)
    monkeypatch.delenv("DGX_CP_TLS_LISTEN", raising=False)
    assert comfy_listen() is None
    monkeypatch.setenv("DGX_CP_TLS_LISTEN", "0.0.0.0:8443")
    assert comfy_listen() == "0.0.0.0:8444"
    monkeypatch.setenv("DGX_COMFY_LISTEN", "off")
    assert comfy_listen() is None
    monkeypatch.setenv("DGX_COMFY_LISTEN", "10.10.10.1:9444")
    assert comfy_listen() == "10.10.10.1:9444"
