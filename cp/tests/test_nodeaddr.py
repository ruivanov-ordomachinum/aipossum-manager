"""Второй Spark: адрес узла из gRPC-соединения → шлюз и Prometheus ходят в движок на этом узле."""

import json

from dgx_cp.gateway import render_config
from dgx_cp.metrics import sd_targets
from dgx_cp.nodeaddr import engine_base, peer_ip

from .test_models import _create


def test_peer_ip():
    assert peer_ip("ipv4:192.168.1.40:51234") == "192.168.1.40"
    assert peer_ip("ipv4:127.0.0.1:51234") == "127.0.0.1"
    assert peer_ip("ipv6:[::ffff:127.0.0.1]:51234") == "127.0.0.1"
    assert peer_ip("ipv6:[::ffff:192.168.1.40]:51234") == "192.168.1.40"
    assert peer_ip("ipv6:[::1]:51234") == "127.0.0.1"
    assert peer_ip("ipv6:[fd00::5]:51234") == "fd00::5"
    assert peer_ip("unix:/tmp/x") is None
    assert peer_ip(None) is None


def test_models_on_second_node_use_its_address(admin, app):
    con = app.state.db
    con.execute("INSERT INTO node (id, name, status, last_seen_ms, paired_at_ms, tags, address) VALUES"
                " ('n2', 'spark-2', 'online', 1, 1, '[]', '192.168.1.40')")
    m = _create(admin).json()
    assert admin.post("/api/v1/gateway/models", json={"model_id": m["id"], "name": "ornith"}).status_code == 201
    con.execute("UPDATE model SET status='serving', port=18001, node_id='n2' WHERE id=?", (m["id"],))
    row = con.execute("SELECT * FROM model WHERE id=?", (m["id"],)).fetchone()
    assert engine_base(con, row) == "http://192.168.1.40:18001"
    bases = {e["litellm_params"]["api_base"] for e in json.loads(render_config(con))["model_list"]}
    assert bases == {"http://192.168.1.40:18001/v1"}
    assert sd_targets(con)[0]["targets"] == ["192.168.1.40:18001"]
    con.execute("UPDATE node SET address=NULL WHERE id='n2'")          # адрес неизвестен — как раньше, loopback
    assert engine_base(con, row) == "http://127.0.0.1:18001"
