import json

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID


def _pub_pem(key) -> str:
    return key.public_key().public_bytes(serialization.Encoding.PEM,
                                         serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def _ticket(admin, name="spark-1"):
    r = admin.post("/api/v1/nodes", json={"name": name, "tags": ["gb10"]})
    assert r.status_code == 201, r.text
    return r.json()


def test_pairing_flow(admin):
    t = _ticket(admin)
    assert len(t["pairing_code"]) == 24
    key = ec.generate_private_key(ec.SECP256R1())
    admin.cookies.clear()                       # /pair — без auth
    r = admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"], "public_key_pem": _pub_pem(key)})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["node_id"] == t["node_id"] and p["rotate_at_ms"] < p["expires_ms"]

    leaf = x509.load_pem_x509_certificate(p["cert_pem"].encode())
    ca = x509.load_pem_x509_certificate(p["ca_pem"].encode())
    leaf.verify_directly_issued_by(ca)
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == [f"spiffe://dgx.local/node/{t['node_id']}"]
    eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.CLIENT_AUTH in eku
    assert leaf.public_key() == key.public_key()
    ttl = (leaf.not_valid_after_utc - leaf.not_valid_before_utc).total_seconds()
    assert 30 * 86400 <= ttl <= 30 * 86400 + 60  # переживает перевозку/ночь без связи

    # повторное использование кода — 409
    r = admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"], "public_key_pem": _pub_pem(key)})
    assert r.status_code == 409


def test_pair_rejects(admin, app):
    t = _ticket(admin)
    k = ec.generate_private_key(ec.SECP256R1())
    assert admin.post("/api/v1/pair", json={"pairing_code": "X" * 24, "public_key_pem": _pub_pem(k)}).status_code == 401
    bad = ed25519.Ed25519PrivateKey.generate()
    assert admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"],
                                            "public_key_pem": _pub_pem(bad)}).status_code == 400
    assert admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"],
                                            "public_key_pem": "nope"}).status_code == 400
    app.state.db.execute("UPDATE node SET pairing_expires_ms=1 WHERE id=?", (t["node_id"],))
    assert admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"],
                                            "public_key_pem": _pub_pem(k)}).status_code == 401


def test_pairing_code_stored_hashed(admin, app):
    t = _ticket(admin)
    row = app.state.db.execute("SELECT pairing_code FROM node WHERE id=?", (t["node_id"],)).fetchone()
    assert row[0] != t["pairing_code"] and len(row[0]) == 64


def test_list_get_delete(admin, app):
    t = _ticket(admin)
    assert admin.post("/api/v1/nodes", json={"name": "spark-1"}).status_code == 409
    nodes = admin.get("/api/v1/nodes").json()
    assert [n["name"] for n in nodes] == ["spark-1"] and nodes[0]["status"] == "offline"
    assert nodes[0]["tags"] == ["gb10"] and nodes[0]["is_cp"] is False
    assert admin.get(f"/api/v1/nodes/{t['node_id']}").status_code == 200

    r = admin.delete(f"/api/v1/nodes/{t['node_id']}")
    assert r.status_code == 202 and r.json()["kind"] == "drain"
    op = admin.get(f"/api/v1/operations/{r.json()['id']}").json()
    assert op["status"] == "succeeded" and op["payload"] == {"node_id": t["node_id"]}
    assert admin.get(f"/api/v1/nodes/{t['node_id']}").status_code == 404
    assert admin.get("/api/v1/nodes").json() == []
    assert len(admin.get("/api/v1/operations").json()) == 1
    # имя освобождено
    assert admin.post("/api/v1/nodes", json={"name": "spark-1"}).status_code == 201


def test_cp_node_cannot_be_deleted(admin, app):
    t = _ticket(admin)
    app.state.db.execute("UPDATE settings SET value=? WHERE key='cp_node_id'", (t["node_id"],))
    assert admin.get(f"/api/v1/nodes/{t['node_id']}").json()["is_cp"] is True
    assert admin.delete(f"/api/v1/nodes/{t['node_id']}").status_code == 409


def test_create_node_requires_admin(client):
    assert client.post("/api/v1/nodes", json={"name": "x"}).status_code == 401


def test_repair_same_node(admin, app):
    """Агент выключен дольше срока leaf: новый код для того же узла, id сохраняется, старый код не нужен."""
    t = _ticket(admin)
    k1 = ec.generate_private_key(ec.SECP256R1())
    admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"], "public_key_pem": _pub_pem(k1)})
    r = admin.post(f"/api/v1/nodes/{t['node_id']}/repair")
    assert r.status_code == 201, r.text
    t2 = r.json()
    assert t2["node_id"] == t["node_id"] and t2["pairing_code"] != t["pairing_code"]
    assert app.state.db.execute("SELECT paired_at_ms FROM node WHERE id=?", (t["node_id"],)).fetchone()[0] is None
    k2 = ec.generate_private_key(ec.SECP256R1())
    p = admin.post("/api/v1/pair", json={"pairing_code": t2["pairing_code"], "public_key_pem": _pub_pem(k2)})
    assert p.status_code == 201 and p.json()["node_id"] == t["node_id"]
    admin.delete(f"/api/v1/nodes/{t['node_id']}")
    assert admin.post(f"/api/v1/nodes/{t['node_id']}/repair").status_code in (404, 409)


def test_revoked_node_leftovers_purged(admin, app):
    """Отозванный узел (spark-2 после ухода в автономный режим) не оставляет инвентарь весов и окружения
    в списках CP: при удалении и для старых отозванных — при старте CP (2026-12-28)."""
    from dgx_cp.routes.nodes import purge_revoked_nodes
    con = app.state.db
    for nid, rev in (("n-old", 1), ("n-del", 0)):
        con.execute("INSERT INTO node (id, name, status, last_seen_ms, paired_at_ms, tags, revoked)"
                    " VALUES (?,?,?,?,?,?,?)", (nid, nid, "offline", 1, 1, "[]", rev))
        con.execute("INSERT INTO weights_scan (node_id, scanned_at_ms) VALUES (?,1)", (nid,))
        con.execute("INSERT INTO weights_entry (node_id, path, kind, scanned_at_ms) VALUES (?,?,?,1)",
                    (nid, f"/m/{nid}.gguf", "gguf"))
        # незавершённая операция: ответа от узла уже не будет (запуск модели висел «running» 7 недель, 2027-01-01)
        con.execute("INSERT INTO operation (id, kind, status, payload, created_at_ms) VALUES (?,'start','running',?,1)",
                    (f"op-{nid}", json.dumps({"node_id": nid, "model_id": "gone"})))
    con.execute("UPDATE environment SET status='installing' WHERE key='vllm:0.29-gb10'")
    con.execute("INSERT INTO operation (id, kind, status, payload, created_at_ms) VALUES ('op-env','env_install','queued',?,1)",
                (json.dumps({"node_id": "n-del", "engine": "vllm", "version": "0.29-gb10"}),))

    def op(i):
        return con.execute("SELECT status FROM operation WHERE id=?", (i,)).fetchone()[0]
    purge_revoked_nodes(con)
    assert (op("op-n-old"), op("op-n-del")) == ("cancelled", "running")
    assert con.execute("SELECT status FROM environment WHERE key='vllm:0.29-gb10'").fetchone()[0] == "installing"
    assert not con.execute("SELECT 1 FROM weights_entry WHERE node_id='n-old'").fetchone()
    assert con.execute("SELECT 1 FROM weights_entry WHERE node_id='n-del'").fetchone()
    assert admin.delete("/api/v1/nodes/n-del").status_code == 202
    assert not con.execute("SELECT 1 FROM weights_entry WHERE node_id='n-del'").fetchone()
    assert not con.execute("SELECT 1 FROM weights_scan WHERE node_id='n-del'").fetchone()
    assert (op("op-n-del"), op("op-env")) == ("cancelled", "cancelled")
    assert con.execute("SELECT status FROM environment WHERE key='vllm:0.29-gb10'").fetchone()[0] == "error"


def test_proof_vector():
    """Тот же пример — в agent/internal/pair/pair_test.go: CP и агент считают подпись одинаково."""
    from dgx_cp.routes.nodes import _proof, _sha
    key = _sha("ABCDEFGHJKLMNPQRSTUVWXYZ")
    assert _proof(key, "agent", "PUB", "host") == "999e073944ad10e8a51f82a7eca4fbd175c18cc8db82535cdf264edcc923b617"
    assert _proof(key, "cp", "PUB", "node-1", "CERT", "CA") == "081cefa8778bdfa267885cfa3a3795df93d1c3a629faf1553ed097a213aa1224"


def test_pair_by_proof(admin):
    """Код по сети не идёт: узел и CP доказывают друг другу, что знают его."""
    from dgx_cp.routes.nodes import _proof, _sha
    t = admin.post("/api/v1/nodes", json={"name": "spark-p"}).json()
    admin.post("/api/v1/nodes", json={"name": "spark-other"})
    key, pub = _sha(t["pairing_code"]), _pub_pem(ec.generate_private_key(ec.SECP256R1()))
    good = {"public_key_pem": pub, "hostname": "h", "proof": _proof(key, "agent", pub, "h")}
    other = _pub_pem(ec.generate_private_key(ec.SECP256R1()))
    for bad in ({**good, "public_key_pem": other}, {**good, "hostname": "x"}, {**good, "proof": "0" * 64}):
        assert admin.post("/api/v1/pair", json=bad).status_code == 401
    assert admin.post("/api/v1/pair", json={"public_key_pem": pub}).status_code == 400
    r = admin.post("/api/v1/pair", json=good)
    p = r.json()
    assert r.status_code == 201 and p["node_id"] == t["node_id"]
    assert p["proof"] == _proof(key, "cp", pub, p["node_id"], p["cert_pem"], p["ca_pem"])
    assert admin.post("/api/v1/pair", json=good).status_code == 409
