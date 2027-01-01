"""NodeChannel по mTLS: allowlist по SAN, Hello→Welcome, heartbeat → статус, отзыв, ротация."""

import queue
import threading
import time

import grpc
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from dgx_cp.pb import agent_pb2 as pb
from dgx_cp.pb import agent_pb2_grpc as pb_grpc


def _pem_pub(k):
    return k.public_key().public_bytes(serialization.Encoding.PEM,
                                       serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def _pem_key(k):
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption())


def _pair(admin, name="spark-1"):
    t = admin.post("/api/v1/nodes", json={"name": name}).json()
    key = ec.generate_private_key(ec.SECP256R1())
    p = admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"], "public_key_pem": _pem_pub(key)}).json()
    return t["node_id"], key, p


def _channel(app, key, cert_pem, ca_pem):
    creds = grpc.ssl_channel_credentials(root_certificates=ca_pem.encode(), private_key=_pem_key(key),
                                         certificate_chain=cert_pem.encode())
    # серверный leaf CP содержит DNS localhost (агент на Go проверяет SAN URI spiffe://dgx.local/cp)
    return grpc.secure_channel(f"localhost:{app.state.grpc_port}", creds)


class Agent:
    def __init__(self, stub, node_id):
        self.out: queue.Queue = queue.Queue()
        self.node_id = node_id
        self.responses = stub.Connect(iter(self.out.get, None))

    def send(self, **kw):
        self.out.put(pb.AgentMessage(**kw))

    def hello(self, node_id=None):
        self.send(hello=pb.Hello(node_id=node_id or self.node_id, agent_version="0.1.0-test", ts_ms=1,
                                 capabilities=pb.Capabilities(gpu_capability="12.1", driver_version="580.178.04",
                                                              mem_total_bytes=128 * 2**30)))
        return next(self.responses)

    def close(self):
        self.out.put(None)


def _wait(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_connect_hello_welcome_heartbeat(admin, app):
    node_id, key, p = _pair(admin)
    with _channel(app, key, p["cert_pem"], p["ca_pem"]) as ch:
        a = Agent(pb_grpc.NodeChannelStub(ch), node_id)
        w = a.hello()
        assert w.welcome.accepted and w.welcome.cluster_id == "dgx-cluster-1" and w.welcome.telemetry_interval_s == 5
        n = admin.get(f"/api/v1/nodes/{node_id}").json()
        assert n["status"] == "online" and n["gpu_capability"] == "12.1" and n["mem_total_bytes"] == 128 * 2**30
        assert node_id in app.state.hub.connected()
        a.send(telemetry=pb.TelemetryEvent(ts_ms=2, node_id=node_id, mem_total=128 * 2**30, mem_used=10))
        assert _wait(lambda: node_id in app.state.hub.telemetry)
        a.close()


def test_status_goes_degraded_then_offline(admin, app):
    node_id, key, p = _pair(admin)
    db = app.state.db
    db.execute("UPDATE settings SET value='1' WHERE key='heartbeat_degraded_s'")
    db.execute("UPDATE settings SET value='2' WHERE key='heartbeat_offline_s'")
    from dgx_cp.agent_channel import StatusMonitor
    mon = StatusMonitor(db, 0.2, app.state.hub.telemetry)  # у фикстуры монитор «спит» (status_period_s=3600)
    mon.start()
    with _channel(app, key, p["cert_pem"], p["ca_pem"]) as ch:
        a = Agent(pb_grpc.NodeChannelStub(ch), node_id)
        a.hello()
        st = lambda: admin.get(f"/api/v1/nodes/{node_id}").json()["status"]  # noqa: E731
        assert _wait(lambda: st() == "degraded")
        a.send(heartbeat=pb.Heartbeat(node_id=node_id, ts_ms=3))
        assert _wait(lambda: st() == "online", 1.0)
        assert _wait(lambda: st() == "offline")
        a.close()
    mon.stop_event.set()


def test_hello_must_match_certificate(admin, app):
    node_id, key, p = _pair(admin)
    with _channel(app, key, p["cert_pem"], p["ca_pem"]) as ch:
        a = Agent(pb_grpc.NodeChannelStub(ch), node_id)
        with pytest.raises(grpc.RpcError) as e:
            a.hello(node_id="someone-else")
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED
        a.close()


def test_foreign_ca_rejected(admin, app, tmp_path):
    from dgx_cp.pki import CertificateAuthority
    node_id, _, p = _pair(admin)
    rogue = CertificateAuthority(tmp_path / "rogue")
    key = ec.generate_private_key(ec.SECP256R1())
    cert, _ = rogue.issue_leaf(node_id, key.public_key(), 3600)
    with _channel(app, key, cert, p["ca_pem"]) as ch:
        a = Agent(pb_grpc.NodeChannelStub(ch), node_id)
        with pytest.raises(grpc.RpcError) as e:
            a.hello()
        assert e.value.code() == grpc.StatusCode.UNAVAILABLE      # TLS handshake отклонён
        a.close()


def test_delete_node_drops_stream_and_blocks_reconnect(admin, app):
    node_id, key, p = _pair(admin)
    with _channel(app, key, p["cert_pem"], p["ca_pem"]) as ch:
        stub = pb_grpc.NodeChannelStub(ch)
        a = Agent(stub, node_id)
        a.hello()
        assert admin.delete(f"/api/v1/nodes/{node_id}").status_code == 202
        done = threading.Event()

        def drain():
            for _ in a.responses:
                pass
            done.set()
        threading.Thread(target=drain, daemon=True).start()
        assert done.wait(5)
        a.close()
        b = Agent(stub, node_id)
        with pytest.raises(grpc.RpcError) as e:
            b.hello()
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED
        b.close()


def test_rotate_credential(admin, app):
    node_id, key, p = _pair(admin)
    new = ec.generate_private_key(ec.SECP256R1())
    with _channel(app, key, p["cert_pem"], p["ca_pem"]) as ch:
        r = pb_grpc.NodeChannelStub(ch).RotateCredential(
            pb.RotateCredentialRequest(node_id=node_id, public_key_pem=_pem_pub(new)), timeout=5)
    leaf = x509.load_pem_x509_certificate(r.leaf_cert_pem.encode())
    assert leaf.public_key() == new.public_key() and r.expires_at_ms > 0
    with _channel(app, new, r.leaf_cert_pem, r.ca_bundle_pem) as ch:
        a = Agent(pb_grpc.NodeChannelStub(ch), node_id)
        assert a.hello().welcome.accepted
        a.close()


def _rpc(app, key, cert, ca):
    """Узел с этим сертификатом принимают? (RotateCredential — самый короткий вызов под allowlist)"""
    k2 = ec.generate_private_key(ec.SECP256R1())
    with _channel(app, key, cert, ca) as ch:
        try:
            r = pb_grpc.NodeChannelStub(ch).RotateCredential(pb.RotateCredentialRequest(public_key_pem=_pem_pub(k2)))
        except grpc.RpcError as e:
            assert e.code() == grpc.StatusCode.PERMISSION_DENIED
            return None
    return k2, r.leaf_cert_pem


def _repair(admin, app, node_id):
    """Переподключение узла через минуту после выпуска прежних сертификатов."""
    t = admin.post(f"/api/v1/nodes/{node_id}/repair").json()
    key = ec.generate_private_key(ec.SECP256R1())
    p = admin.post("/api/v1/pair", json={"pairing_code": t["pairing_code"], "public_key_pem": _pem_pub(key)}).json()
    app.state.db.execute("UPDATE node SET paired_at_ms=paired_at_ms+60000 WHERE id=?", (node_id,))
    return key, p


def test_old_certificates_rejected_after_repair(admin, app):
    node_id, key, p = _pair(admin)
    rotated = _rpc(app, key, p["cert_pem"], p["ca_pem"])
    assert rotated
    key2, p2 = _repair(admin, app, node_id)
    assert _rpc(app, key, p["cert_pem"], p["ca_pem"]) is None              # сертификат первого сопряжения
    assert _rpc(app, *rotated, p["ca_pem"]) is None                        # выпущенный ротацией до переподключения
    with _channel(app, key, p["cert_pem"], p["ca_pem"]) as ch:
        with pytest.raises(grpc.RpcError) as e:
            Agent(pb_grpc.NodeChannelStub(ch), node_id).hello()
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert _rpc(app, key2, p2["cert_pem"], p2["ca_pem"])


def test_certificates_since_pairing_stay_valid(admin, app):
    """Соединение живёт со своим первым сертификатом сутками, а ответ на ротацию мог потеряться по дороге:
    ни то ни другое не должно отключить узел."""
    node_id, key, p = _pair(admin)
    first = _rpc(app, key, p["cert_pem"], p["ca_pem"])
    lost = _rpc(app, key, p["cert_pem"], p["ca_pem"])                      # то же соединение, вторая ротация
    assert first and lost
    assert _rpc(app, *first, p["ca_pem"])                                  # новый сертификат не получен — вернулся с прежним
