"""Обновление агента кнопкой: что видит страница «Узлы», отказы, выдача бинарника по mTLS, итог, перенос моделей."""
import hashlib
import json

import grpc
import pytest

from dgx_cp.agent_channel import AGENT_UPDATE_LIMIT_MS, StatusMonitor
from dgx_cp.agentbin import AgentBinary
from dgx_cp.db import now_ms
from dgx_cp.pb import agent_pb2 as pb
from dgx_cp.pb import agent_pb2_grpc as pb_grpc
from dgx_cp.relocation import Relocator

from .conftest import login
from .test_agent_channel import Agent, _channel, _pair, _wait
from .test_models import _create


def _binary(app, version):
    """«Агент» рядом с CP: скрипт, который отвечает на version, + хвост, чтобы файл не влез в один кусок."""
    p = app.state.agent_binary.path
    p.parent.mkdir(parents=True, exist_ok=True)
    new = p.with_suffix(".tmp")
    new.write_text(f"#!/bin/sh\necho {version}\nexit 0\n" + "#" * 600_000)
    new.chmod(0o755)
    new.rename(p)
    return p.read_bytes()


class N:
    def __init__(self, admin, app, version="1.0+aaa", **hello):
        self.id, key, p = _pair(admin)
        self.ch = _channel(app, key, p["cert_pem"], p["ca_pem"])
        self.stub = pb_grpc.NodeChannelStub(self.ch)
        self.connect(version, **hello)

    def connect(self, version, **hello):
        self.a = Agent(self.stub, self.id)
        self.a.send(hello=pb.Hello(node_id=self.id, agent_version=version, **hello))
        next(self.a.responses)

    def ack(self, cid, status, msg=None):
        self.a.send(ack=pb.CommandAck(command_id=cid, status=status,
                                      error=pb.ErrorInfo(code="unprocessable", message=msg) if msg else None))

    def close(self):
        self.a.close()
        self.ch.close()


@pytest.fixture
def node(admin, app):
    n = N(admin, app, self_update=True)
    yield n
    n.close()


def _get(admin, n):
    return admin.get(f"/api/v1/nodes/{n.id}").json()


def _post(admin, n):
    return admin.post(f"/api/v1/nodes/{n.id}/agent/update")


def test_update_success(admin, app, node):
    assert "agent_update" not in _get(admin, node)            # рядом с CP нет бинарника
    assert _post(admin, node).status_code == 503
    data = _binary(app, "2.0+bbb")
    assert _get(admin, node)["agent_update"] == {"version": "2.0+bbb", "can": True}
    assert admin.get("/api/v1/nodes").json()[0]["agent_update"]["can"]

    r = _post(admin, node)
    assert r.status_code == 202, r.text
    c = next(node.a.responses).command
    assert c.op == pb.Command.AGENT_UPDATE and c.id == r.json()["id"]
    assert (c.update.version, c.update.size_bytes) == ("2.0+bbb", len(data))
    chunks = [x.data for x in node.stub.FetchAgent(pb.FetchAgentRequest(sha256=c.update.sha256))]
    assert len(chunks) > 1 and b"".join(chunks) == data and hashlib.sha256(data).hexdigest() == c.update.sha256

    node.ack(c.id, pb.CommandAck.ACK_ACCEPTED)
    node.a.send(progress=pb.CommandProgress(command_id=c.id, progress_pct=70, message="перезапуск агента"))
    assert _wait(lambda: _get(admin, node)["agent_update"].get("running", {}).get("progress_pct") == 70)
    assert _post(admin, node).status_code == 409               # уже обновляется

    node.a.close()                                             # агент перезапустился на новой версии
    node.connect("2.0+bbb", self_update=True)
    assert next(node.a.responses).command.id == c.id           # CP повторил незавершённую команду
    node.ack(c.id, pb.CommandAck.ACK_DONE)
    assert _wait(lambda: admin.get(f"/api/v1/operations/{c.id}").json()["status"] == "succeeded")
    n = _get(admin, node)
    assert n["agent_version"] == "2.0+bbb" and "agent_update" not in n
    assert _post(admin, node).status_code == 409               # версия та же


def test_rolled_back_shows_reason_and_can_retry(admin, app, node):
    _binary(app, "2.0+bbb")
    _post(admin, node)
    c = next(node.a.responses).command
    node.ack(c.id, pb.CommandAck.ACK_FAILED, "новая версия не заработала")
    assert _wait(lambda: "не заработала" in _get(admin, node)["agent_update"].get("error", ""))
    _binary(app, "2.1+ccc")                                    # вышла следующая — старая ошибка к ней не относится
    assert _get(admin, node)["agent_update"] == {"version": "2.1+ccc", "can": True}
    assert _post(admin, node).status_code == 202


def test_refusals(admin, app):
    _binary(app, "2.0+bbb")
    old = N(admin, app, "0.4.0+old")                           # не знает AGENT_UPDATE
    try:
        assert _get(admin, old)["agent_update"] == {"version": "2.0+bbb", "can": False}
        r = _post(admin, old)
        assert r.status_code == 409 and "вручную" in r.json()["error"]["message"]
        old.a.close()
        old.connect("0.5.0+x", self_update=False, self_update_note="агент запущен не службой systemd")
        assert _get(admin, old)["agent_update"]["note"] == "агент запущен не службой systemd"
        assert "systemd" in _post(admin, old).json()["error"]["message"]
        old.a.close()
        old.connect("0.5.0+x", self_update=True)
        app.state.db.execute("INSERT INTO operation (id, kind, status, payload, created_at_ms) VALUES ('w','weights_fetch',"
                             "'running',?,1)", (json.dumps({"node_id": old.id, "fetch": {}}),))
        r = _post(admin, old)
        assert r.status_code == 409 and r.json()["error"]["details"]["kind"] == "weights_fetch"
        app.state.db.execute("DELETE FROM operation WHERE id='w'")
        old.a.close()
        assert _wait(lambda: app.state.hub.self_update(old.id) is None)
        assert "не на связи" in _post(admin, old).json()["error"]["message"]
        app.state.auth.create_user("o", "operator-password-1", "operator")
        admin.cookies.clear()
        login(admin, "o", "operator-password-1")
        assert _post(admin, old).status_code == 403
    finally:
        old.close()


def test_fetch_only_named_file_and_only_for_live_nodes(admin, app, node):
    data = _binary(app, "2.0+bbb")
    sha = hashlib.sha256(data).hexdigest()
    with pytest.raises(grpc.RpcError) as e:
        list(node.stub.FetchAgent(pb.FetchAgentRequest(sha256="0" * 64)))
    assert e.value.code() == grpc.StatusCode.NOT_FOUND
    app.state.db.execute("UPDATE node SET revoked=1 WHERE id=?", (node.id,))
    with pytest.raises(grpc.RpcError) as e:
        list(node.stub.FetchAgent(pb.FetchAgentRequest(sha256=sha)))
    assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED


def test_models_stay_while_agent_restarts_then_operation_expires(admin, app, node):
    """Пока агент перезапускается, узел может стать offline — модели переносить нельзя; через 3 минуты — уже потеря узла."""
    con = app.state.db
    _binary(app, "2.0+bbb")
    oid = _post(admin, node).json()["id"]
    now = now_ms()
    mid = _create(admin).json()["id"]
    con.execute("UPDATE model SET status='serving', node_id=?, port=18000 WHERE id=?", (node.id, mid))
    con.execute("UPDATE node SET status='offline', last_seen_ms=? WHERE id=?", (now, node.id))
    rel = Relocator(con, lambda *_: {}, started_ms=now - 10_000_000)
    assert rel.mark_lost(now) == []
    con.execute("UPDATE operation SET created_at_ms=? WHERE id=?", (now - AGENT_UPDATE_LIMIT_MS - 1000, oid))
    StatusMonitor(con).tick()
    op = admin.get(f"/api/v1/operations/{oid}").json()
    assert op["status"] == "failed" and "не сообщил" in op["error"]
    con.execute("UPDATE node SET status='offline' WHERE id=?", (node.id,))
    assert rel.mark_lost(now) == [mid]


def test_binary_info_cache_and_broken_file(tmp_path):
    b = AgentBinary(tmp_path / "dgx-agent")
    assert b.info() is None and b.stream("x") is None
    b.path.write_text("не программа")
    b.path.chmod(0o755)
    assert b.info() is None
    b.path.unlink()
    b.path.write_text("#!/bin/sh\necho 3.0+c\n")
    b.path.chmod(0o755)
    assert b.info().version == "3.0+c" and b.info() is b.info()
