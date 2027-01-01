"""Gateway: публикация, рендер конфига LiteLLM, reconcile контейнера (docker подменён)."""

import json
import subprocess

import pytest

from dgx_cp.gateway import CONTAINER, LABEL, Gateway, GatewayConfig, render_config

from .test_models import _create


def _serve(app, mid, port=18000):
    con = app.state.db
    con.execute("UPDATE model SET status='serving', port=? WHERE id=?", (port, mid))


def test_publish_and_render(admin, app):
    m = _create(admin).json()
    r = admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith"})
    assert r.status_code == 201, r.text
    assert r.json()["published"] is True
    assert [g["name"] for g in admin.get("/api/v1/gateway/models").json()] == ["ornith"]
    con = app.state.db
    assert json.loads(render_config(con))["model_list"] == []          # не запущена — в шлюзе нет
    _serve(app, m["id"])
    cfg = json.loads(render_config(con))
    names = [e["model_name"] for e in cfg["model_list"]]
    assert names == ["ornith", "ornith-1.5"]                            # slug + alias модели (RT-28)
    p = cfg["model_list"][1]["litellm_params"]
    assert p["model"] == "openai/ornith-1-5" and p["api_base"] == "http://127.0.0.1:18000/v1"
    assert cfg["general_settings"]["master_key"] == "os.environ/LITELLM_MASTER_KEY"
    assert cfg["litellm_settings"]["drop_params"] is True


def test_publish_conflict_and_unpublish(admin):
    a = _create(admin).json()
    b = _create(admin, name="other", aliases=["ornith-1.5"]).json()
    assert admin.post("/api/v1/gateway/models", json={"model_id": a["id"], "name": "ornith"}).status_code == 201
    r = admin.post("/api/v1/gateway/models", json={"model_id": b["id"], "name": "other"})
    assert r.status_code == 409 and r.json()["error"]["details"]["names"] == ["ornith-1.5"]
    assert admin.post("/api/v1/gateway/models", json={"model_id": b["id"], "name": "Bad.Name"}).status_code in (400, 422)
    assert admin.delete("/api/v1/gateway/models/ornith").status_code == 204
    assert admin.delete("/api/v1/gateway/models/ornith").status_code == 404
    assert admin.post("/api/v1/gateway/models", json={"model_id": b["id"], "name": "other"}).status_code == 201


def test_aliases_live_and_unique(admin, app):
    a = _create(admin).json()
    b = _create(admin, name="other", aliases=[]).json()
    assert admin.post("/api/v1/gateway/models", json={"model_id": a["id"], "name": "ornith"}).status_code == 201
    _serve(app, b["id"], 18001)                                          # запущена — псевдонимы меняются и так
    r = admin.patch(f"/api/v1/models/{b['id']}", json={"aliases": ["ornith-1.5"]})
    assert r.status_code == 409 and r.json()["error"]["details"]["names"] == ["ornith-1.5"]
    r = admin.patch(f"/api/v1/models/{b['id']}", json={"aliases": ["other-2"]})
    assert r.status_code == 200 and r.json()["aliases"] == ["other-2"] and r.json()["status"] == "serving"
    assert admin.patch(f"/api/v1/models/{b['id']}", json={"context_length": 10}).status_code == 409


class FakeDocker:
    def __init__(self):
        self.calls, self.container = [], None

    def __call__(self, args):
        self.calls.append(args[0])
        ok = subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "inspect":
            if not self.container:
                return subprocess.CompletedProcess(args, 1, "", "No such object")
            return subprocess.CompletedProcess(args, 0, json.dumps([self.container]), "")
        if args[0] == "run":
            label = args[args.index("--label") + 1].split("=", 1)[1]
            self.container = {"Config": {"Labels": {LABEL: label}}, "State": {"Running": True}}
        if args[0] == "rm":
            self.container = None
        return ok


def test_reconcile(admin, app, tmp_path):
    con = app.state.db
    cfg = GatewayConfig(image="litellm:test", host="127.0.0.1", port=14000, dir=tmp_path / "gw")
    d = FakeDocker()
    gw = Gateway(con, cfg, runner=d)
    assert gw.plan() == "blocked" and gw.tick() == "blocked" and "LITELLM_MASTER_KEY" in gw.last_error and d.calls == []
    cfg.env_file.write_text("LITELLM_MASTER_KEY=x\n")
    assert gw.plan() == "run" and gw.tick() == "run"
    assert gw.plan() == "none" and gw.tick() == "none"
    m = _create(admin).json()
    admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith"})
    _serve(app, m["id"])
    assert gw.plan() == "restart" and gw.tick() == "restart"            # конфиг изменился
    assert "ornith-1.5" in cfg.config_file.read_text()
    # образ LiteLLM не от root: в контейнер монтируется только gateway-etc (0755, файлы 0644), секреты — нет
    assert f"{cfg.etc_dir}:/etc/dgx-gateway:ro" in cfg.run_args() and f"{cfg.dir}:" not in " ".join(cfg.run_args())
    assert (cfg.etc_dir.stat().st_mode & 0o777) == 0o755 and (cfg.dir.stat().st_mode & 0o777) == 0o700
    assert {p.name: p.stat().st_mode & 0o777 for p in cfg.etc_dir.iterdir()} == {"config.yaml": 0o644, "dgx_log.py": 0o644}
    assert "LITELLM_MASTER_KEY=" not in cfg.config_file.read_text()
    d.container["State"]["Running"] = False
    assert gw.tick() == "start"
    gw2 = Gateway(con, GatewayConfig(image="litellm:test", host="127.0.0.1", port=4000, dir=cfg.dir), runner=d)
    assert gw2.plan() == "recreate" and gw2.tick() == "recreate"         # порт сменился (cutover 14000 → 4000)
    assert d.container and d.calls[-2:] == ["rm", "run"]
    assert CONTAINER == "dgx-gateway"
    cfg.env_file.write_text("LITELLM_MASTER_KEY=x\nDATABASE_URL=postgresql://u:p@127.0.0.1:5433/litellm\n")
    assert gw2.tick() == "recreate"                                      # env-file сменился (DATABASE_URL)
    assert gw2.tick() == "none"


class FakeLiteLLM:
    """Admin API LiteLLM в памяти (режим моделей в БД шлюза)."""

    def __init__(self):
        self.models, self.keys, self.n = {}, [], 0

    def __call__(self, port, key):
        self.keys.append(key)
        return self

    def db_models(self):
        return list(self.models.values())

    def add(self, e):
        self.n += 1
        self.models[f"db{self.n}"] = {**e, "model_info": {**e["model_info"], "id": f"db{self.n}", "db_model": True}}

    def delete(self, mid):
        del self.models[mid]


def test_models_in_db(admin, app, tmp_path):
    con = app.state.db
    cfg = GatewayConfig(image="litellm:test", host="127.0.0.1", port=4000, dir=tmp_path / "gw")
    d, api = FakeDocker(), FakeLiteLLM()
    gw = Gateway(con, cfg, runner=d, admin=api)
    cfg.env_file.write_text("LITELLM_MASTER_KEY=k1\n")
    m = _create(admin).json()
    admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith"})
    _serve(app, m["id"])
    assert gw.tick() == "run" and gw.tick() == "none"
    assert len(json.loads(cfg.config_file.read_text())["model_list"]) == 2 and api.keys == []
    con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('gateway_models_in_db', '1')")
    assert gw.tick() == "none" and "DATABASE_URL" in gw.last_error              # без БД шлюза — остаётся конфиг
    cfg.env_file.write_text("LITELLM_MASTER_KEY=k1\nDATABASE_URL=postgresql://x\n")
    assert gw.tick() == "recreate"                                               # env сменился
    c = json.loads(cfg.config_file.read_text())
    assert c["model_list"] == [] and c["general_settings"]["store_model_in_db"] is True
    assert gw.tick() == "sync" and gw.last_error is None and api.keys == ["k1"]
    assert sorted(e["model_name"] for e in api.models.values()) == ["ornith", "ornith-1.5"]
    api.models["ui"] = {"model_name": "manual", "litellm_params": {}, "model_info": {"id": "ui", "db_model": True}}
    assert gw.tick() == "none" and "ui" in api.models                            # чужие записи не трогаем
    n = len(d.calls)
    assert admin.delete("/api/v1/gateway/models/ornith").status_code == 204         # переименование в UI
    assert admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith-gate"}).status_code == 201
    assert gw.tick() == "sync" and d.calls[n:] == ["inspect"]                    # без restart контейнера
    assert sorted(e["model_name"] for e in api.models.values()) == ["manual", "ornith-1.5", "ornith-gate"]
    con.execute("UPDATE model SET status='stopped' WHERE id=?", (m["id"],))
    assert gw.tick() == "sync" and [e["model_name"] for e in api.models.values()] == ["manual"]


def test_sync_no_duplicates_without_marker(admin, app):
    from dgx_cp.gateway import sync_models

    class Lossy(FakeLiteLLM):                       # LiteLLM, теряющий наши поля model_info
        def add(self, e):
            super().add(e)
            self.models[f"db{self.n}"]["model_info"].pop("dgx_managed")

    m = _create(admin).json()
    admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith"})
    _serve(app, m["id"])
    api = Lossy()
    assert sync_models(app.state.db, api) == (2, 0)
    assert sync_models(app.state.db, api) == (0, 0) and len(api.models) == 2


class FakeKeys(FakeLiteLLM):
    """Виртуальные ключи LiteLLM в памяти: token — хеш, key — секрет."""

    def __init__(self):
        super().__init__()
        self.vkeys, self.i = {}, 0

    def list_keys(self):
        return [{k: v for k, v in x.items() if k != "secret"} for x in self.vkeys.values()]

    def generate_key(self, alias, models, metadata):
        self.i += 1
        tok = f"hash{self.i}"
        self.vkeys[tok] = {"token": tok, "key_alias": alias, "key_name": f"sk-...{self.i:04d}", "models": models,
                           "metadata": metadata, "created_at": f"2026-11-09T22:0{self.i}:00Z", "secret": f"sk-secret-{self.i}"}
        return {"key": f"sk-secret-{self.i}", "token_id": tok}

    def update_key(self, token, **f):
        if "duration" in f:
            f = {**f, "expires": "2026-11-09T23:00:00Z"}
            f.pop("duration")
        self.vkeys[token].update(f)

    def delete_key(self, token):
        del self.vkeys[token]


def test_gateway_keys(admin, app, tmp_path, caplog):
    cfg = GatewayConfig(image="litellm:test", host="127.0.0.1", port=4000, dir=tmp_path / "gw")
    api = FakeKeys()
    app.state.gateway = Gateway(app.state.db, cfg, runner=FakeDocker(), admin=api)
    cfg.env_file.write_text("LITELLM_MASTER_KEY=k1\n")
    assert admin.get("/api/v1/gateway/keys").status_code == 503                 # без БД шлюза ключей нет
    cfg.env_file.write_text("LITELLM_MASTER_KEY=k1\nDATABASE_URL=postgresql://x\n")
    m = _create(admin).json()
    admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith"})
    api.generate_key("client-app", [], {})                                       # заведён в UI LiteLLM — тоже виден
    assert admin.post("/api/v1/gateway/keys", json={"name": "ci", "scopes": ["nope"]}).status_code == 400
    assert admin.post("/api/v1/gateway/keys", json={"name": "client-app"}).status_code == 409
    r = admin.post("/api/v1/gateway/keys", json={"name": "ci", "scopes": ["ornith"]})
    assert r.status_code == 201 and r.json()["key"] == "sk-secret-2" and r.json()["scopes"] == ["ornith"]
    keys = admin.get("/api/v1/gateway/keys").json()
    assert [k["name"] for k in keys] == ["ci", "client-app"] and "sk-secret" not in json.dumps(keys)
    assert keys[0]["created_by"] == "admin" and keys[0]["hint"] == "sk-...0002"

    rot = admin.post(f"/api/v1/gateway/keys/{keys[0]['id']}/rotate")
    assert rot.status_code == 200 and rot.json()["key"] == "sk-secret-3" and rot.json()["name"] == "ci"
    keys = {k["name"]: k for k in admin.get("/api/v1/gateway/keys").json()}
    assert keys["ci (старый)"]["expires_at_ms"] and keys["ci"]["scopes"] == ["ornith"] and keys["ci"]["rotated_at_ms"]
    assert admin.post(f"/api/v1/gateway/keys/{keys['ci (старый)']['id']}/rotate").status_code == 409
    assert admin.delete(f"/api/v1/gateway/keys/{keys['ci (старый)']['id']}").status_code == 204
    assert admin.delete("/api/v1/gateway/keys/ghost").status_code == 404
    assert sorted(k["name"] for k in admin.get("/api/v1/gateway/keys").json()) == ["ci", "client-app"]
    assert "sk-secret" not in caplog.text


def test_routes_weights_and_fallback(admin, app, tmp_path):
    con = app.state.db
    a = _create(admin).json()["id"]
    b = _create(admin, name="second", aliases=[]).json()["id"]
    assert admin.post("/api/v1/gateway/models", json={"model_id": a, "name": "big"}).status_code == 201
    assert admin.post("/api/v1/gateway/models", json={"model_id": b, "name": "small"}).status_code == 201
    _serve(app, a, 18000)
    _serve(app, b, 18001)
    bad = admin.post("/api/v1/gateway/routes", json={"alias": "chat", "targets": [{"name": "nope", "weight": 1}]})
    assert bad.status_code == 400
    clash = admin.post("/api/v1/gateway/routes", json={"alias": "big", "targets": [{"name": "small", "weight": 1}]})
    assert clash.status_code == 409
    r = admin.post("/api/v1/gateway/routes", json={"alias": "chat", "targets": [
        {"name": "big", "weight": 1, "order": 1}, {"name": "small", "weight": 1, "order": 2}]})
    assert r.status_code == 201, r.text
    assert admin.post("/api/v1/gateway/models", json={"model_id": b, "name": "chat"}).status_code == 409
    entries = [e for e in json.loads(render_config(con))["model_list"] if e["model_name"] == "chat"]
    assert [(e["litellm_params"]["api_base"], e["litellm_params"]["order"]) for e in entries] == [
        ("http://127.0.0.1:18000/v1", 1), ("http://127.0.0.1:18001/v1", 2)]
    assert entries[0]["model_info"]["id"] == f"{a}:chat"                 # журнал запросов: deployment → модель
    assert [x["alias"] for x in admin.get("/api/v1/gateway/routes").json()] == ["chat"]
    # модели в БД шлюза: смена весов — пересинхронизация, без рестарта
    api = FakeLiteLLM()
    from dgx_cp.gateway import sync_models
    sync_models(con, api)
    n = len(api.models)
    con.execute("UPDATE gateway_route SET targets=? WHERE alias='chat'", (json.dumps([{"name": "big", "weight": 0.5}]),))
    assert sync_models(con, api) == (1, 2) and len(api.models) == n - 1
    assert admin.delete(f"/api/v1/gateway/routes/{r.json()['id']}").status_code == 204
    assert admin.delete("/api/v1/gateway/routes/chat").status_code == 404
    assert all(e["model_name"] != "chat" for e in json.loads(render_config(con))["model_list"])


def test_gateway_v1_passthrough(client, app, tmp_path):
    """RT-27: /gateway/v1 на порту CP — прозрачно в LiteLLM: ключ клиента, статус, SSE по кускам, trace id."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = {}

    class LiteLLM(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            seen.update(path=self.path, auth=self.headers.get("Authorization"), call=self.headers.get("x-litellm-call-id"),
                        body=self.rfile.read(int(self.headers["Content-Length"])))
            if self.headers.get("Authorization") != "Bearer sk-client":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"bad key"}}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for i in range(3):
                self.wfile.write(f'data: {{"i": {i}}}\n\n'.encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), LiteLLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert client.post("/gateway/v1/chat/completions", json={}).status_code == 503       # шлюз не настроен
        cfg = GatewayConfig(image="x", host="127.0.0.1", port=srv.server_address[1], dir=tmp_path / "gw")
        app.state.gateway = Gateway(app.state.db, cfg, runner=FakeDocker())
        r = client.post("/gateway/v1/chat/completions?x=1", json={"model": "ornith", "stream": True},
                        headers={"Authorization": "Bearer sk-client", "x-request-id": "trace-abcdef12"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert r.text.count("data:") == 4 and seen["path"] == "/v1/chat/completions?x=1"
        assert seen["auth"] == "Bearer sk-client" and seen["call"] == "trace-abcdef12" and b"ornith" in seen["body"]
        bad = client.post("/gateway/v1/chat/completions", json={}, headers={"Authorization": "Bearer nope"})
        assert bad.status_code == 401 and bad.json()["error"]["message"] == "bad key"
    finally:
        srv.shutdown()


def test_router_cooldown_off_by_default(app):
    """Одна ошибка клиента не должна снимать единственный deployment на 5 с (429 для всех, 2026-11-10)."""
    from dgx_cp.db import tx
    con = app.state.db
    assert json.loads(render_config(con))["router_settings"] == {"disable_cooldowns": True}
    with tx(con):
        con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('gateway_cooldowns', '1')")
    assert json.loads(render_config(con))["router_settings"] == {"disable_cooldowns": False}


def _keys_api(app, tmp_path, api):
    cfg = GatewayConfig(image="litellm:test", host="127.0.0.1", port=4000, dir=tmp_path / "gw")
    app.state.gateway = Gateway(app.state.db, cfg, runner=FakeDocker(), admin=api)
    cfg.env_file.write_text("LITELLM_MASTER_KEY=k1\nDATABASE_URL=postgresql://x\n")
    return api


@pytest.mark.parametrize("broken", ["generate_key", "update_key:duration"])
def test_failed_rotation_leaves_old_key_working(admin, app, tmp_path, broken):
    """LiteLLM отказал посреди ротации: у клиента остаётся прежний ключ под прежним именем и без срока."""
    api = _keys_api(app, tmp_path, FakeKeys())
    api.generate_key("ci", [], {})
    name, _, field = broken.partition(":")
    real = getattr(api, name)

    def fail(*a, **kw):
        if not field or field in kw:
            raise OSError("connection reset")
        return real(*a, **kw)
    setattr(api, name, fail)
    assert admin.post("/api/v1/gateway/keys/hash1/rotate").status_code == 503
    assert [(k["token"], k["key_alias"], k.get("expires")) for k in api.list_keys()] == [("hash1", "ci", None)]
    setattr(api, name, real)
    assert admin.post("/api/v1/gateway/keys/hash1/rotate").status_code == 200
    assert api.vkeys["hash1"]["expires"]


def test_rotation_can_be_repeated_after_interruption(admin, app, tmp_path):
    """Менеджер упал между переименованием и новым ключом: старый без срока — ротация доводится до конца."""
    api = _keys_api(app, tmp_path, FakeKeys())
    api.generate_key("ci (старый)", [], {})
    r = admin.post("/api/v1/gateway/keys/hash1/rotate")
    assert r.status_code == 200 and r.json()["name"] == "ci"
    assert sorted(k["key_alias"] for k in api.list_keys()) == ["ci", "ci (старый)"] and api.vkeys["hash1"]["expires"]


def _asgi_post(app, chunks, headers):
    """POST /gateway/v1 в обход TestClient (он шлёт тело одним куском) → (статус, сколько кусков прочитано)."""
    import asyncio
    sent, got = [0], []

    async def receive():
        if sent[0] == len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        sent[0] += 1
        return {"type": "http.request", "body": chunks[sent[0] - 1], "more_body": True}

    async def send(m):
        got.append(m)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/gateway/v1/chat/completions", "raw_path": b"/gateway/v1/chat/completions", "query_string": b"",
             "headers": [(b"host", b"localhost"), *headers], "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
             "root_path": ""}
    asyncio.run(app(scope, receive, send))
    return got[0]["status"], sent[0]


def test_gateway_v1_stops_reading_big_or_anonymous_body(client, app, tmp_path, monkeypatch):
    from dgx_cp.routes import gateway_proxy
    monkeypatch.setattr(gateway_proxy, "MAX_BODY", 2500)
    app.state.gateway = Gateway(app.state.db, GatewayConfig(image="x", host="127.0.0.1", port=1, dir=tmp_path / "gw"),
                                runner=FakeDocker())
    key = (b"authorization", b"Bearer sk-client")
    parts = [b"x" * 1000] * 50
    assert _asgi_post(app, parts, [key]) == (400, 3)                                  # без Content-Length — по счёту
    assert _asgi_post(app, parts, [key, (b"content-length", b"50000")]) == (400, 0)   # заявлено больше — не читаем
    assert _asgi_post(app, parts, []) == (401, 0)                                     # без ключа — не читаем
    assert _asgi_post(app, parts[:2], [key]) == (503, 2)                              # в пределах — дошло до шлюза


def test_unanswered_inspect_is_not_a_missing_container(admin, app, tmp_path):
    """CP останавливают посреди docker inspect (systemd гасит и дочерние процессы) или dockerd занят: контейнер на месте,
    создавать его заново нельзя, а план обновления не должен обещать, что шлюз не затронут."""
    (tmp_path / "gw").mkdir()
    (tmp_path / "gw/gateway.env").write_text("LITELLM_MASTER_KEY=x\n")
    calls = []

    def docker(args):
        calls.append(args[0])
        return subprocess.CompletedProcess(args, -15, "", "")

    gw = Gateway(app.state.db, GatewayConfig(image="litellm:1", host="127.0.0.1", port=4000, dir=tmp_path / "gw"), runner=docker)
    with pytest.raises(RuntimeError, match="inspect"):
        gw.tick()
    with pytest.raises(RuntimeError, match="inspect"):
        gw.plan()
    assert calls == ["inspect", "inspect"]
