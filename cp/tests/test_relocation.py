"""Потеря узла → needs_relocation → перенос (RT-5); grace после старта CP; stop-политика; stray-контейнер."""

from dgx_cp.relocation import Relocator
from dgx_cp.routes.models import start_model

from .test_llamacpp import SWIFT
from .test_models import _create


def _node(con, nid, status, seen):
    con.execute("INSERT INTO node (id, name, status, last_seen_ms, paired_at_ms, tags) VALUES (?,?,?,?,?,?)",
                (nid, nid, status, seen, 1, "[]"))


def _reloc(app, started):
    return Relocator(app.state.db, lambda m, why: start_model(app.state, m, None, why), started_ms=started)


def _status(admin, mid):
    return admin.get(f"/api/v1/models/{mid}").json()


def test_lost_node_moves_model(admin, app):
    con = app.state.db
    _node(con, "n1", "offline", 5_000)
    _node(con, "n2", "online", 9_000)
    m = admin.post("/api/v1/models", json=SWIFT).json()
    con.execute("UPDATE model SET status='serving', node_id='n1', port=18000 WHERE id=?", (m["id"],))
    lost, moved = _reloc(app, 1_000).tick(10_000)              # n1 пропал при работающем CP
    assert lost == [m["id"]] and moved == [m["id"]]
    s = _status(admin, m["id"])
    assert s["status"] == "queued" and s["node_ids"] == ["n2"] and s["serving_port"] != 18000
    tr = admin.get(f"/api/v1/models/{m['id']}/transitions").json()
    assert [t["to_status"] for t in tr[:2]] == ["queued", "needs_relocation"]
    assert tr[0]["reason"] == "перенос на узле n2" and tr[1]["reason"] == "узел n1 без связи"


def test_startup_grace_and_waiting(admin, app):
    con = app.state.db
    _node(con, "n1", "offline", 500)                           # последний раз видели до старта CP
    m = _create(admin).json()
    con.execute("UPDATE model SET status='serving', node_id='n1', port=18000 WHERE id=?", (m["id"],))
    r = _reloc(app, 1_000)
    assert r.tick(60_000) == ([], [])                          # 59 с после старта — ждём агента
    assert r.tick(200_000) == ([m["id"]], [])                  # не вернулся — needs_relocation, но некуда
    assert _status(admin, m["id"])["status"] == "needs_relocation"
    con.execute("UPDATE node SET status='online', last_seen_ms=200000 WHERE id='n1'")
    assert r.tick(205_000)[1] == [m["id"]]                     # узел вернулся — тот же узел и тот же порт
    s = _status(admin, m["id"])
    assert s["status"] == "queued" and s["node_ids"] == ["n1"] and s["serving_port"] == 18000


def test_stop_policy(admin, app):
    con = app.state.db
    _node(con, "n1", "offline", 5_000)
    m = _create(admin, relocation_policy="stop").json()
    con.execute("UPDATE model SET status='serving', node_id='n1', port=18000 WHERE id=?", (m["id"],))
    _reloc(app, 1_000).tick(10_000)
    s = _status(admin, m["id"])
    assert s["status"] == "stopped" and not s.get("node_ids")


def test_stray_container_stopped(admin, app):
    con = app.state.db
    _node(con, "n1", "online", 5_000)
    _node(con, "n2", "online", 5_000)
    m = _create(admin).json()
    con.execute("UPDATE model SET status='serving', node_id='n2', port=18001 WHERE id=?", (m["id"],))
    d = app.state.dispatcher
    d.reconcile("n1", {m["id"]}, "test")                       # n1 вернулся со старым контейнером
    d.reconcile("n1", {m["id"]}, "test")                       # повторный heartbeat — без второй команды
    ops = con.execute("SELECT kind, payload FROM operation WHERE kind='stop'").fetchall()
    assert len(ops) == 1 and '"stray": true' in ops[0]["payload"] and '"node_id": "n1"' in ops[0]["payload"]
    assert _status(admin, m["id"])["status"] == "serving"


def test_node_lost_while_loading_is_error_not_moved(admin, app):
    con = app.state.db
    _node(con, "n1", "offline", 5_000)
    _node(con, "n2", "online", 9_000)
    m = admin.post("/api/v1/models", json=SWIFT).json()
    con.execute("UPDATE model SET status='loading', node_id='n1', port=18000 WHERE id=?", (m["id"],))
    assert _reloc(app, 1_000).tick(10_000) == ([], [])
    s = _status(admin, m["id"])
    assert s["status"] == "error" and not s.get("node_ids") and "во время загрузки" in s["error"]


def test_start_requires_weights_size(admin, app):
    con = app.state.db
    _node(con, "n1", "online", 9_000)
    m = admin.post("/api/v1/models", json=SWIFT).json()
    con.execute("UPDATE model_weights SET size_bytes=NULL WHERE model_id=?", (m["id"],))
    r = admin.post(f"/api/v1/models/{m['id']}/start")
    assert r.status_code == 422 and "размер весов" in r.text


def test_memory_limit_for_llamacpp_not_protected(admin, app):
    from dgx_cp.models import memory_limit
    con = app.state.db
    m = admin.post("/api/v1/models", json=SWIFT).json()
    row = con.execute("SELECT * FROM model WHERE id=?", (m["id"],)).fetchone()
    assert memory_limit(con, row, 100 << 30) == 120 * (1 << 30) + (2 << 30)
    con.execute("UPDATE model SET protected=1 WHERE id=?", (m["id"],))
    row = con.execute("SELECT * FROM model WHERE id=?", (m["id"],)).fetchone()
    assert memory_limit(con, row, 100 << 30) == 0
