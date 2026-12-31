#!/usr/bin/env python3
"""Обновление агента кнопкой, от начала до конца: настоящий CP, настоящий агент, mTLS, замена файла и возврат.

Служба агента — по умолчанию заглушка systemd (systemctl/systemd-run в PATH, Restart=always), с SYSTEMD=real —
настоящий пользовательский systemd (так запускает CI). Нужны cp/.venv и go.
Запуск: [SYSTEMD=real] python3 scripts/tests/test_agent_update.py
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
REAL = os.environ.get("SYSTEMD") == "real"
UNIT = "dgx-agent-updtest"
PW = "e2e-admin-password"

# Restart=always; команды: restart (подождать смерти процесса и поднять новый), reset-failed, show
SYSTEMCTL = r'''
import os, signal, subprocess, sys, time
from pathlib import Path
S = Path(os.environ["STUB"]); a = [x for x in sys.argv[1:] if x != "--user"]
def kill():
    f = S / "sup.pid"
    if f.exists():
        try: os.killpg(int(f.read_text()), signal.SIGTERM)
        except OSError: pass
        f.unlink(); time.sleep(.3)
if a[0] == "restart":
    kill()
    p = subprocess.Popen(["sh", "-c", 'while :; do "$@" >>"$STUB/agent.log" 2>&1; sleep 1; done', "sh", *(S / "exec").read_text().split("\n")],
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (S / "sup.pid").write_text(str(p.pid))
elif a[0] == "stop": kill()
elif a[0] == "show": print("active\nrunning\nsuccess\n0")
'''
SYSTEMD_RUN = r'''
import os, subprocess, sys
a = [x for x in sys.argv[1:] if not x.startswith("--") or x == "--state-dir"]
log = open(os.environ["STUB"] + "/guard.log", "a")
subprocess.Popen(a, start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def until(f, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if v := f():
            return v
        time.sleep(0.2)
    return None


class AgentUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = w = Path(tempfile.mkdtemp(prefix="agent-update-"))
        cls.v1, cls.v2 = "1.0+aaaaaaa", "2.0+bbbbbbb"
        for v in (cls.v1, cls.v2):
            subprocess.run(["go", "build", "-ldflags", f"-X main.version={v}", "-o", str(w / v), "./cmd/dgx-agent"],
                           cwd=REPO / "agent", check=True)
        cls.http, cls.grpc = free_port(), free_port()
        cls.dist = w / "cp/agent/dist/dgx-agent"            # рядом с CP: <каталог установки>/agent/dist
        cls.dist.parent.mkdir(parents=True)
        cls.exe = w / "node/agent/dist/dgx-agent"
        cls.exe.parent.mkdir(parents=True)
        cls.state = w / "node/agent-state"
        env = {**os.environ, "PYTHONPATH": str(REPO / "cp"), "DGX_DATA_DIR": str(w / "cp/data"), "DGX_COOKIE_SECURE": "0",
               "DGX_GRPC_LISTEN": f"127.0.0.1:{cls.grpc}", "DGX_METRICS_LISTEN": "", "DGX_BACKUPS": "0"}
        cli = [str(REPO / "cp/.venv/bin/python"), "-m", "dgx_cp.cli"]
        if not Path(cli[0]).exists():
            cli[0] = sys.executable                         # CI: пакет стоит в самом python
        subprocess.run([*cli, "create-admin", "--password-stdin"], input=PW, text=True, env=env, check=True,
                       stdout=subprocess.DEVNULL)
        cls.cp = subprocess.Popen([*cli, "serve", "--host", "127.0.0.1", "--port", str(cls.http)], env=env,
                                  stdout=open(w / "cp.log", "w"), stderr=subprocess.STDOUT)
        cls.auth = {}
        assert until(lambda: cls.try_login()), (w / "cp.log").read_text()
        t = cls.api("POST", "/nodes", {"name": "upd"})
        cls.node = t["node_id"]
        shutil.copy2(w / cls.v1, cls.exe)
        subprocess.run([str(cls.exe), "join", "--state-dir", str(cls.state), "--cp", f"http://127.0.0.1:{cls.http}",
                        "--grpc", f"127.0.0.1:{cls.grpc}", "--code", t["pairing_code"], "--insecure-bootstrap"], check=True,
                       stderr=subprocess.DEVNULL)
        cls.service()

    @classmethod
    def service(cls):
        run = [str(cls.exe), "run", "--state-dir", str(cls.state)]
        if REAL:
            u = Path.home() / f".config/systemd/user/{UNIT}.service"
            u.parent.mkdir(parents=True, exist_ok=True)     # как в install.sh
            u.write_text("[Service]\nEnvironment=DGX_AGENT_UPDATE_TIMEOUT_S=8\n"
                         f"ExecStart={' '.join(run)}\nRestart=always\nRestartSec=5\nRestartPreventExitStatus=3\n")
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
            cls.env = dict(os.environ)
        else:
            b = cls.w / "bin"
            b.mkdir()
            for n, body in (("systemctl", SYSTEMCTL), ("systemd-run", SYSTEMD_RUN)):
                (b / n).write_text(f"#!{sys.executable}\n{body}")
                (b / n).chmod(0o755)
            (cls.w / "exec").write_text("\n".join(run))
            cls.env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "STUB": str(cls.w), "DGX_AGENT_UNIT": UNIT + ".service",
                       "DGX_AGENT_UPDATE_TIMEOUT_S": "8"}
        cls.systemctl("restart", UNIT)

    @classmethod
    def systemctl(cls, *a):
        subprocess.run(["systemctl", "--user", *a], env=cls.env, check=False)

    @classmethod
    def tearDownClass(cls):
        cls.systemctl("stop", UNIT)
        if REAL:
            (Path.home() / f".config/systemd/user/{UNIT}.service").unlink()
        cls.cp.send_signal(signal.SIGTERM)
        cls.cp.wait(20)
        shutil.rmtree(cls.w)

    @classmethod
    def api(cls, method, path, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{cls.http}/api/v1{path}", method=method,
                                   data=json.dumps(body or {}).encode() if method != "GET" else None,
                                   headers={"content-type": "application/json", **cls.auth})
        try:
            with urllib.request.urlopen(r, timeout=10) as x:
                return json.load(x)
        except urllib.error.HTTPError as e:
            return {"http": e.code, **json.load(e)}

    @classmethod
    def try_login(cls):
        try:
            r = cls.api("POST", "/auth/login", {"username": "admin", "password": PW})
            cls.auth = {"Authorization": "Bearer " + r["access_token"]}
            return True
        except OSError:
            return False

    def offer(self, src):
        """Менеджер «обновили»: рядом с ним новая версия агента (Path — файл, str — скрипт)."""
        new = self.dist.with_suffix(".tmp")
        shutil.copy2(src, new) if isinstance(src, Path) else new.write_text(src)
        new.chmod(0o755)
        new.rename(self.dist)

    def get(self):
        return self.api("GET", f"/nodes/{self.node}")

    def online(self, version):
        """Узел в сети с этой версией ПОСЛЕ последнего перезапуска: heartbeat свежий и сессия живая."""
        return until(lambda: (n := self.get())["status"] == "online" and n.get("agent_version") == version
                     and time.time() * 1000 - n["last_seen_ms"] < 6000 and n)

    def update(self):
        op = self.api("POST", f"/nodes/{self.node}/agent/update")
        self.assertIn("id", op, op)
        done = until(lambda: (o := self.api("GET", "/operations/" + op["id"]))["status"] in ("succeeded", "failed") and o, 60)
        self.assertTrue(done, "операция не завершилась\n" + self.logs())
        return done

    def logs(self):
        return "\n".join(f.read_text() for f in (self.w / "agent.log", self.w / "guard.log", self.w / "cp.log") if f.exists())

    def ver(self, path):
        return subprocess.run([str(path), "version"], capture_output=True, text=True).stdout.strip()

    def reset(self, version):
        self.systemctl("stop", UNIT)
        tmp = self.exe.with_suffix(".tmp")
        shutil.copy2(self.w / version, tmp)
        tmp.rename(self.exe)
        (self.state / "update.json").unlink(missing_ok=True)
        self.systemctl("restart", UNIT)
        self.assertTrue(self.online(version), self.logs())
        self.assertTrue(until(lambda: self.get().get("agent_update", {}).get("can", True)), self.get())

    def failed(self, needle):
        o = self.update()
        self.assertEqual(o["status"], "failed", o)
        self.assertIn(needle, o["error"])
        n = self.online(self.v1)
        self.assertTrue(n, self.logs())
        self.assertEqual(self.ver(self.exe), self.v1)
        self.assertIn(needle, n["agent_update"]["error"])
        self.assertTrue(n["agent_update"]["can"])

    def test_1_good_update_then_nothing_to_do(self):
        self.reset(self.v1)
        self.offer(self.w / self.v2)
        self.assertEqual(self.get()["agent_update"], {"version": self.v2, "can": True})
        o = self.update()
        self.assertEqual(o["status"], "succeeded", (o, self.logs()))
        n = self.online(self.v2)
        self.assertTrue(n, self.logs())
        self.assertNotIn("agent_update", n)
        self.assertEqual((self.ver(self.exe), self.ver(f"{self.exe}.prev")), (self.v2, self.v1))
        self.assertFalse(Path(f"{self.exe}.new").exists())
        self.assertTrue(until(lambda: json.loads((self.state / "update.json").read_text())["phase"] == "confirmed"))
        time.sleep(9)                                       # срок сторожа прошёл — версия осталась новой
        self.assertEqual(self.online(self.v2)["agent_version"], self.v2)
        self.assertEqual(self.api("POST", f"/nodes/{self.node}/agent/update")["http"], 409)

    def test_2_new_version_crashes(self):
        self.reset(self.v1)
        self.offer('#!/bin/sh\n[ "$1" = version ] && { echo 3.0+crash; exit 0; }\nexit 1\n')
        self.failed("возвращена прежняя")

    def test_3_new_version_hangs(self):
        self.reset(self.v1)
        self.offer('#!/bin/sh\n[ "$1" = version ] && { echo 3.0+hang; exit 0; }\nexec sleep 600\n')
        self.failed("нет связи с CP за 8 с")

    def test_4_binary_does_not_start(self):
        """Файл запускается у CP, но не у агента: до замены дело не доходит."""
        self.reset(self.v1)
        self.offer(f'#!/bin/sh\n[ "$PPID" = {self.cp.pid} ] && {{ echo 3.0+x; exit 0; }}\nexit 126\n')
        self.failed("не запускается")
        self.assertFalse((self.state / "update.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
