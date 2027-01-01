"""Обновление менеджера снаружи CP: ставит распакованный пакет и возвращает прежнюю версию, если новая не заработала.

CP копирует этот файл в data/updates/runner.py и запускает системным python3 -I отдельным юнитом dgx-update<суффикс>:
install.sh останавливает CP и меняет его .venv, поэтому здесь только стандартная библиотека. Юнит постоянный (включён,
пока идёт обновление): после пропавшего питания он стартует снова, видит начатую установку и возвращает прежнюю версию.

Обновление из консоли (bash install.sh на работающей установке) идёт через этот же файл: install.sh пишет state.json с
console=true и своими флагами и запускает его на месте юнита; вывод установки виден, а неудача возвращает прежнюю версию.

Ход и итог — data/updates/state.json: его читает и старый, и новый CP. Модели и шлюз не останавливаются.
Договор с install.sh: копию реестра он кладёт в data/backups/pre-upgrade-*.sqlite после остановки CP; нет новой копии —
значит, до изменений дело не дошло.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

# всё, что меняет install.sh, кроме data/ и состояния агента
PROGRAM = (".venv", "cp", "db", "scripts", "docker", "ui/dist", "agent/dist", "openapi.yaml", "VERSION",
           "cp.env", "cp.local.env", ".aipossum-install")
# причины в state.json — русские, как все сообщения менеджера (их переводит страница); консоль говорит по-английски
CONSOLE = {
    "новая версия не отвечает": "the new version does not respond",
    "новая версия не готова: не отвечает шлюз или Prometheus":
        "the new version is not ready: the gateway or Prometheus does not respond",
    "агент этого узла не вышел на связь с новой версией": "this node's agent did not connect to the new version",
    "новая версия перестала отвечать": "the new version stopped responding",
    "обновление не началось, ничего не изменено: ": "the update did not start, nothing was changed: ",
    "прервано с клавиатуры": "interrupted from the keyboard",
    "; возврат: ": "; going back: ",
    "; прежняя версия возвращена, но не отвечает — ": "; the previous version was put back but does not respond: ",
    " Её копия: ": " Its copy: ",
    ": код ": ": code ",
}
INSTALL_LIMIT_S = 3600         # install.sh может скачивать образы служб


class Failed(Exception):
    pass


class Runner:
    def __init__(self, root: Path):
        self.dir, self.work = root, root / "data" / "updates"
        self.snap, self.log = self.work / "previous", self.work / "install.log"
        self.st = json.loads((self.work / "state.json").read_text(encoding="utf-8"))
        s = self.st["suffix"]
        self.cp, self.agent, self.unit = f"dgx-cp{s}", f"dgx-agent{s}", f"dgx-update{s}"
        self.units = Path.home() / ".config/systemd/user"
        self.base = f"http://127.0.0.1:{self.st['port']}"
        self.console = bool(self.st.get("console"))
        self.wait_s = float(os.environ.get("DGX_UPDATE_WAIT_S", "180"))

    # ── мелочи ──
    def save(self, **kw) -> None:
        self.st.update(kw)
        tmp = self.work / "state.json.tmp"
        tmp.write_text(json.dumps(self.st, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.work / "state.json")
        if not self.console:
            print(" ".join(f"{k}={v}" for k, v in kw.items()), flush=True)

    def say(self, text: str) -> None:
        if self.console:
            for ru, en in CONSOLE.items():
                text = text.replace(ru, en)
            with contextlib.suppress(OSError):              # терминал мог закрыться, обновление от этого не зависит
                print(text, flush=True)

    def systemctl(self, *a: str) -> bool:
        return subprocess.run(["systemctl", "--user", *a], capture_output=True, timeout=120, check=False).returncode == 0  # noqa: S603, S607

    def get(self, path: str, token: str = "") -> bytes | None:
        req = urllib.request.Request(self.base + path, headers={"Authorization": f"Bearer {token}"} if token else {})  # noqa: S310 — localhost
        try:
            with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310
                return r.read()
        except OSError:
            return None

    def until(self, f, seconds: float | None = None) -> bool:
        end = time.monotonic() + (self.wait_s if seconds is None else seconds)
        while not f():
            if time.monotonic() > end:
                return False
            time.sleep(1)
        return True

    def agent_seen(self) -> int:
        """Когда агент этого узла последний раз был на связи (мс); 0 — не на связи или узнать не удалось."""
        try:
            me = json.loads((self.dir / "agent-state/agent.json").read_text(encoding="utf-8"))["node_id"]
            env = {**os.environ, "DGX_DATA_DIR": str(self.dir / "data"), "DGX_MIGRATIONS_DIR": str(self.dir / "db/migrations")}
            tok = subprocess.run([str(self.dir / ".venv/bin/dgx-cp"), "admin-token"], env=env, capture_output=True, text=True,  # noqa: S603
                                 timeout=60, check=True).stdout.strip()
            nodes = json.loads(self.get("/api/v1/nodes", tok) or b"[]")
            return next((n.get("last_seen_ms") or 0 for n in nodes if n["id"] == me and n["status"] == "online"), 0)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return 0

    # ── прежняя версия ──
    def snapshot(self) -> None:
        shutil.rmtree(self.snap, ignore_errors=True)
        (self.snap / "units").mkdir(parents=True)
        for name in PROGRAM:
            self.copy(self.dir / name, self.snap / "files" / name)
        for u in (self.cp, self.agent):
            self.copy(self.units / f"{u}.service", self.snap / "units" / f"{u}.service")

    @staticmethod
    def copy(src: Path, dst: Path) -> None:
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        else:
            dst.unlink(missing_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, symlinks=True)
        elif src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    def backups(self) -> list[str]:
        return sorted(p.name for p in (self.dir / "data/backups").glob("pre-upgrade-*.sqlite"))

    def restore(self) -> None:
        self.systemctl("stop", self.agent, self.cp)
        for name in PROGRAM:
            self.copy(self.snap / "files" / name, self.dir / name)
        for f in (self.snap / "units").iterdir():
            self.copy(f, self.units / f.name)
        new = [b for b in self.backups() if b not in self.st["backups_before"]]
        if new:
            src, db = self.dir / "data/backups" / new[0], self.dir / "data/registry.sqlite"
            with sqlite3.connect(src) as con:
                whole = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            con.close()
            if whole:                       # иначе install.sh прервался на самой копии, и реестр никто не менял
                tmp = db.with_name("registry.sqlite.restore")
                shutil.copyfile(src, tmp)
                tmp.chmod(0o600)
                for tail in ("-wal", "-shm"):
                    db.with_name(db.name + tail).unlink(missing_ok=True)
                tmp.replace(db)
        self.systemctl("daemon-reload")
        self.systemctl("reset-failed", self.cp, self.agent)
        self.systemctl("start", self.cp)
        self.systemctl("start", self.agent)

    # ── ход ──
    def install(self) -> None:
        cmd = ["bash", str(Path(self.st["package"]) / "install.sh"), "--dir", str(self.dir)]
        if self.st["suffix"]:
            cmd += ["--suffix", self.st["suffix"]]
        cmd += self.st.get("args") or []
        said: list[str] = []
        fd = os.open(self.log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as log:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,  # noqa: S603
                                 errors="replace", start_new_session=True, env={**os.environ, "DGX_READY_WAIT_S": "0"})
            killer = threading.Timer(INSTALL_LIMIT_S, lambda: os.killpg(p.pid, signal.SIGKILL))
            killer.daemon = True
            killer.start()
            try:
                for line in p.stdout:  # type: ignore[union-attr]
                    log.write(line)
                    log.flush()
                    self.say(line.rstrip("\n"))
                    line = line.strip()
                    if line.startswith("== "):
                        self.save(step=line[3:])
                    elif line:
                        said.append(line)
                code = p.wait()
            except BaseException:                           # Ctrl+C: install.sh не должен доделывать своё поверх возврата
                with contextlib.suppress(OSError):
                    os.killpg(p.pid, signal.SIGKILL)
                p.wait()
                raise
            finally:
                killer.cancel()
        if code:
            why = [x.removeprefix("✗ ") for x in said if x.startswith(("✗", "FAIL"))] or said[-1:] or [f"код {code}"]
            raise Failed("install.sh: " + "; ".join(why)[:600])

    def check(self, ready_before: bool, agent_before: bool) -> None:
        self.save(step="проверка новой версии")
        self.say("\n== checking the new version (up to a few minutes)")
        if not self.until(lambda: self.get("/healthz") is not None, 60):
            raise Failed("новая версия не отвечает")
        if ready_before and not self.until(lambda: self.get("/readyz") is not None):
            raise Failed("новая версия не готова: не отвечает шлюз или Prometheus")
        t = int(time.time() * 1000)
        if agent_before and not self.until(lambda: self.agent_seen() > t):
            raise Failed("агент этого узла не вышел на связь с новой версией")
        time.sleep(min(5, self.wait_s))                     # поднялась и тут же упала — тоже не годится
        if self.get("/healthz") is None:
            raise Failed("новая версия перестала отвечать")

    def update(self) -> None:
        ready, agent = self.get("/readyz") is not None, self.agent_seen() > 0
        self.save(step="копия прежней версии", backups_before=self.backups())
        self.snapshot()
        self.save(phase="installing")
        try:
            self.install()
            self.check(ready, agent)
        except Exception as e:  # noqa: BLE001 — любая причина: вернуть прежнюю версию
            self.rollback(str(e) or repr(e))
            return
        self.finish("done", None)
        self.say("  ✓ the new version works; the previous one is no longer needed and was removed")

    def rollback(self, why: str) -> None:
        if self.st["phase"] == "installing" and self.backups() == self.st["backups_before"] \
                and self.systemctl("is-active", self.cp) and self.get("/healthz") is not None:
            self.finish("rolled_back", why)                 # install.sh остановился на проверках, CP не трогал
            self.say("\nNothing was changed, the previous version is running.")
            return
        self.save(phase="rolling_back", step="возврат прежней версии", error=why)
        self.say(f"\nThe new version did not work: {why}\n== going back to the previous version")
        try:
            self.restore()
            ok = self.until(lambda: self.get("/healthz") is not None, 60)
        except Exception as e:  # noqa: BLE001
            ok, why = False, f"{why}; возврат: {e}"
        if ok:
            self.finish("rolled_back", why)
            self.say(f"FAIL: the previous version is back and running. Reason: {why}\n      installation log: {self.log}")
        else:
            self.finish("failed", f"{why}; прежняя версия возвращена, но не отвечает — journalctl --user -u {self.cp} -n 50."
                        f" Её копия: {self.snap}", keep=True)
            self.say("FAIL: " + self.st["error"])

    def finish(self, phase: str, error: str | None, keep: bool = False) -> None:
        self.save(phase=phase, error=error, step=None, finished_at_ms=int(time.time() * 1000))
        if not keep:
            for name in ("previous", "package", "incoming"):
                shutil.rmtree(self.work / name, ignore_errors=True)
        self.systemctl("disable", self.unit)
        (self.units / f"{self.unit}.service").unlink(missing_ok=True)
        self.systemctl("daemon-reload")

    def run(self) -> None:
        phase = self.st["phase"]
        if phase == "starting" and "backups_before" in self.st:
            self.finish("failed", "обновление прервалось до установки, ничего не изменено")
        elif phase == "starting":
            try:
                self.update()
            except Exception as e:  # noqa: BLE001 — сюда попадает только то, что было до установки (например, нет места)
                if self.st["phase"] != "starting":
                    raise
                self.finish("failed", f"обновление не началось, ничего не изменено: {e}")
                self.say("FAIL: " + self.st["error"])
        elif phase in ("installing", "rolling_back"):
            why = self.st.get("error") or "установка прервалась (перезагрузка или сбой)"
            self.st["phase"] = "rolling_back"               # что успел install.sh, неизвестно — возвращаем всё
            self.rollback(why)
        else:
            self.finish(phase, self.st.get("error"), keep=phase == "failed")


def interrupted(*_) -> None:
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, signal.SIG_IGN)                    # возврат прежней версии прерывать нельзя
    raise Failed("прервано с клавиатуры")


if __name__ == "__main__":
    r = Runner(Path(sys.argv[1]))
    if r.console:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)        # оборвалась ssh-сессия — доводим до конца
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, interrupted)
    r.run()
    sys.exit(r.console and r.st["phase"] != "done")
