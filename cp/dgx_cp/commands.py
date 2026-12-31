"""Команды агенту = операции (B13): id операции = Command.id; идемпотентны, повторяются после переподключения.

Жизненный цикл: operation queued → (ACK accepted) running → (ACK done/failed) succeeded/failed.
Побочные эффекты на модель: start → loading → serving | error; stop → stopped.
Авто-рестарт (NF-3): serving-модель, контейнер которой пропал не по команде, перезапускается на том же узле и порту
(queued — шлюз её не теряет и не перезапускается) не больше settings.auto_restart_max раз за auto_restart_window_s;
дальше — error. Перегретый узел модель не поднимает (термо-политика).
"""

from __future__ import annotations

import json
import logging
import sqlite3

from .agent_channel import Hub
from .db import now_ms, setting, tx
from .errors import ApiError
from .hf import cache_dir, comfy_dir, endpoint, token_id_by_name, token_value
from .models import ACTIVE, allowed_roots, get_model, model_spec, transition
from .pb import agent_pb2 as pb
from .routes.operations import insert_op

log = logging.getLogger("dgx_cp.commands")

_OPS = {"start": pb.Command.START_MODEL, "stop": pb.Command.STOP_MODEL, "drain": pb.Command.DRAIN,
        "env_install": pb.Command.ENV_INSTALL, "env_remove": pb.Command.ENV_REMOVE,
        "weights_scan": pb.Command.WEIGHTS_SCAN, "weights_fetch": pb.Command.WEIGHTS_FETCH,
        "weights_delete": pb.Command.WEIGHTS_DELETE, "logs": pb.Command.MODEL_LOGS, "net": pb.Command.NET,
        "agent_update": pb.Command.AGENT_UPDATE}
NET_FIELDS = ("action", "device", "ssid", "method", "address", "gateway", "dns", "rollback_s", "checkpoint", "force",
              "client_ip")


class Dispatcher:
    AUTO_RESTART = "авто-рестарт после падения"

    def __init__(self, con: sqlite3.Connection, hub: Hub):
        self.con, self.hub = con, hub
        self.thermal = None              # ThermalPolicy (app): перегретый узел — без авто-рестарта
        self.cipher = None               # hf.Cipher (app): HF-токен модели в команду START
        self.image_links = None          # envimage.ImageLinks (app): образ source=build копией с CP
        self.net_secrets: dict[str, str] = {}   # id операции net → пароль Wi-Fi: только в памяти, не в реестре

    def _restarts_left(self, model_id: str) -> tuple[int, int]:
        """→ (сколько авто-рестартов уже было в окне, максимум)."""
        mx = int(setting(self.con, "auto_restart_max", "3") or 3)
        win = int(float(setting(self.con, "auto_restart_window_s", "600") or 600) * 1000)
        n = self.con.execute("SELECT count(*) FROM model_status_event WHERE model_id=? AND ts_ms>=? AND reason LIKE ?",
                             (model_id, now_ms() - win, self.AUTO_RESTART + "%")).fetchone()[0]
        return n, mx

    # ── отправка ─────────────────────────────────────────────────────────
    def _command(self, op: sqlite3.Row) -> pb.Command:
        p = json.loads(op["payload"])
        c = pb.Command(id=op["id"], op=_OPS[op["kind"]], ts_ms=now_ms(), model_id=p.get("model_id", ""))
        if op["kind"] == "start":
            m = get_model(self.con, p["model_id"])
            c.model.CopyFrom(model_spec(self.con, m, p["port"], self.cipher))
        elif op["kind"] == "env_remove":
            c.env.CopyFrom(pb.EnvInstallSpec(key=pb.EnvironmentKey(engine=p["engine"], version=p["version"]),
                                             image=p["image"]))
        elif op["kind"] == "env_install":
            c.env.CopyFrom(pb.EnvInstallSpec(key=pb.EnvironmentKey(engine=p["engine"], version=p["version"]),
                                             image=p["image"], source=p.get("source", "pull"),
                                             expected_digest=p.get("expected_digest", ""), force=p.get("force", False)))
            if p.get("source") == "build" and self.image_links is not None:
                c.env.image_url = (f"/api/v1/engines/{p['engine']}/{p['version']}/image"
                                   f"?t={self.image_links.issue(p['image'])}")
        elif op["kind"] == "net":
            c.net.CopyFrom(pb.NetOp(**{k: p[k] for k in NET_FIELDS if k in p}, psk=self.net_secrets.get(op["id"], "")))
        elif op["kind"] == "agent_update":
            c.update.CopyFrom(pb.AgentUpdateSpec(version=p["to"], sha256=p["sha256"], size_bytes=p["size"]))
        elif op["kind"] == "logs":
            c.log_tail = int(p.get("tail", 500))
        elif op["kind"].startswith("weights_"):
            w = pb.WeightsOp(roots=allowed_roots(self.con), cache_dir=cache_dir(self.con), path=p.get("path", ""),
                             comfy_dir=comfy_dir(self.con))
            if op["kind"] == "weights_fetch":
                f = p["fetch"]          # токен — по имени, расшифровывается только при отправке
                src = f["url"] if f["source_kind"] == "url" else endpoint()
                tid = token_id_by_name(self.con, f.get("token_name"), src)
                w.fetch.CopyFrom(pb.WeightsSpec(
                    source_kind=f["source_kind"], local_path=f["path"], hf_repo=f.get("repo", ""),
                    hf_file=f.get("file", ""), hf_revision=f.get("revision", ""), hf_mode=f.get("mode", ""),
                    url=f.get("url", ""), sha256=f.get("sha256", ""), size_bytes=f.get("size_bytes", 0),
                    hf_token=token_value(self.con, self.cipher, tid, src) if self.cipher and tid else ""))
            c.weights.CopyFrom(w)
        return c

    def submit(self, kind: str, node_id: str, payload: dict) -> str:
        """Вызывать внутри tx(): создаёт операцию; отправка — flush() после commit."""
        return insert_op(self.con, kind, {**payload, "node_id": node_id})

    def flush(self, node_id: str, op_id: str | None = None) -> None:
        """Отправить незавершённые операции узла (одну — после submit, все — при переподключении агента)."""
        rows = self.con.execute(
            "SELECT * FROM operation WHERE status IN ('queued','running') AND json_extract(payload,'$.node_id')=?"
            " AND (? IS NULL OR id=?) ORDER BY created_at_ms", (node_id, op_id, op_id)).fetchall()
        for op in rows:
            try:
                self.hub.send(node_id, pb.ControlMessage(command=self._command(op)))
            except Exception as e:  # noqa: BLE001 — модель удалили и т.п.
                log.warning("command %s not sent: %s", op["id"], e)

    # ── ответы агента ────────────────────────────────────────────────────
    def on_ack(self, node_id: str, a: pb.CommandAck) -> None:
        op = self.con.execute("SELECT * FROM operation WHERE id=?", (a.command_id,)).fetchone()
        if not op or op["status"] in ("succeeded", "failed", "cancelled"):
            return
        p = json.loads(op["payload"])
        if p.get("node_id") != node_id:
            log.warning("ack %s from foreign node %s", a.command_id, node_id)
            return
        model_id, kind, now = p.get("model_id"), op["kind"], now_ms()
        if a.status != pb.CommandAck.ACK_ACCEPTED:
            self.net_secrets.pop(op["id"], None)
        err = f"{a.error.code}: {a.error.message}" if a.HasField("error") else None
        follow = None
        # ответ на запуск, который CP уже списал (узел считался потерянным → error, модель остановили…): статус
        # модели не трогаем, а поднявшийся контейнер гасим. Иначе «serving» без узла и порта — ни стоп, ни рестарт
        # (2026-12-08, Qwen4 на gx10-0a1b)
        cur = self.con.execute("SELECT status, node_id FROM model WHERE id=?", (model_id,)).fetchone() \
            if kind == "start" and model_id else None
        stale = kind == "start" and (not cur or cur["node_id"] != node_id or cur["status"] not in ("queued", "loading"))
        with tx(self.con):
            if stale and a.status != pb.CommandAck.ACK_ACCEPTED:
                self.con.execute("UPDATE operation SET status=?, error=coalesce(?, error), finished_at_ms=? WHERE id=?",
                                 ("failed" if a.status == pb.CommandAck.ACK_FAILED else "cancelled", err, now, op["id"]))
                lost = cur and cur["status"] == "error" and not cur["node_id"]
                if a.status == pb.CommandAck.ACK_DONE and lost:
                    # узел «пропадал» во время загрузки (короткий разрыв связи), а контейнер поднялся — возвращаем
                    self.con.execute("UPDATE operation SET status='succeeded' WHERE id=?", (op["id"],))
                    transition(self.con, model_id, "serving", f"health OK — узел {node_id} вернулся, модель на нём",
                               node_id=node_id, port=p.get("port"), error_message=None)
                elif a.status == pb.CommandAck.ACK_DONE:
                    follow = self.submit("stop", node_id, {"model_id": model_id, "stray": True})
                    log.warning("узел %s: запуск %s завершился после отмены — stop лишнего контейнера", node_id, model_id)
            elif stale:
                self.con.execute("UPDATE operation SET status='running', started_at_ms=? WHERE id=? AND status='queued'",
                                 (now, op["id"]))
            elif a.status == pb.CommandAck.ACK_ACCEPTED:
                self.con.execute("UPDATE operation SET status='running', started_at_ms=? WHERE id=? AND status='queued'",
                                 (now, op["id"]))
                if kind == "start":
                    transition(self.con, model_id, "loading", "агент принял запуск")
            elif a.status == pb.CommandAck.ACK_DONE:
                self.con.execute("UPDATE operation SET status='succeeded', finished_at_ms=? WHERE id=?", (now, op["id"]))
                if kind == "start":
                    transition(self.con, model_id, "serving", "health OK", error_message=None)
                    self.con.execute("UPDATE model_weights SET downloaded_at_ms=? WHERE model_id=?"
                                     " AND source_kind!='local' AND downloaded_at_ms IS NULL", (now, model_id))
                elif kind == "stop" and p.get("then") == "start":     # restart/reload: тот же узел и порт
                    hot = self.thermal.blocked(node_id) if self.thermal else None
                    if hot:
                        transition(self.con, model_id, "stopped", f"{p['reason']}: узел перегрет, запуск отменён ({hot})",
                                   node_id=None, port=None)
                    else:
                        transition(self.con, model_id, "queued", f"{p['reason']} на узле {node_id}")
                        follow = self.submit("start", node_id, {"model_id": model_id, "port": p["port"]})
                        self.con.execute("UPDATE operation SET result=? WHERE id=?",
                                         (json.dumps({"start_operation_id": follow}), op["id"]))
                elif kind == "stop" and not p.get("stray"):
                    transition(self.con, model_id, "stopped", p.get("reason", "остановлена"), node_id=None, port=None)
                elif kind == "env_remove":
                    row = self.con.execute("SELECT id FROM environment WHERE engine=? AND version=?",
                                           (p["engine"], p["version"])).fetchone()
                    if row:
                        self.con.execute("DELETE FROM environment_node WHERE env_id=? AND node_id=?", (row["id"], node_id))
                        if not self.con.execute("SELECT 1 FROM environment_node WHERE env_id=?", (row["id"],)).fetchone():
                            self.con.execute("UPDATE environment SET status='created' WHERE id=?", (row["id"],))
                elif kind == "drain":
                    for m in self.con.execute(f"SELECT id FROM model WHERE node_id=? AND status IN {ACTIVE}",  # noqa: S608
                                              (node_id,)).fetchall():
                        transition(self.con, m["id"], "stopped", "drain узла", node_id=None, port=None)
            elif a.status == pb.CommandAck.ACK_FAILED:
                self.con.execute("UPDATE operation SET status='failed', error=?, finished_at_ms=? WHERE id=?",
                                 (err, now, op["id"]))
                if kind == "start":
                    transition(self.con, model_id, "error", err or "запуск не удался", error_message=err,
                               node_id=None, port=None)
                elif kind == "stop" and not p.get("stray"):
                    self.con.execute("UPDATE model SET error_message=? WHERE id=?", (err, model_id))
                elif kind == "env_install":                # иначе окружение навсегда «installing» в списке
                    self._settle_env(p["engine"], p["version"], op["id"])
                elif kind == "env_remove":                 # образ занят и т.п. — окружение остаётся установленным
                    self.con.execute("UPDATE environment_node SET status='installed' WHERE node_id=? AND env_id="
                                     "(SELECT id FROM environment WHERE engine=? AND version=?)",
                                     (node_id, p["engine"], p["version"]))
        if follow:
            self.flush(node_id, follow)

    def on_progress(self, node_id: str, pr: pb.CommandProgress) -> None:
        with tx(self.con):
            self.con.execute(
                "UPDATE operation SET result=json_set(coalesce(result,'{}'),'$.progress_pct',?,'$.message',?,"
                "'$.progress_ms',?) WHERE id=? AND status IN ('queued','running') AND json_extract(payload,'$.node_id')=?",
                (pr.progress_pct, pr.message, now_ms(), pr.command_id, node_id))

    def on_logs(self, node_id: str, lg: pb.ModelLogs) -> None:
        res = {"found": lg.found, "text": lg.text[-512 * 1024:], "container_status": lg.container_status,
               "command": lg.command, "mounts": list(lg.mounts), "started_at": lg.started_at}
        with tx(self.con):
            self.con.execute("UPDATE operation SET result=? WHERE id=? AND kind='logs'"
                             " AND json_extract(payload,'$.node_id')=?", (json.dumps(res), lg.command_id, node_id))

    def on_net(self, node_id: str, r: pb.NetResult) -> None:
        with tx(self.con):
            self.con.execute("UPDATE operation SET result=? WHERE id=? AND kind='net'"
                             " AND json_extract(payload,'$.node_id')=?", (r.json, r.command_id, node_id))

    def on_inventory(self, node_id: str, inv: pb.WeightsInventory) -> None:
        """Опись весов узла заменяет прежнюю целиком."""
        with tx(self.con):
            self.con.execute("DELETE FROM weights_entry WHERE node_id=?", (node_id,))
            self.con.executemany(
                "INSERT OR REPLACE INTO weights_entry (node_id, path, kind, format, size_bytes, complete, mtime_ms,"
                " repo, revision, scanned_at_ms, gguf_files, category) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [(node_id, e.path, e.kind, e.format or None, e.size_bytes, int(e.complete), e.mtime_ms or None,
                  e.repo or None, e.revision or None, inv.scanned_at_ms,
                  json.dumps(list(e.gguf_files)) if e.gguf_files else None, e.category or None) for e in inv.entries])
            wfs = [{"name": w.name, "uses": list(w.uses),
                    "models": [{"name": m.name, "directory": m.directory, "url": m.url} for m in w.models]}
                   for w in inv.comfy_workflows]
            self.con.execute("INSERT INTO weights_scan (node_id, scanned_at_ms, truncated, comfy_workflows)"
                             " VALUES (?,?,?,?) ON CONFLICT(node_id) DO UPDATE SET scanned_at_ms=excluded.scanned_at_ms,"
                             " truncated=excluded.truncated, comfy_workflows=excluded.comfy_workflows",
                             (node_id, inv.scanned_at_ms, int(inv.truncated), json.dumps(wfs) if wfs else None))

    CANCELLABLE = ("env_install", "weights_fetch")

    def cancel(self, op_id: str, reason: str) -> None:
        """Отменить долгую операцию (установка окружения, скачивание весов). Идёт на узле в сети — агент прерывает
        её и отвечает ACK_FAILED «отменено: …» (дальше — как обычная неудача). Ещё в очереди или узел не в сети —
        операция отменяется сразу и при переподключении агенту не уходит."""
        op = self.con.execute("SELECT * FROM operation WHERE id=?", (op_id,)).fetchone()
        if not op:
            raise ApiError("not_found", "операция не найдена")
        if op["kind"] not in self.CANCELLABLE:
            raise ApiError("bad_request", "эту операцию отменить нельзя", {"kind": op["kind"]})
        if op["status"] not in ("queued", "running"):
            raise ApiError("conflict", "операция уже завершена", {"status": op["status"]})
        p = json.loads(op["payload"])
        node = p.get("node_id", "")
        if op["status"] == "running" and self.hub.send(node, pb.ControlMessage(
                cancel=pb.CancelCommand(command_id=op_id, reason=reason))):
            with tx(self.con):
                self.con.execute("UPDATE operation SET result=json_set(coalesce(result,'{}'),'$.cancel_requested_ms',?)"
                                 " WHERE id=?", (now_ms(), op_id))
            return
        with tx(self.con):
            self.con.execute("UPDATE operation SET status='cancelled', error=?, finished_at_ms=? WHERE id=?",
                             (f"отменено: {reason}", now_ms(), op_id))
            if op["kind"] == "env_install":
                self.con.execute("UPDATE environment_node SET status='failed' WHERE node_id=? AND status='installing'"
                                 " AND env_id=(SELECT id FROM environment WHERE engine=? AND version=?)",
                                 (node, p["engine"], p["version"]))
                self._settle_env(p["engine"], p["version"], op_id)

    def _settle_env(self, engine: str, version: str, failed_op: str) -> None:
        """После неудачной установки: ready, если окружение есть хоть на одном узле, иначе error;
        пока на другие узлы ещё идёт установка — не трогаем."""
        env = self.con.execute("SELECT id, status FROM environment WHERE engine=? AND version=?",
                               (engine, version)).fetchone()
        if not env or env["status"] != "installing":
            return
        if self.con.execute("SELECT 1 FROM operation WHERE kind='env_install' AND status IN ('queued','running')"
                            " AND id!=? AND json_extract(payload,'$.engine')=? AND json_extract(payload,'$.version')=?",
                            (failed_op, engine, version)).fetchone():
            return
        ok = self.con.execute("SELECT 1 FROM environment_node WHERE env_id=? AND status='installed'",
                              (env["id"],)).fetchone()
        self.con.execute("UPDATE environment SET status=? WHERE id=?", ("ready" if ok else "error", env["id"]))

    def on_env_status(self, node_id: str, e: pb.EnvironmentInfo) -> None:
        key = f"{e.key.engine}:{e.key.version}"
        env = self.con.execute("SELECT id FROM environment WHERE key=?", (key,)).fetchone()
        if not env:
            return
        status = {pb.EnvironmentInfo.INSTALLED: "installed", pb.EnvironmentInfo.INSTALLING: "installing",
                  pb.EnvironmentInfo.REMOVING: "removing", pb.EnvironmentInfo.FAILED: "failed"}.get(e.status)
        if not status:
            return
        with tx(self.con):
            self.con.execute(
                "INSERT INTO environment_node (env_id, node_id, status, installed_at_ms, verify_output) VALUES (?,?,?,?,?)"
                " ON CONFLICT(env_id, node_id) DO UPDATE SET status=excluded.status,"
                " installed_at_ms=coalesce(excluded.installed_at_ms, installed_at_ms), verify_output=excluded.verify_output",
                (env["id"], node_id, status, e.installed_at_ms or None, e.verify_output or None))
            if status == "installed":
                self.con.execute("UPDATE environment SET status='ready', image_digest=coalesce(?, image_digest) WHERE id=?",
                                 (e.image_digest or None, env["id"]))

    def reconcile(self, node_id: str, running: set[str], reason: str) -> None:
        """Сверка с фактом узла: serving без контейнера → error; контейнер есть, а модель не активна — не трогаем
        (агент остановит «чужие» только по команде)."""
        with tx(self.con):                                 # чтение тоже под замком — см. db.close
            pending = {json.loads(r["payload"]).get("model_id") for r in self.con.execute(
                "SELECT payload FROM operation WHERE status IN ('queued','running') AND kind='start'"
                " AND json_extract(payload,'$.node_id')=?", (node_id,))}
            # контейнер, который гасим сами (stop/термо-shed ещё не подтверждён), — не падение
            stopping = {json.loads(r["payload"]).get("model_id") for r in self.con.execute(
                "SELECT payload FROM operation WHERE status IN ('queued','running') AND kind='stop'"
                " AND json_extract(payload,'$.node_id')=?", (node_id,))}
            hot = self.thermal.blocked(node_id) if self.thermal else None
            restart = []
            for m in self.con.execute("SELECT id, name, status, port FROM model WHERE node_id=? AND status='serving'",
                                      (node_id,)).fetchall():
                if m["id"] in running or m["id"] in pending or m["id"] in stopping:
                    continue
                n, mx = self._restarts_left(m["id"])
                if n < mx and not hot and m["port"]:
                    transition(self.con, m["id"], "queued", f"{self.AUTO_RESTART} ({reason}), попытка {n + 1}/{mx}")
                    restart.append(self.submit("start", node_id, {"model_id": m["id"], "port": m["port"]}))
                    log.warning("узел %s: %s — %s, авто-рестарт %d/%d", node_id, m["name"], reason, n + 1, mx)
                    continue
                why = f"{reason}; авто-рестарт не выполнен: " + (hot or f"исчерпан лимит {mx} за окно")
                transition(self.con, m["id"], "error", why, error_message=why, node_id=None, port=None)
            # старый контейнер модели, которую уже перенесли на другой узел (вернулся потерянный узел) → stop
            stray = []
            for mid in running - stopping:
                m = self.con.execute("SELECT node_id, status FROM model WHERE id=?", (mid,)).fetchone()
                if m and m["node_id"] and m["node_id"] != node_id and m["status"] in ACTIVE:
                    stray.append(self.submit("stop", node_id, {"model_id": mid, "stray": True}))
        for oid in stray:
            log.warning("узел %s: лишний контейнер перенесённой модели — stop (%s)", node_id, oid)
            self.flush(node_id, oid)
        for oid in restart:
            self.flush(node_id, oid)


def submit_and_flush(d: Dispatcher, kind: str, node_id: str, payload: dict) -> str:
    with tx(d.con):
        oid = d.submit(kind, node_id, payload)
    d.flush(node_id, oid)
    return oid
