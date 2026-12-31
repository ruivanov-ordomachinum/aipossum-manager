"""Реплики модели: копия на другом узле под тем же именем в шлюзе (2026-11-14)."""

import json

from dgx_cp.gateway import render_config

from .test_models import _create
from .test_relocation import _node


def _setup(admin, app):
    con = app.state.db
    _node(con, "n1", "online", 1)
    _node(con, "n2", "online", 1)
    m = _create(admin, placement_node_id="n1").json()
    return con, m


def test_replica_create_and_rules(admin, app):
    con, m = _setup(admin, app)
    r = admin.post(f"/api/v1/models/{m['id']}/replicas", json={"node_id": "n2"})
    assert r.status_code == 201, r.text
    rep = r.json()
    assert rep["name"] == "ornith-1-5-r2" and rep["replica_of"] == m["id"] and rep["placement_node_id"] == "n2"
    assert rep["relocation_policy"] == "stop" and rep["engine"] == m["engine"]
    assert rep["weights"] == m["weights"] and rep["kv_cache_bytes"] == m["kv_cache_bytes"]
    assert admin.get(f"/api/v1/models/{m['id']}").json()["replicas"] == [rep["id"]]
    # второй копии на тот же узел и реплики от реплики — нет
    assert admin.post(f"/api/v1/models/{m['id']}/replicas", json={"node_id": "n2"}).status_code == 409
    assert admin.post(f"/api/v1/models/{m['id']}/replicas", json={"node_id": "n1"}).status_code == 409
    assert admin.post(f"/api/v1/models/{rep['id']}/replicas", json={"node_id": "n1"}).status_code == 422
    # параметры реплики — только через основную модель; имя показа — можно
    assert admin.patch(f"/api/v1/models/{rep['id']}", json={"kv_cache_bytes": 1 << 30}).status_code == 409
    assert admin.patch(f"/api/v1/models/{rep['id']}", json={"display_name": "копия"}).status_code == 200
    # публикуется основная модель; основную с репликами не удалить
    assert admin.post("/api/v1/gateway/models", json={"model_id": rep["id"], "name": "x"}).status_code == 422
    assert admin.delete(f"/api/v1/models/{m['id']}").status_code == 409
    assert admin.delete(f"/api/v1/models/{rep['id']}").status_code == 202
    assert admin.delete(f"/api/v1/models/{m['id']}").status_code == 202
    assert con.execute("SELECT count(*) FROM model").fetchone()[0] == 0


def test_replica_takes_parent_config_on_start(admin, app):
    con, m = _setup(admin, app)
    rep = admin.post(f"/api/v1/models/{m['id']}/replicas", json={"node_id": "n2"}).json()
    assert admin.patch(f"/api/v1/models/{m['id']}", json={"kv_cache_bytes": 3 << 30}).status_code == 200
    assert admin.get(f"/api/v1/models/{rep['id']}").json()["kv_cache_bytes"] == m["kv_cache_bytes"]
    r = admin.post(f"/api/v1/models/{rep['id']}/start")
    assert r.status_code == 202, r.text
    got = admin.get(f"/api/v1/models/{rep['id']}").json()
    assert got["kv_cache_bytes"] == 3 << 30 and got["node_ids"] == ["n2"]


def test_gateway_one_name_two_deployments(admin, app):
    con, m = _setup(admin, app)
    rep = admin.post(f"/api/v1/models/{m['id']}/replicas", json={"node_id": "n2"}).json()
    assert admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith"}).status_code == 201
    con.execute("UPDATE model SET status='serving', port=18000, node_id='n1' WHERE id=?", (m["id"],))
    con.execute("UPDATE model SET status='serving', port=18001, node_id='n2' WHERE id=?", (rep["id"],))
    ents = json.loads(render_config(con))["model_list"]
    by = {}
    for e in ents:
        by.setdefault(e["model_name"], []).append(e["litellm_params"]["model"])
    assert by == {"ornith": ["openai/ornith-1-5", "openai/ornith-1-5-r2"],
                  "ornith-1.5": ["openai/ornith-1-5", "openai/ornith-1-5-r2"]}
    # основная остановлена — имя живёт на реплике
    con.execute("UPDATE model SET status='stopped', port=NULL, node_id=NULL WHERE id=?", (m["id"],))
    ents = json.loads(render_config(con))["model_list"]
    assert {e["model_info"]["id"] for e in ents} == {f"{rep['id']}:ornith", f"{rep['id']}:ornith-1.5"}


def test_no_two_copies_on_one_node(admin, app):
    con, m = _setup(admin, app)
    rep = admin.post(f"/api/v1/models/{m['id']}/replicas", json={"node_id": "n2"}).json()
    con.execute("UPDATE model SET status='serving', port=18001, node_id='n2' WHERE id=?", (rep["id"],))
    con.execute("UPDATE model SET placement_node_id=NULL WHERE id=?", (m["id"],))
    con.execute("UPDATE node SET mem_total_bytes=? WHERE id='n2'", (400 << 30,))     # n2 свободнее, но там копия
    assert admin.post(f"/api/v1/models/{m['id']}/start").status_code == 202
    assert admin.get(f"/api/v1/models/{m['id']}").json()["node_ids"] == ["n1"]
