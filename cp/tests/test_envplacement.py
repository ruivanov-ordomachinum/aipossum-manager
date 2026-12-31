"""Размещение с учётом окружения и весов на узле; копия образа source=build с CP (2026-11-14)."""

import time

from dgx_cp import envimage
from dgx_cp.pb import agent_pb2 as pb
from dgx_cp.routes.models import start_model

from .test_llamacpp import SWIFT
from .test_relocation import _node


def _now():
    # «свежий» heartbeat: с last_seen_ms=1 фоновый StatusMonitor (раз в 1 с) мог успеть перевести узел в offline
    return int(time.time() * 1000)


def _env_on(con, key, node_id, status="installed"):
    env = con.execute("SELECT id FROM environment WHERE key=?", (key,)).fetchone()["id"]
    con.execute("INSERT INTO environment_node (env_id, node_id, status) VALUES (?,?,?)", (env, node_id, status))


def _scan(con, node_id, paths):
    con.execute("INSERT INTO weights_scan (node_id, scanned_at_ms) VALUES (?,?)", (node_id, 1))
    for p in paths:
        con.execute("INSERT INTO weights_entry (node_id, path, kind, scanned_at_ms) VALUES (?,?,?,?)",
                    (node_id, p, "gguf", 1))


def _target(app, mid):
    return app.state.db.execute("SELECT node_id FROM model WHERE id=?", (mid,)).fetchone()[0]


def test_auto_placement_only_on_nodes_with_engine(admin, app):
    con = app.state.db
    _node(con, "n1", "online", _now())
    _node(con, "n2", "online", _now())
    con.execute("UPDATE node SET mem_total_bytes=? WHERE id='n2'", (200 << 30,))   # n2 свободнее
    _env_on(con, "llama.cpp:gb10", "n1")
    _env_on(con, "llama.cpp:gb10", "n2", "failed")
    m = admin.post("/api/v1/models", json=SWIFT).json()
    r = admin.post(f"/api/v1/models/{m['id']}/start")
    assert r.status_code == 202, r.text
    assert _target(app, m["id"]) == "n1"
    # явный узел без окружения — понятный отказ, а не «образ не найден» от агента
    con.execute("UPDATE model SET status='stopped', node_id=NULL WHERE id=?", (m["id"],))
    r = admin.post(f"/api/v1/models/{m['id']}/start", json={"node_id": "n2"})
    assert r.status_code == 422 and "не установлено на n2" in r.text, r.text


def test_auto_placement_prefers_node_with_weights(admin, app):
    con = app.state.db
    _node(con, "n1", "online", _now())
    _node(con, "n2", "online", _now())
    con.execute("UPDATE node SET mem_total_bytes=? WHERE id='n2'", (200 << 30,))
    m = admin.post("/api/v1/models", json=SWIFT).json()
    _scan(con, "n1", ["/home/rend/models/gguf/swift"])
    _scan(con, "n2", ["/home/rend/models/hub/Qwen--Qwen3-0.6B@main"])
    st = app.state
    start_model(st, con.execute("SELECT * FROM model WHERE id=?", (m["id"],)).fetchone(), None)
    assert _target(app, m["id"]) == "n1"


def test_build_image_link(admin, app, monkeypatch):
    d = app.state.dispatcher
    op = {"id": "op1", "kind": "env_install", "payload":
          '{"engine":"llama.cpp","version":"gb10","image":"dgx-kit/llamacpp:gb10","source":"build"}'}
    c = d._command(op)
    url = c.env.image_url
    assert c.op == pb.Command.ENV_INSTALL and url.startswith("/api/v1/engines/llama.cpp/gb10/image?t=")
    c2 = d._command({**op, "payload": op["payload"].replace('"build"', '"pull"')})
    assert c2.env.image_url == ""
    monkeypatch.setattr("dgx_cp.routes.engines.local_image", lambda img: img == "dgx-kit/llamacpp:gb10")
    monkeypatch.setattr("dgx_cp.routes.engines.save_stream", lambda img: iter([b"tar:", img.encode()]))
    admin.cookies.clear()
    r = admin.get(url)
    assert r.status_code == 200 and r.content == b"tar:dgx-kit/llamacpp:gb10"
    assert admin.get("/api/v1/engines/llama.cpp/gb10/image?t=" + "x" * 32).status_code == 403
    # токен другого окружения не подходит
    t = url.split("t=")[1]
    assert admin.get(f"/api/v1/engines/vllm/0.29-gb10/image?t={t}").status_code == 403


def test_image_links_expire():
    links = envimage.ImageLinks(ttl_s=0.01)
    t = links.issue("a")
    assert links.image(t) == "a"
    time.sleep(0.02)
    assert links.image(t) is None


def test_engine_shows_failed_nodes(admin, app):
    con = app.state.db
    _node(con, "n2", "online", _now())
    _env_on(con, "llama.cpp:gb10", "n2", "failed")
    con.execute("INSERT INTO operation (id, kind, status, payload, created_at_ms, error) VALUES (?,?,?,?,?,?)",
                ("o1", "env_install", "failed", '{"engine":"llama.cpp","version":"gb10","node_id":"n2"}', 5,
                 "образ dgx-kit/llamacpp:gb10 не найден на узле"))
    e = admin.get("/api/v1/engines/llama.cpp/gb10").json()
    assert e["failed"] == [{"node_id": "n2", "error": "образ dgx-kit/llamacpp:gb10 не найден на узле"}]


def test_uninstall_offline_and_revoked_nodes(admin, app):
    """Офлайн-узел → 409 c node_ids (force снимает отметку); отозванный узел отметку не держит вовсе."""
    con = app.state.db
    _node(con, "n-off", "offline", 1)
    _node(con, "n-gone", "offline", 1)
    con.execute("UPDATE node SET revoked=1 WHERE id='n-gone'")
    con.execute("INSERT INTO environment (id, key, engine, version, channel, status, image, source)"
                " VALUES ('env-t', 'vllm:t1', 'vllm', 't1', 'stable', 'ready', 'img:t1', 'pull')")
    _env_on(con, "vllm:t1", "n-gone")
    r = admin.request("DELETE", "/api/v1/engines/vllm/t1/uninstall")
    assert r.status_code == 202, r.text
    assert not con.execute("SELECT 1 FROM environment_node WHERE env_id='env-t'").fetchone()
    _env_on(con, "vllm:t1", "n-off")
    r = admin.request("DELETE", "/api/v1/engines/vllm/t1/uninstall")
    assert r.status_code == 409 and r.json()["error"]["details"]["node_ids"] == ["n-off"]
    r = admin.request("DELETE", "/api/v1/engines/vllm/t1/uninstall", json={"force": True})
    assert r.status_code == 202, r.text
    assert not con.execute("SELECT 1 FROM environment_node WHERE env_id='env-t'").fetchone()


def test_forget_environment(admin, app):
    """«Убрать из списка»: только без узлов и моделей; иначе 409."""
    con = app.state.db
    _node(con, "n-f", "online", 1)
    con.execute("INSERT INTO environment (id, key, engine, version, channel, status, image, source)"
                " VALUES ('env-f', 'vllm:f1', 'vllm', 'f1', 'stable', 'created', 'img:f1', 'pull')")
    _env_on(con, "vllm:f1", "n-f")
    r = admin.request("DELETE", "/api/v1/engines/vllm/f1")
    assert r.status_code == 409, r.text
    con.execute("DELETE FROM environment_node WHERE env_id='env-f'")
    r = admin.request("DELETE", "/api/v1/engines/vllm/f1")
    assert r.status_code == 204, r.text
    assert not con.execute("SELECT 1 FROM environment WHERE id='env-f'").fetchone()
    assert admin.request("DELETE", "/api/v1/engines/vllm/f1").status_code == 404
    # неудачная установка (образа на узле нет) — убрать из списка можно
    con.execute("INSERT INTO environment (id, key, engine, version, channel, status, image, source)"
                " VALUES ('env-g', 'vllm:g1', 'vllm', 'g1', 'stable', 'error', 'img:g1', 'build')")
    _env_on(con, "vllm:g1", "n-f", "failed")
    r = admin.request("DELETE", "/api/v1/engines/vllm/g1")
    assert r.status_code == 204, r.text
    assert not con.execute("SELECT 1 FROM environment_node WHERE env_id='env-g'").fetchone()
