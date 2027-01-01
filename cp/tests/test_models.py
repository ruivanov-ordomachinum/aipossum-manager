"""Модели: валидация, fit, start/stop через агентский канал (фейковый агент по mTLS)."""

import json
import time

import pytest

from dgx_cp.pb import agent_pb2 as pb
from dgx_cp.pb import agent_pb2_grpc as pb_grpc

from .test_agent_channel import Agent, _channel, _pair, _wait

GiB = 2**30
ORNITH = {
    "name": "ornith-1-5", "task": "chat_completions", "engine": "vllm:0.29-gb10",
    "weights": {"source_kind": "local", "local_path": "/home/rend/models/vllm/ornith-abl-dflash", "size_bytes": 21 * GiB},
    "context_length": 262144, "kv_cache_bytes": 18_000_000_000, "kv_cache_dtype": "fp8", "n_parallel": 8,
    "chat_template": "/home/rend/models/vllm/ornith-abl-dflash/chat_template-sharp.jinja",
    "speculative": {"model": "/home/rend/models/vllm/ornith-dflash2", "num_speculative_tokens": 4},
    "extra_args": ["--gpu-memory-utilization", "0.28", "--enable-auto-tool-choice", "--tool-call-parser", "qwen3_xml"],
    "mounts": [{"source": "/home/rend/vllm-patches/ornith/speculator.py",
                "target": "/opt/vllm/v1/worker/gpu/speculator.py"},
               {"source": "/home/rend/.cache/flashinfer", "target": "/root/.cache/flashinfer", "read_only": False}],
    "env": {"MAX_JOBS": "2", "NVCC_THREADS": "1"},
    "aliases": ["ornith-1.5"],
}


def _create(c, **over):
    return c.post("/api/v1/models", json={**ORNITH, **over})


def test_create_and_budget(admin):
    r = _create(admin)
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["status"] == "validated" and m["engine"] == "vllm:0.29-gb10"
    assert m["budget_bytes"] == 21 * GiB + 18_000_000_000 + 8 * GiB
    assert m["mounts"][1]["read_only"] is False and m["env"]["MAX_JOBS"] == "2"
    t = admin.get(f"/api/v1/models/{m['id']}/transitions").json()
    assert t[0]["to_status"] == "validated"
    assert admin.get("/api/v1/models/ornith-1-5").json()["id"] == m["id"]      # по имени тоже
    assert _create(admin).status_code == 409


@pytest.mark.parametrize("over,code", [
    ({"mounts": [{"source": "/etc", "target": "/x"}]}, 400),
    ({"mounts": [{"source": "/home/rend/models/../../etc", "target": "/x"}]}, 400),
    ({"mounts": [{"source": "/home/rend/models", "target": "/etc"}]}, 400),
    ({"env": {"HF_TOKEN": "x"}}, 400),
    ({"env": {"lower": "x"}}, 400),
    ({"extra_args": ["--port=9999"]}, 400),
    ({"engine": "vllm:9.9"}, 422),
    ({"weights": {"source_kind": "local", "local_path": "/root/w"}}, 400),
    ({"weights": {"source_kind": "hf", "hf": {"repo": "not-a-repo"}}}, 400),
    ({"weights": {"source_kind": "hf", "hf": {"repo": "a/b", "token_name": "nope"}}}, 422),
    ({"weights": {"source_kind": "url", "url": {"url": "ftp://x/y.gguf"}}}, 400),
    ({"weights": {"source_kind": "url", "url": {"url": "https://u:p@x/y"}}}, 400),
    ({"weights": {"source_kind": "url", "url": {"url": "https://x/y?token=abc"}}}, 400),
    ({"weights": {"source_kind": "url", "url": {"url": "https://x/y?access_token=abc"}}}, 400),
    ({"weights": {"source_kind": "url", "url": {"url": "https://x/y?Api-Key=abc"}}}, 400),
    ({"speculative": {"model": "/srv/draft"}}, 400),
])
def test_validation(admin, over, code):
    r = _create(admin, **over)
    assert r.status_code == code, r.text


def test_viewer_cannot_create(admin):
    admin.post("/api/v1/users", json={"username": "v", "password": "viewer-password-1", "role": "viewer"})
    admin.cookies.clear()
    admin.post("/api/v1/auth/login", json={"username": "v", "password": "viewer-password-1"})
    assert _create(admin).status_code == 403


def test_start_without_online_node(admin):
    mid = _create(admin).json()["id"]
    _pair(admin)
    assert admin.post(f"/api/v1/models/{mid}/start").status_code == 409


class Node:
    """Сопряжённый узел с подключённым фейковым агентом."""

    def __init__(self, admin, app, mem=128 * GiB, unmanaged=0, cap="", driver=""):
        self.node_id, key, p = _pair(admin)
        self.ch = _channel(app, key, p["cert_pem"], p["ca_pem"])
        self.agent = Agent(pb_grpc.NodeChannelStub(self.ch), self.node_id)
        self.agent.send(hello=pb.Hello(node_id=self.node_id, agent_version="t",
                                       capabilities=pb.Capabilities(mem_total_bytes=mem, gpu_capability=cap,
                                                                    driver_version=driver)))
        next(self.agent.responses)  # welcome
        self.agent.send(telemetry=pb.TelemetryEvent(node_id=self.node_id, mem_total=mem, mem_used_unmanaged=unmanaged))
        assert _wait(lambda: self.node_id in app.state.hub.telemetry)

    def command(self) -> pb.Command:
        return next(self.agent.responses).command

    def ack(self, cid, status, err=None):
        self.agent.send(ack=pb.CommandAck(command_id=cid, status=status, error=err))

    def close(self):
        self.agent.close()
        self.ch.close()


def _status(c, mid):
    return c.get(f"/api/v1/models/{mid}").json()["status"]


def test_start_stop_lifecycle(admin, app):
    mid = _create(admin).json()["id"]
    n = Node(admin, app, unmanaged=40 * GiB)            # прототип занимает ~40 ГиБ
    try:
        f = admin.get(f"/api/v1/models/{mid}/fit").json()
        assert f["verdict"] == "fit" and f["capacity_bytes"] == int(128 * GiB * 0.9)

        r = admin.post(f"/api/v1/models/{mid}/start")
        assert r.status_code == 202, r.text
        op = r.json()
        assert _status(admin, mid) == "queued"
        c = n.command()
        assert c.id == op["id"] and c.op == pb.Command.START_MODEL
        s = c.model
        assert s.serving_port == 18000 and s.image == "dgx-kit/vllm:0.29-gb10" and s.name == "ornith-1-5"
        assert s.kv_cache_bytes == 18_000_000_000 and s.context_length == 262144 and s.n_parallel == 8
        targets = {m.target: m for m in s.mounts}
        assert targets["/home/rend/models/vllm/ornith-abl-dflash"].read_only          # веса
        assert "/home/rend/models/vllm/ornith-dflash2" in targets                     # драфт speculative
        assert not targets["/root/.cache/flashinfer"].read_only
        assert dict(s.env) == {"MAX_JOBS": "2", "NVCC_THREADS": "1"}

        n.ack(c.id, pb.CommandAck.ACK_ACCEPTED)
        assert _wait(lambda: _status(admin, mid) == "loading")
        n.agent.send(progress=pb.CommandProgress(command_id=c.id, progress_pct=50, message="loading weights"))
        assert _wait(lambda: admin.get(f"/api/v1/models/{mid}").json().get("progress") ==
                     {"pct": 50, "message": "loading weights"})
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "serving")
        assert admin.get(f"/api/v1/operations/{c.id}").json()["status"] == "succeeded"
        m = admin.get(f"/api/v1/models/{mid}").json()
        assert m["serving_port"] == 18000 and m["node_ids"] == [n.node_id] and "progress" not in m
        assert admin.patch(f"/api/v1/models/{mid}", json={"n_parallel": 4}).status_code == 409
        assert admin.post(f"/api/v1/models/{mid}/start").status_code == 409

        n.agent.send(heartbeat=pb.Heartbeat(node_id=n.node_id, running_model_ids=[mid]))
        time.sleep(0.2)
        assert _status(admin, mid) == "serving"

        r = admin.post(f"/api/v1/models/{mid}/stop")
        assert r.status_code == 202
        c = n.command()
        assert c.op == pb.Command.STOP_MODEL and c.model_id == mid
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "stopped")
        reasons = [t["to_status"] for t in admin.get(f"/api/v1/models/{mid}/transitions").json()]
        assert reasons[:5] == ["stopped", "serving", "loading", "queued", "validated"]
    finally:
        n.close()


def test_start_failure_and_crash_detection(admin, app):
    mid = _create(admin).json()["id"]
    n = Node(admin, app)
    try:
        admin.post(f"/api/v1/models/{mid}/start")
        c = n.command()
        n.ack(c.id, pb.CommandAck.ACK_FAILED, pb.ErrorInfo(code="unprocessable", message="health timeout"))
        assert _wait(lambda: _status(admin, mid) == "error")
        assert "health timeout" in admin.get(f"/api/v1/models/{mid}").json()["error"]

        admin.post(f"/api/v1/models/{mid}/start")       # из error можно перезапустить
        c = n.command()
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "serving")
        port = admin.get(f"/api/v1/models/{mid}").json()["serving_port"]
        app.state.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('auto_restart_max', '2')")
        for i in (1, 2):                                 # контейнер упал → авто-рестарт на том же узле и порту (NF-3)
            n.agent.send(heartbeat=pb.Heartbeat(node_id=n.node_id, running_model_ids=[]))
            c = n.command()
            assert c.op == pb.Command.START_MODEL and c.model.serving_port == port
            assert _status(admin, mid) == "queued"
            tr = admin.get(f"/api/v1/models/{mid}/transitions").json()[0]
            assert tr["to_status"] == "queued" and f"попытка {i}/2" in tr["reason"]
            n.agent.send(heartbeat=pb.Heartbeat(node_id=n.node_id, running_model_ids=[]))   # start ещё не принят
            time.sleep(0.2)
            assert _status(admin, mid) == "queued"
            n.ack(c.id, pb.CommandAck.ACK_DONE)
            assert _wait(lambda: _status(admin, mid) == "serving")
        n.agent.send(heartbeat=pb.Heartbeat(node_id=n.node_id, running_model_ids=[]))   # третье падение — лимит
        assert _wait(lambda: _status(admin, mid) == "error")
        err = admin.get(f"/api/v1/models/{mid}").json()["error"]
        assert "завершился" in err and "лимит 2" in err
    finally:
        n.close()


def test_nofit(admin, app):
    mid = _create(admin).json()["id"]
    n = Node(admin, app, mem=128 * GiB, unmanaged=100 * GiB)
    try:
        assert admin.get(f"/api/v1/models/{mid}/fit").json()["verdict"] == "nofit"
        r = admin.post(f"/api/v1/models/{mid}/start")
        assert r.status_code == 422 and r.json()["error"]["details"]["fit"]["verdict"] == "nofit"
        assert _status(admin, mid) == "validated"
    finally:
        n.close()


def test_pending_command_resent_after_reconnect(admin, app):
    mid = _create(admin).json()["id"]
    n = Node(admin, app)
    admin.post(f"/api/v1/models/{mid}/start")
    first = n.command()
    n.close()                                            # агент отвалился, не ответив
    time.sleep(0.3)
    # при Hello после переподключения NodeChannel вызывает flush(node_id): незавершённая операция уходит повторно
    sent = []
    app.state.hub.send = lambda node_id, msg: sent.append((node_id, msg)) or True
    app.state.dispatcher.flush(n.node_id)
    assert [m.command.id for _, m in sent] == [first.id]


def test_env_install(admin, app):
    n = Node(admin, app)
    try:
        r = admin.post("/api/v1/engines/vllm/0.29-gb10/install", json={"node_ids": [n.node_id]})
        assert r.status_code == 202, r.text
        c = n.command()
        assert c.op == pb.Command.ENV_INSTALL and c.env.image == "dgx-kit/vllm:0.29-gb10" and c.env.source == "build"
        n.agent.send(env_status=pb.EnvironmentInfo(key=pb.EnvironmentKey(engine="vllm", version="0.29-gb10"),
                                                   image_digest="sha256:" + "a" * 64,
                                                   status=pb.EnvironmentInfo.INSTALLED, installed_at_ms=1))
        n.ack(c.id, pb.CommandAck.ACK_DONE)

        def ready():
            e = admin.get("/api/v1/engines/vllm/0.29-gb10").json()
            return e["status"] == "ready" and e["nodes"] == [n.node_id] and e["image_digest"].startswith("sha256:a")
        assert _wait(ready)
        assert {"vllm:0.30.0", "vllm:0.29-gb10"} <= {e["env_id"] for e in admin.get("/api/v1/engines").json()}

        # удаление: модель на окружении → 409; без моделей — ENV_REMOVE на узел, после ACK окружение не установлено
        m = _create(admin).json()
        r = admin.request("DELETE", "/api/v1/engines/vllm/0.29-gb10/uninstall")
        assert r.status_code == 409 and r.json()["error"]["details"]["models"] == ["ornith-1-5"]
        admin.delete(f"/api/v1/models/{m['id']}")
        r = admin.request("DELETE", "/api/v1/engines/vllm/0.29-gb10/uninstall")
        assert r.status_code == 202, r.text
        c = n.command()
        assert c.op == pb.Command.ENV_REMOVE and c.env.image == "dgx-kit/vllm:0.29-gb10"
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: admin.get("/api/v1/engines/vllm/0.29-gb10").json()["status"] == "created")
        assert "nodes" not in admin.get("/api/v1/engines/vllm/0.29-gb10").json() or \
            admin.get("/api/v1/engines/vllm/0.29-gb10").json()["nodes"] == []
    finally:
        n.close()


def test_env_install_failure_not_stuck_installing(admin, app):
    """Агент без доступа к docker.sock (свежий узел): окружение не висит в «installing», ошибка видна."""
    n = Node(admin, app)
    try:
        r = admin.post("/api/v1/engines/llama.cpp/cuda13/install", json={"node_ids": [n.node_id]})
        assert r.status_code == 202, r.text
        c = n.command()
        n.agent.send(env_status=pb.EnvironmentInfo(key=pb.EnvironmentKey(engine="llama.cpp", version="cuda13"),
                                                   status=pb.EnvironmentInfo.FAILED))
        n.ack(c.id, pb.CommandAck.ACK_FAILED, pb.ErrorInfo(code="unprocessable", message="permission denied"))
        assert _wait(lambda: admin.get("/api/v1/engines/llama.cpp/cuda13").json()["status"] == "error")
        e = admin.get("/api/v1/engines/llama.cpp/cuda13").json()
        assert "permission denied" in e["failed"][0]["error"]
    finally:
        n.close()


def test_late_start_ack_after_node_blip_reattaches(admin, app):
    """Узел «пропал» во время загрузки (модель → error без узла), потом вернулся и контейнер поднялся:
    модель снова serving на этом узле с портом, а не «serving без узла» (2026-12-08)."""
    from dgx_cp.db import tx
    from dgx_cp.models import transition
    mid = _create(admin).json()["id"]
    n = Node(admin, app)
    con = app.state.db
    try:
        admin.post(f"/api/v1/models/{mid}/start")
        c = n.command()
        n.ack(c.id, pb.CommandAck.ACK_ACCEPTED)
        assert _wait(lambda: _status(admin, mid) == "loading")
        port = admin.get(f"/api/v1/models/{mid}").json()["serving_port"]
        with tx(con):
            transition(con, mid, "error", "узел пропал во время загрузки", node_id=None, port=None)
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "serving")
        m = admin.get(f"/api/v1/models/{mid}").json()
        assert m["serving_port"] == port and m["node_ids"] == [n.node_id]
    finally:
        n.close()


def test_stop_model_active_without_node(admin, app):
    """«serving» без узла (старый рассинхрон) — Stop сбрасывает в stopped, а не 409."""
    from dgx_cp.db import tx
    from dgx_cp.models import transition
    mid = _create(admin).json()["id"]
    con = app.state.db
    with tx(con):
        transition(con, mid, "serving", "тест", node_id=None, port=None)
    r = admin.post(f"/api/v1/models/{mid}/stop")
    assert r.status_code == 202, r.text
    assert _status(admin, mid) == "stopped"


def test_model_logs(admin, app):
    import threading
    n = Node(admin, app)
    try:
        m = _create(admin).json()
        assert admin.get(f"/api/v1/models/{m['id']}/logs").status_code == 404      # не запускалась
        app.state.db.execute("UPDATE model SET node_id=? WHERE id=?", (n.node_id, m["id"]))

        def agent():
            c = n.command()
            assert c.op == pb.Command.MODEL_LOGS and c.model_id == m["id"] and c.log_tail == 200
            n.agent.send(model_logs=pb.ModelLogs(command_id=c.id, model_id=m["id"], found=True, text="INFO ok\n",
                                                 container_status="running", command="vllm serve /w --port 18000",
                                                 mounts=["/w:/w:ro"]))
            n.ack(c.id, pb.CommandAck.ACK_DONE)
        t = threading.Thread(target=agent)
        t.start()
        r = admin.get(f"/api/v1/models/{m['id']}/logs", params={"tail": 200})
        t.join()
        assert r.status_code == 200, r.text
        b = r.json()
        assert b["text"] == "INFO ok\n" and b["command"].startswith("vllm serve") and b["mounts"] == ["/w:/w:ro"]
    finally:
        n.close()


def _serve(admin, n, mid):
    assert admin.post(f"/api/v1/models/{mid}/start").status_code == 202
    c = n.command()
    n.ack(c.id, pb.CommandAck.ACK_DONE)
    assert _wait(lambda: _status(admin, mid) == "serving")


def test_restart_reload_same_node_and_port(admin, app):
    mid = _create(admin).json()["id"]
    assert admin.post(f"/api/v1/models/{mid}/restart").status_code == 409          # не запущена
    n = Node(admin, app)
    try:
        _serve(admin, n, mid)
        port = admin.get(f"/api/v1/models/{mid}").json()["serving_port"]
        r = admin.post(f"/api/v1/models/{mid}/restart")
        assert r.status_code == 202, r.text
        assert admin.post(f"/api/v1/models/{mid}/reload").status_code == 409         # уже идёт операция
        c = n.command()
        assert c.op == pb.Command.STOP_MODEL and c.id == r.json()["id"]
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        c2 = n.command()                                                              # start — сам, после stop
        assert c2.op == pb.Command.START_MODEL and c2.model.serving_port == port
        assert _status(admin, mid) == "queued"
        assert admin.get(f"/api/v1/operations/{c.id}").json()["result"] == {"start_operation_id": c2.id}
        n.ack(c2.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "serving")
        statuses = [t["to_status"] for t in admin.get(f"/api/v1/models/{mid}/transitions").json()]
        assert "stopped" not in statuses                                              # шлюз модель не терял

        assert admin.post(f"/api/v1/models/{mid}/reload").status_code == 202
        c = n.command()
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        n.ack(n.command().id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "serving")
        reasons = [t["reason"] for t in admin.get(f"/api/v1/models/{mid}/transitions").json()]
        assert any(x.startswith("перезагрузка") for x in reasons)
    finally:
        n.close()


def test_stopping_is_visible_until_the_agent_confirms(admin, app):
    """Остановка и перезапуск идут до полуминуты, статус всё это время serving — страница узнаёт о них из stopping."""
    mid = _create(admin).json()["id"]
    url = f"/api/v1/models/{mid}"
    stopping = lambda: admin.get(url).json().get("stopping")                          # noqa: E731
    n = Node(admin, app)
    try:
        _serve(admin, n, mid)
        assert stopping() is None
        op = admin.post(f"{url}/restart").json()
        assert stopping() == {"action": "restart", "since_ms": op["created_at_ms"]}
        assert admin.get("/api/v1/models").json()[0]["stopping"]["action"] == "restart"
        n.ack(n.command().id, pb.CommandAck.ACK_DONE)
        c = n.command()
        assert stopping() is None and _status(admin, mid) == "queued"                  # дальше виден ход запуска
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "serving")

        op = admin.post(f"{url}/stop").json()
        assert stopping()["action"] == "stop"
        assert admin.post(f"{url}/stop").json()["id"] == op["id"]                      # второе нажатие — та же операция
        n.ack(n.command().id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "stopped") and stopping() is None
    finally:
        n.close()


def test_stop_during_restart_keeps_the_model_stopped(admin, app):
    mid = _create(admin).json()["id"]
    n = Node(admin, app)
    try:
        _serve(admin, n, mid)
        op = admin.post(f"/api/v1/models/{mid}/restart").json()
        assert admin.post(f"/api/v1/models/{mid}/stop").json()["id"] == op["id"]
        assert admin.get(f"/api/v1/models/{mid}").json()["stopping"]["action"] == "stop"
        n.ack(n.command().id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, mid) == "stopped")
        last = admin.get(f"/api/v1/models/{mid}/transitions").json()
        assert not any(t["to_status"] == "queued" and t["reason"].startswith("перезапуск") for t in last)
    finally:
        n.close()


def test_batch(admin, app):
    a = _create(admin).json()["id"]
    b = _create(admin, name="second").json()["id"]
    assert admin.post("/api/v1/models/batch", json={"action": "start", "model_ids": [a, "ghost"]}).status_code == 400
    assert admin.post("/api/v1/models/batch", json={"action": "start", "model_ids": []}).status_code == 400
    n = Node(admin, app, mem=512 * GiB)
    try:
        r = admin.post("/api/v1/models/batch", json={"action": "start", "model_ids": [a, b, a]})
        assert r.status_code == 202, r.text
        op = r.json()
        assert op["kind"] == "batch" and op["status"] == "succeeded" and op["result"]["submitted"] == 2
        assert [x["model_id"] for x in op["result"]["items"]] == [a, b]
        for _ in range(2):
            n.ack(n.command().id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, a) == "serving" and _status(admin, b) == "serving")
        r = admin.post("/api/v1/models/batch", json={"action": "start", "model_ids": [a]}).json()
        assert r["status"] == "failed" and r["result"]["items"][0]["error"] == "conflict"
        r = admin.post("/api/v1/models/batch", json={"action": "stop", "model_ids": [a, b]}).json()
        assert r["result"]["submitted"] == 2
        for _ in range(2):
            n.ack(n.command().id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, a) == "stopped" and _status(admin, b) == "stopped")
    finally:
        n.close()


def test_compat_gate(admin, app):
    """RT-18: образ под sm_121 на узле с другой архитектурой / старым драйвером не запускается — 422 с причиной."""
    from dgx_cp.models import compat_problems
    node = {"gpu_capability": "12.1", "driver_version": "580.178.04"}
    vllm030 = {"cuda_min": "13.0", "gpu_capability": "12.1", "driver_min": "580"}
    assert compat_problems(vllm030, node) == [] and compat_problems(None, node) == []
    assert compat_problems(vllm030, {"gpu_capability": None, "driver_version": None}) == []      # нет данных
    assert "sm_121" in compat_problems(vllm030, {**node, "gpu_capability": "9.0"})[0]
    assert len(compat_problems(vllm030, {**node, "driver_version": "570.86"})) == 2         # driver_min и CUDA 13
    assert compat_problems({"gpu_capability": "12.0"}, node) == []                         # 12.1 ≥ 12.0, тот же major

    mid = _create(admin).json()["id"]
    n = Node(admin, app, cap="9.0", driver="580.1")
    try:
        r = admin.post(f"/api/v1/models/{mid}/start")
        assert r.status_code == 422 and "sm_121" in json.dumps(r.json(), ensure_ascii=False)
        assert _status(admin, mid) == "validated"
    finally:
        n.close()


def test_delete_with_history(admin, app):
    """Модель с журналом запросов, снятой публикацией и алертом удаляется (раньше FOREIGN KEY → 500)."""
    con, mid = app.state.db, _create(admin).json()["id"]
    assert admin.post("/api/v1/gateway/models", json={"model_id": mid, "name": "ornith"}).status_code == 201
    assert admin.delete(f"/api/v1/models/{mid}").status_code == 409          # опубликована — сначала снять
    assert admin.delete("/api/v1/gateway/models/ornith").status_code in (200, 204)
    con.execute("INSERT OR IGNORE INTO gateway_model(name, model_id, published, updated_at_ms) VALUES('old', ?, 0, 0)",
                (mid,))
    con.execute("INSERT INTO model_request(ts_ms, request_id, model_id, status) VALUES(1, 'r1', ?, 'ok')", (mid,))
    con.execute("INSERT INTO alert_event(id, severity, metric, value, threshold, model_id, started_at_ms) "
                "VALUES('a1', 'warning', 'ttft_p95_ms', 1, 1, ?, 1)", (mid,))
    r = admin.delete(f"/api/v1/models/{mid}")
    assert r.status_code == 202, r.text
    assert admin.get(f"/api/v1/models/{mid}").status_code == 404
    for t in ("model_request", "gateway_model", "model_weights", "model_status_event"):
        assert con.execute(f"SELECT count(*) FROM {t} WHERE model_id=?", (mid,)).fetchone()[0] == 0, t  # noqa: S608
    assert con.execute("SELECT model_id FROM alert_event WHERE id='a1'").fetchone()[0] is None


def test_comfyui_model(admin, app):
    """ComfyUI — «модель» движка comfyui: резерв памяти вместо весов, каталоги установки ComfyUI с хоста."""
    n = Node(admin, app)
    try:
        r = admin.post("/api/v1/engines/comfyui/0.9.2-gb10.1/install",
                       json={"node_ids": [n.node_id], "image": "dgx-kit/comfyui:0.9.2-gb10.1", "source": "build"})
        assert r.status_code == 202, r.text
        c = n.command()
        n.agent.send(env_status=pb.EnvironmentInfo(key=pb.EnvironmentKey(engine="comfyui", version="0.9.2-gb10.1"),
                                                   status=pb.EnvironmentInfo.INSTALLED))
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        comfy = {"name": "comfy", "task": "chat_completions", "engine": "comfyui:0.9.2-gb10.1",
                 "weights": {"source_kind": "local", "size_bytes": 32 * GiB}}
        r = admin.post("/api/v1/models", json=comfy)
        assert r.status_code == 422 and "каталог моделей ComfyUI" in r.text        # каталог ещё не задан
        admin.put("/api/v1/weights/comfy", json={"models_dir": "/home/rend/comfiUI/ComfyUI/models"})
        n.command()                                                               # опись после смены каталога
        assert admin.post("/api/v1/models", json={**comfy, "weights": {"source_kind": "local", "size_bytes": 1}}
                          ).status_code == 400                                    # резерв < 1 GiB
        assert admin.post("/api/v1/models", json={**comfy, "extra_args": ["--enable-manager"]}).status_code == 400
        assert admin.post("/api/v1/models", json={**comfy, "name": "mcp"}).status_code == 400  # путь MCP-сервера
        m = admin.post("/api/v1/models", json=comfy).json()
        assert m["weights"]["local_path"] == "/home/rend/comfiUI/ComfyUI/models" and m["budget_bytes"] == 32 * GiB

        r = admin.post(f"/api/v1/models/{m['id']}/start")
        assert r.status_code == 202, r.text
        c = n.command()
        while c.op != pb.Command.START_MODEL:
            c = n.command()
        t = {x.target: x for x in c.model.mounts}
        assert t["/opt/ComfyUI/models"].source == "/home/rend/comfiUI/ComfyUI/models" and t["/opt/ComfyUI/models"].read_only
        assert t["/opt/ComfyUI/output"].source == "/home/rend/comfiUI/ComfyUI/output" and not t["/opt/ComfyUI/output"].read_only
        assert "/home/rend/comfiUI/ComfyUI/models" not in t and c.model.budget_bytes == 32 * GiB
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: _status(admin, m["id"]) == "serving")
        # не LLM: ни шлюза, ни чата, ни бенчмарка, ни скрейпа /metrics
        assert admin.post("/api/v1/gateway/models", json={"name": "comfy", "model_id": m["id"]}).status_code == 422
        assert admin.post(f"/api/v1/models/{m['id']}/chat", json={"messages": [{"role": "user", "content": "hi"}]}
                          ).status_code == 422
        assert admin.post(f"/api/v1/models/{m['id']}/bench", json={}).status_code == 422
        from dgx_cp.metrics import sd_targets
        assert not [x for x in sd_targets(app.state.db) if x["labels"]["model_id"] == m["id"]]
    finally:
        n.close()


def test_env_install_progress_and_cancel(admin, app):
    """Прогресс установки виден в /engines; «Отменить» шлёт агенту CancelCommand, итог — как у неудачи."""
    n = Node(admin, app)
    try:
        assert admin.post("/api/v1/engines/vllm/0.30.0/install", json={"node_ids": [n.node_id]}).status_code == 202
        c = n.command()
        n.ack(c.id, pb.CommandAck.ACK_ACCEPTED)
        n.agent.send(progress=pb.CommandProgress(command_id=c.id, progress_pct=40,
                                                 message="docker pull: слоёв 5/14 · 9.1 / 24.0 ГиБ · 85 МБ/с"))

        def installing():
            e = admin.get("/api/v1/engines/vllm/0.30.0").json()
            i = (e.get("installing") or [{}])[0]
            return e["status"] == "installing" and i.get("progress_pct") == 40 and i.get("progress_ms") \
                and i["node_id"] == n.node_id and "5/14" in i["message"] and i["operation_id"] == c.id
        assert _wait(installing)
        assert admin.post(f"/api/v1/operations/{c.id}/cancel", json={"reason": "завис"}).json()["status"] == "running"
        msg = next(n.agent.responses)
        assert msg.cancel.command_id == c.id and msg.cancel.reason.startswith("завис")
        n.agent.send(env_status=pb.EnvironmentInfo(key=pb.EnvironmentKey(engine="vllm", version="0.30.0"),
                                                   status=pb.EnvironmentInfo.FAILED))
        n.ack(c.id, pb.CommandAck.ACK_FAILED, pb.ErrorInfo(code="internal", message="отменено: завис (admin)"))

        def failed():
            e = admin.get("/api/v1/engines/vllm/0.30.0").json()
            return e["status"] == "error" and "installing" not in e and "отменено" in (e.get("failed") or [{}])[0]["error"]
        assert _wait(failed)
        assert admin.post(f"/api/v1/operations/{c.id}/cancel").status_code == 409      # уже завершена

        # в очереди на узле не в сети — отмена сразу, без агента
        n.close()
        from dgx_cp.db import tx
        with tx(app.state.db):
            app.state.db.execute("UPDATE environment SET status='installing' WHERE key='vllm:0.30.0'")
            oid = app.state.dispatcher.submit("env_install", n.node_id, {"engine": "vllm", "version": "0.30.0"})
        assert admin.post(f"/api/v1/operations/{oid}/cancel").json()["status"] == "cancelled"
        assert admin.get("/api/v1/engines/vllm/0.30.0").json()["status"] == "error"
    finally:
        n.close()


def test_parallel_starts_get_different_ports(admin, app, monkeypatch):
    from dgx_cp.routes import models as rm

    from .racing import both, meet
    n = Node(admin, app)
    try:
        ids = [_create(admin, name=x, aliases=[], kv_cache_bytes=GiB).json()["id"] for x in ("a-model", "b-model")]
        monkeypatch.setattr(rm, "_alloc", meet(rm._alloc))
        rows = [rm.get_model(app.state.db, i) for i in ids]
        ops = both(*(lambda r=r: rm.start_model(app.state, r, None) for r in rows))
        assert sorted(o["payload"]["port"] for o in ops) == [18000, 18001]
    finally:
        n.close()


def test_parallel_starts_of_one_model_start_it_once(admin, app, monkeypatch):
    from dgx_cp.errors import ApiError
    from dgx_cp.routes import models as rm

    from .racing import both, meet
    n = Node(admin, app)
    try:
        m = rm.get_model(app.state.db, _create(admin).json()["id"])
        monkeypatch.setattr(rm, "_alloc", meet(rm._alloc))
        res = both(*[lambda: rm.start_model(app.state, m, None)] * 2)
        assert [x.code for x in res if isinstance(x, ApiError)] == ["conflict"], res
        assert app.state.db.execute("SELECT count(*) FROM operation WHERE kind='start'").fetchone()[0] == 1
    finally:
        n.close()


def test_env_install_on_offline_node_changes_nothing(admin, app):
    node_id, _, _ = _pair(admin)
    con = app.state.db
    before = [tuple(r) for r in con.execute("SELECT key, status, image FROM environment ORDER BY key")]
    for v, image in (("0.29-gb10", "other/image:1"), ("9.9-new", "some/image:9")):
        r = admin.post(f"/api/v1/engines/vllm/{v}/install", json={"node_ids": [node_id], "image": image})
        assert r.status_code == 409, r.text
    assert [tuple(r) for r in con.execute("SELECT key, status, image FROM environment ORDER BY key")] == before
