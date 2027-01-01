"""gRPC NodeChannel на :18443 (ADR-001 §7, protocol-mtls-grpc.md).

- mTLS: клиентский leaf обязан быть подписан CA CP; node_id берётся из SAN
  spiffe://dgx.local/node/{id}, а не из сообщений. Узел должен быть в реестре, сопряжён и не отозван.
- Connect: первое сообщение — Hello → Welcome; дальше heartbeat/телеметрия вверх, команды вниз.
- Монитор статусов: нет heartbeat heartbeat_degraded_s → degraded, heartbeat_offline_s → offline.
- RotateCredential: новый leaf на тот же node_id (вызывать на 80% TTL, пока текущий leaf валиден).
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from concurrent import futures
from dataclasses import dataclass, field

import grpc
from cryptography import x509

from .agentbin import AgentBinary
from .config import Settings
from .db import now_ms, setting, tx
from .errors import ApiError
from .nodeaddr import peer_ip
from .pb import agent_pb2 as pb
from .pb import agent_pb2_grpc as pb_grpc
from .pki import TRUST_DOMAIN, CertificateAuthority

log = logging.getLogger("dgx_cp.agent_channel")
_NODE_PREFIX = f"spiffe://{TRUST_DOMAIN}/node/"
_CLOSE = object()
PAIR_SLACK_MS = 5000    # время выпуска в сертификате — целые секунды и чуть раньше записи paired_at_ms


def peer_cert(context: grpc.ServicerContext) -> x509.Certificate | None:
    pems = context.auth_context().get("x509_pem_cert")
    return x509.load_pem_x509_certificate(pems[0]) if pems else None


def peer_node_id(context: grpc.ServicerContext) -> str | None:
    cert = peer_cert(context)
    if cert is None:
        return None
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return None
    ids = [u[len(_NODE_PREFIX):] for u in san.get_values_for_type(x509.UniformResourceIdentifier)
           if u.startswith(_NODE_PREFIX)]
    return ids[0] if len(ids) == 1 else None


@dataclass
class _Session:
    node_id: str
    outbox: queue.Queue = field(default_factory=queue.Queue)
    self_update: bool = False           # Hello: агент умеет обновлять себя
    self_update_note: str = ""          # …или почему нет


class Hub:
    """Живые сессии агентов и последняя телеметрия (история — Prometheus, ADR-001 §3)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}
        self.telemetry: dict[str, pb.TelemetryEvent] = {}

    def attach(self, s: _Session) -> None:
        with self._lock:
            old = self._sessions.get(s.node_id)
            self._sessions[s.node_id] = s
        if old:                     # новое подключение вытесняет старое
            old.outbox.put(_CLOSE)

    def detach(self, s: _Session) -> None:
        with self._lock:
            if self._sessions.get(s.node_id) is s:
                del self._sessions[s.node_id]

    def connected(self) -> set[str]:
        with self._lock:
            return set(self._sessions)

    def self_update(self, node_id: str) -> tuple[bool, str] | None:
        """Умеет ли подключённый агент обновлять себя и почему нет; None — узел не на связи."""
        with self._lock:
            s = self._sessions.get(node_id)
        return (s.self_update, s.self_update_note) if s else None

    def disconnect(self, node_id: str) -> None:
        with self._lock:
            s = self._sessions.pop(node_id, None)
        self.telemetry.pop(node_id, None)
        if s:
            s.outbox.put(_CLOSE)

    def send(self, node_id: str, msg: pb.ControlMessage) -> bool:
        with self._lock:
            s = self._sessions.get(node_id)
        if not s:
            return False
        s.outbox.put(msg)
        return True


class NodeChannel(pb_grpc.NodeChannelServicer):
    def __init__(self, con: sqlite3.Connection, ca: CertificateAuthority, hub: Hub, settings: Settings, dispatcher=None,
                 agent_binary: AgentBinary | None = None):
        self.con, self.ca, self.hub, self.settings, self.d = con, ca, hub, settings, dispatcher
        self.agent_binary = agent_binary
        # Активные обработчики Connect и их reader-потоки: при остановке CP соединение с БД закрывается только
        # после их выхода — gRPC не прерывает поток обработчика, а close() во время запроса другого потока — segfault.
        self._active = 0
        self._idle = threading.Condition()

    def _enter(self) -> None:
        with self._idle:
            self._active += 1

    def _leave(self) -> None:
        with self._idle:
            self._active -= 1
            self._idle.notify_all()

    def wait_idle(self, timeout: float) -> bool:
        with self._idle:
            return self._idle.wait_for(lambda: self._active == 0, timeout)

    def _allowed(self, context: grpc.ServicerContext) -> str | None:
        """node_id, если узел в allowlist и его сертификат выпущен в нынешнем сопряжении: после «Переподключить»
        прежние не принимаются. Одного отпечатка мало: соединение сутками живёт с сертификатом до ротации, ответ на
        ротацию мог потеряться, а реестр — вернуться из резервной копии; поэтому годится и время выпуска."""
        node_id = peer_node_id(context)
        if not node_id:
            return None
        r = self.con.execute("SELECT * FROM node WHERE id=?", (node_id,)).fetchone()
        if not r or r["revoked"] or r["paired_at_ms"] is None:
            return None
        cert = peer_cert(context)
        if self.ca.fingerprint(cert.public_key()) == r["device_fingerprint"]:
            return node_id
        return node_id if self.ca.issued_ms(cert) + PAIR_SLACK_MS > r["paired_at_ms"] else None

    # ── Connect ──────────────────────────────────────────────────────────
    def Connect(self, request_iterator, context):  # noqa: N802 — имя из proto
        self._enter()
        try:
            yield from self._connect(request_iterator, context)
        finally:
            self._leave()

    def _connect(self, request_iterator, context):
        node_id = self._allowed(context)
        if not node_id:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "узел не в allowlist")
        try:
            first = next(request_iterator)
        except StopIteration:
            return
        if first.WhichOneof("msg") != "hello":
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "первым сообщением должен быть Hello")
        h = first.hello
        if h.node_id and h.node_id != node_id:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "node_id в Hello не совпадает с сертификатом")
        caps, now = h.capabilities, now_ms()
        addr = peer_ip(context.peer())         # адрес движков узла (второй Spark), loopback — узел CP
        with tx(self.con):
            self.con.execute(
                "UPDATE node SET status='online', last_seen_ms=?, agent_version=?, gpu_capability=?,"
                " driver_version=?, mem_total_bytes=?, address=coalesce(?, address) WHERE id=?",
                (now, h.agent_version or None, caps.gpu_capability or None, caps.driver_version or None,
                 caps.mem_total_bytes or None, addr, node_id))
        sess = _Session(node_id, self_update=h.self_update, self_update_note=h.self_update_note[:300])
        self.hub.attach(sess)
        log.info("agent connected node=%s version=%s", node_id, h.agent_version)

        def reader() -> None:
            self._enter()
            try:
                for m in request_iterator:
                    self._on_message(node_id, m)
            except grpc.RpcError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("agent stream reader failed node=%s", node_id)
            finally:
                sess.outbox.put(_CLOSE)
                self._leave()

        threading.Thread(target=reader, name=f"agent-rx-{node_id[:8]}", daemon=True).start()
        try:
            yield pb.ControlMessage(welcome=pb.Welcome(
                accepted=True, cluster_id=setting(self.con, "cluster_id", "") or "",
                cp_node_id=setting(self.con, "cp_node_id", "") or "",
                telemetry_interval_s=int(setting(self.con, "heartbeat_interval_s", "5") or 5), ts_ms=now_ms()))
            if self.d:
                for e in h.environments:
                    self.d.on_env_status(node_id, e)
                self.d.reconcile(node_id, set(h.running_model_ids), "контейнер не найден после переподключения агента")
                self.d.flush(node_id)          # незавершённые команды — повторно (идемпотентны по id)
            while context.is_active():
                try:
                    item = sess.outbox.get(timeout=1.0)
                except queue.Empty:
                    continue
                if item is _CLOSE:
                    break
                yield item
        finally:
            self.hub.detach(sess)
            log.info("agent disconnected node=%s", node_id)

    def _on_message(self, node_id: str, m: pb.AgentMessage) -> None:
        kind = m.WhichOneof("msg")
        if kind in ("heartbeat", "telemetry"):
            if kind == "telemetry":
                self.hub.telemetry[node_id] = m.telemetry
            with tx(self.con):
                self.con.execute("UPDATE node SET last_seen_ms=?, status='online' WHERE id=? AND revoked=0",
                                 (now_ms(), node_id))
        if kind == "heartbeat" and self.d:
            self.d.reconcile(node_id, set(m.heartbeat.running_model_ids), "контейнер модели завершился")
        elif kind == "ack" and self.d:
            self.d.on_ack(node_id, m.ack)
        elif kind == "progress" and self.d:
            self.d.on_progress(node_id, m.progress)
        elif kind == "env_status" and self.d:
            self.d.on_env_status(node_id, m.env_status)
        elif kind == "model_logs" and self.d:
            self.d.on_logs(node_id, m.model_logs)
        elif kind == "net_result" and self.d:
            self.d.on_net(node_id, m.net_result)
        elif kind == "weights_inventory" and self.d:
            self.d.on_inventory(node_id, m.weights_inventory)

    # ── FetchAgent ───────────────────────────────────────────────────────
    def FetchAgent(self, request, context):  # noqa: N802
        """Бинарник агента для обновления (AGENT_UPDATE): узел из allowlist, файл — ровно названный в команде."""
        if not self._allowed(context):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "узел не в allowlist")
        chunks = self.agent_binary.stream(request.sha256) if self.agent_binary else None
        if chunks is None:
            context.abort(grpc.StatusCode.NOT_FOUND, "на CP уже другая версия агента — запустите обновление ещё раз")
        for c in chunks:
            yield pb.AgentChunk(data=c)

    # ── RotateCredential ─────────────────────────────────────────────────
    def RotateCredential(self, request, context):  # noqa: N802
        node_id = self._allowed(context)
        if not node_id or (request.node_id and request.node_id != node_id):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "узел не в allowlist")
        try:
            pub = self.ca.load_agent_key(request.public_key_pem)
        except ApiError as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, e.message)
        cert_pem, not_after = self.ca.issue_leaf(node_id, pub, self.settings.leaf_ttl_s)
        with tx(self.con):
            if not self._allowed(context):          # узел переподключили, пока выпускали сертификат
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "узел не в allowlist")
            self.con.execute("UPDATE node SET leaf_expires_ms=?, device_fingerprint=? WHERE id=?",
                             (not_after, self.ca.fingerprint(pub), node_id))
        return pb.RotateCredentialResponse(leaf_cert_pem=cert_pem, ca_bundle_pem=self.ca.ca_pem,
                                           expires_at_ms=not_after)


AGENT_UPDATE_LIMIT_MS = 180_000     # скачивание + 60 с ожидания связи на узле + возврат прежней версии


class StatusMonitor(threading.Thread):
    def __init__(self, con: sqlite3.Connection, period_s: float = 1.0, telemetry: dict | None = None):
        super().__init__(name="node-status", daemon=True)
        self.con, self.period, self.telemetry = con, period_s, telemetry
        self.stop_event = threading.Event()

    def tick(self) -> None:
        deg = int(setting(self.con, "heartbeat_degraded_s", "15") or 15) * 1000
        off = int(setting(self.con, "heartbeat_offline_s", "30") or 30) * 1000
        now = now_ms()
        with tx(self.con):
            self.con.execute("UPDATE node SET status='offline' WHERE status!='offline' AND "
                             "(last_seen_ms IS NULL OR last_seen_ms < ?)", (now - off,))
            self.con.execute("UPDATE node SET status='degraded' WHERE status='online' AND last_seen_ms < ?",
                             (now - deg,))
            # узел не вернулся после обновления агента: иначе операция висит «в процессе» и мешает повторить
            self.con.execute("UPDATE operation SET status='failed', finished_at_ms=?, error=? WHERE kind='agent_update'"
                             " AND status IN ('queued','running') AND created_at_ms < ?",
                             (now, f"узел не сообщил об итоге за {AGENT_UPDATE_LIMIT_MS // 1000} с",
                              now - AGENT_UPDATE_LIMIT_MS))
        if self.telemetry:
            # последняя телеметрия offline-узла — не текущая: без этого экспорт и графики рисовали её часами
            for (nid,) in self.con.execute("SELECT id FROM node WHERE status='offline'").fetchall():
                self.telemetry.pop(nid, None)

    def run(self) -> None:
        while not self.stop_event.wait(self.period):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("status monitor tick failed")


class ServerCert:
    """Серверный сертификат gRPC (30 дней) перевыпускается сам, когда до конца срока меньше недели: gRPC спрашивает
    fetcher при каждом новом TLS-рукопожатии, так что CP, работающий месяцами, не роняет агентов просроченным сертификатом."""
    RENEW_BEFORE_S = 7 * 86400

    def __init__(self, ca: CertificateAuthority, ttl_days: int = 30):
        self.ca, self.ttl_days = ca, ttl_days
        self.not_after = 0.0

    def config(self):
        key_pem, cert_pem = self.ca.issue_server(self.ttl_days)
        self.not_after = time.time() + self.ttl_days * 86400
        return grpc.ssl_server_certificate_configuration([(key_pem, cert_pem)], root_certificates=self.ca.ca_pem.encode())

    def due(self) -> bool:
        return time.time() > self.not_after - self.RENEW_BEFORE_S

    def fetch(self):
        if not self.due():
            return None
        log.info("gRPC server certificate renewed")
        return self.config()


def start_server(con: sqlite3.Connection, ca: CertificateAuthority, hub: Hub, settings: Settings,
                 address: str, dispatcher=None, agent_binary: AgentBinary | None = None) -> tuple[grpc.Server, int, NodeChannel]:
    cert = ServerCert(ca)
    # Каждый Connect держит поток; ≤2 узла в 1.0 (ADR-001 §5) + запас на RotateCredential и переподключения.
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix="grpc"),
                         options=[("grpc.keepalive_time_ms", 20000), ("grpc.keepalive_timeout_ms", 10000),
                                  ("grpc.http2.min_ping_interval_without_data_ms", 5000),
                                  ("grpc.keepalive_permit_without_calls", 1)])
    svc = NodeChannel(con, ca, hub, settings, dispatcher, agent_binary)
    pb_grpc.add_NodeChannelServicer_to_server(svc, server)
    # несколько адресов через запятую: 127.0.0.1:18443 (агент узла CP) + адрес прямого линка ко второму Spark
    # credentials gRPC — на каждый порт свои (один объект второй раз не принимается)
    # доп. адрес (линк) может отсутствовать при старте — CP поднимается на первом, пропуск — в лог
    port = 0
    for i, a in enumerate(x.strip() for x in address.split(",") if x.strip()):
        creds = grpc.dynamic_ssl_server_credentials(cert.config(), cert.fetch, require_client_authentication=True)
        try:
            p = server.add_secure_port(a, creds)
        except RuntimeError as e:
            if i == 0:
                raise
            log.warning("gRPC listen %s skipped: %s", a, e)
            continue
        if i == 0:
            port = p
    server.start()
    return server, port, svc
