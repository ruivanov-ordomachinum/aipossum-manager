#!/usr/bin/env python3
"""Сценарии install.sh без железа: чистая установка, обрыв на каждом шаге, обновление, удаление, чужой каталог.

Настоящие — CP (cp/.venv), агент (go build), реестр, порты. Подменены docker, systemctl, loginctl, nvidia-smi, ss и
`python3 -m venv` (каталог с заглушками, в PATH первым). Запуск: python3 scripts/tests/test_install.py [имя теста …]
Нужны свободные порты по умолчанию (8080, 8443, 8444, 9091, 18443), cp/.venv и go.
"""

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
REAL_CP = REPO / "cp/.venv/bin/dgx-cp"

DOCKER = r'''
import json, os, re, signal, subprocess, sys
from pathlib import Path
S = Path(os.environ["STUB"]); C = S / "containers"; V = S / "volumes"; I = S / "images"
a = sys.argv[1:]; line = " ".join(a)
with open(S / "docker.log", "a") as f: f.write(line + "\n")
bad = S / "fail"
if bad.exists() and re.search(bad.read_text().strip(), line): sys.exit("stub: сбой " + a[0])
load = lambda n: json.loads((C / n).read_text())
def need(n):
    if not (C / n).exists(): sys.exit("No such object: " + n)
    return load(n)
def save(n, d): (C / n).write_text(json.dumps(d))
# шлюз отвечает по HTTP по-настоящему: иначе /readyz никогда не станет готов
WEB = """import sys
from http.server import BaseHTTPRequestHandler as B, HTTPServer
class H(B):
    def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b"{}")
    log_message = lambda *a: None
HTTPServer((sys.argv[1], int(sys.argv[2])), H).serve_forever()"""
def web(n, on):
    f = S / f"{n}.pid"
    if n not in ("dgx-gateway", "dgx-prometheus"): return
    if os.environ.get("SYSTEMD") == "real":
        # контейнеры живут у dockerd, а не в cgroup CP: иначе systemd убил бы «шлюз» вместе с остановленным CP
        subprocess.run(["systemctl", "--user", "stop", "stub-" + n], stderr=subprocess.DEVNULL)
        if on: subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--unit=stub-" + n, sys.executable, "-c", WEB,
                               *load(n)["listen"].rsplit(":", 1)], check=True)
        return
    if f.exists():
        try: os.kill(int(f.read_text()), signal.SIGKILL)
        except OSError: pass
        f.unlink()
    if on:
        h, p = load(n)["listen"].rsplit(":", 1)
        f.write_text(str(subprocess.Popen([sys.executable, "-c", WEB, h, p], start_new_session=True, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid))
cmd = a[0]
if cmd == "info": print("Runtimes: nvidia")
elif cmd == "load":
    f = Path(a[a.index("-i") + 1]); (I / f.name.replace(".tar", "")).touch()
elif cmd == "pull": print(a[-1])
elif cmd == "tag": (I / re.sub(r"[/:@]", "_", a[2])).touch()
elif cmd == "image":
    if not (I / re.sub(r"[/:@]", "_", a[2])).exists(): sys.exit(1)
elif cmd == "inspect":
    fmt = a[a.index("-f") + 1] if "-f" in a else ""
    d = need(a[-1])
    if "dgx.dir" in fmt: print(d["Config"]["Labels"].get("dgx.dir", "") + "|" + "".join(m["Source"] + "|" for m in d["Mounts"]))
    else: print(json.dumps([d]))
elif cmd == "run":
    n = a[a.index("--name") + 1]
    if (C / n).exists(): sys.exit("name in use")
    labels = dict((a[i + 1].split("=", 1) + [""])[:2] for i, x in enumerate(a) if x == "--label")
    mounts = [a[i + 1].split(":")[0] for i, x in enumerate(a) if x == "-v"]
    for m in mounts:
        if not m.startswith("/"): (V / m).touch()
    host = a[a.index("--host") + 1] if "--host" in a else "127.0.0.1"
    port = a[a.index("--port") + 1] if "--port" in a else {"dgx-gateway-db": "15432", "dgx-prometheus": "9090"}.get(n, "0")
    save(n, {"Config": {"Labels": labels}, "Mounts": [{"Source": m if m.startswith("/") else "/var/lib/docker/volumes/" + m} for m in mounts],
             "State": {"Running": True}, "listen": f"{host}:{port}", "args": a})
    web(n, True)
elif cmd in ("start", "stop"):
    for n in [x for x in a[1:] if (C / x).exists()]:
        d = load(n); was = d["State"]["Running"]; d["State"]["Running"] = cmd == "start"; save(n, d)
        if was != (cmd == "start"): web(n, cmd == "start")
elif cmd == "rm":
    need(a[-1]); web(a[-1], False); (C / a[-1]).unlink()
elif cmd == "ps":
    want = [a[i + 1] for i, x in enumerate(a) if x == "--filter"]
    for p in sorted(C.iterdir()):
        L = load(p.name)["Config"]["Labels"]
        if all(L.get(w.split("=")[1]) == w.split("=")[2] for w in want if w.startswith("label=") and w.count("=") == 2):
            if "--format" in a and "dgx.scope" in a[a.index("--format") + 1]: print(p.name + "|" + L.get("dgx.scope", ""))
elif cmd == "volume":
    if a[1] == "create": (V / a[2]).touch()
    elif not (V / a[2]).exists(): sys.exit("no such volume")
    elif a[1] == "rm": (V / a[2]).unlink()
'''

SYSTEMCTL = r'''
import os, re, signal, subprocess, sys, time
from pathlib import Path
S = Path(os.environ["STUB"]); U = Path(os.environ["HOME"]) / ".config/systemd/user"
a = [x for x in sys.argv[1:] if not x.startswith("-")]; now = "--now" in sys.argv
pid = lambda n: S / f"{n}.pid"
def alive(n):
    try: os.kill(int(pid(n).read_text()), 0); return "Z" not in Path(f"/proc/{pid(n).read_text()}/stat").read_text().split()[2]
    except (OSError, ValueError): return False
def stop(n):
    if alive(n):
        p = int(pid(n).read_text()); os.kill(p, signal.SIGTERM)
        for _ in range(150):
            if not alive(n): break
            time.sleep(0.1)
        else: os.kill(p, signal.SIGKILL)
    pid(n).unlink(missing_ok=True)
def start(n):
    if alive(n): return
    env, cmd, wd = dict(os.environ), "", "/"
    for l in (U / f"{n}.service").read_text().splitlines():
        k, _, v = l.partition("=")
        if k == "EnvironmentFile":
            f = Path(v.lstrip("-"))
            if not f.exists() and v.startswith("-"): continue
            env.update(x.split("=", 1) for x in f.read_text().splitlines() if "=" in x and not x.startswith("#"))
        elif k == "Environment": env.update([v.split("=", 1)])
        elif k == "ExecStart": cmd = v
        elif k == "WorkingDirectory": wd = v
    p = subprocess.Popen(cmd.split(), env=env, cwd=wd, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=open(S / f"{n}.log", "ab"), stderr=subprocess.STDOUT)
    pid(n).write_text(str(p.pid))
if not a or a[0] in ("daemon-reload", "show-environment", "show"): sys.exit(0)
units = a[1:]
if a[0] == "is-active": sys.exit(0 if alive(units[0]) else 3)
for n in units:
    if a[0] in ("stop", "restart") or (a[0] == "disable" and now): stop(n)
    if a[0] in ("start", "restart") or (a[0] == "enable" and now): start(n)
'''

SS = r'''
import json, os, socket, struct
from pathlib import Path
for f, fam in (("/proc/net/tcp", socket.AF_INET), ("/proc/net/tcp6", socket.AF_INET6)):
    for l in Path(f).read_text().splitlines()[1:] if Path(f).exists() else []:
        x = l.split()
        if x[3] == "0A":
            h, p = x[1].split(":"); raw = bytes.fromhex(h)
            raw = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
            # сокет с двумя стеками виден как ::ffff:127.0.0.1 — это тот же loopback
            print("LISTEN 0 4096", f"{socket.inet_ntop(fam, raw).removeprefix('::ffff:')}:{int(p, 16)}", "0.0.0.0:*")
for p in (Path(os.environ["STUB"]) / "containers").iterdir():
    d = json.loads(p.read_text())
    if d["State"]["Running"] and p.name not in ("dgx-gateway", "dgx-prometheus"): print("LISTEN 0 4096", d["listen"], "0.0.0.0:*")
'''

PYTHON3 = r'''#!/bin/bash
if [ "$1 $2" = "-m venv" ]; then
  mkdir -p "$3/bin"
  printf '#!/bin/bash\nexit 0\n' > "$3/bin/python"
  # колёс в тестовом пакете нет; лежит wheels/dgx-cp — это «CP новой версии» (test_self_update.py)
  printf '#!/bin/bash\n[ "$1" = show ] && echo "Version: test"\nwhile [ $# -gt 0 ]; do [ "$1" = --find-links ] && [ -f "$2/dgx-cp" ] && install -m 755 "$2/dgx-cp" "$(dirname "$0")/dgx-cp"; shift; done\nexit 0\n' > "$3/bin/pip"
  printf '#!/bin/bash\n[ -f "$STUB/fail-cp" ] && grep -q "^$1$" "$STUB/fail-cp" && { echo "stub: сбой $1" >&2; exit 1; }\nexec "$REAL_CP" "$@"\n' > "$3/bin/dgx-cp"
  chmod +x "$3/bin/"*
  exit 0
fi
exec "$REAL_PY" "$@"
'''


def build_agent(out: Path) -> None:
    subprocess.run(["go", "build", "-buildvcs=false", "-o", str(out), "./cmd/dgx-agent"], cwd=REPO / "agent", check=True)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp(prefix="dgx-pkg-"))
        cls.pkg = p = cls.shared / "pkg"
        for d in ("scripts", "db", "docker"):
            shutil.copytree(REPO / d, p / d, ignore=shutil.ignore_patterns("__pycache__"))
        for d in ("cp", "wheels", "ui/dist", "agent", "images"):
            (p / d).mkdir(parents=True)
        (p / "ui/dist/index.html").write_text("ok")
        shutil.copy(REPO / "scripts/install.sh", p / "install.sh")
        shutil.copy(REPO / "openapi.yaml", p)
        (p / "VERSION").write_text("test 0000000 now\n")
        imgs = {"gateway": "gw/litellm:1", "gateway-db": "postgres:16", "prometheus": "prom/prom:3"}
        (p / "images/manifest").write_text("".join(f"{r} {i} {i.replace('/', '_').replace(':', '_')}.tar\n" for r, i in imgs.items()))
        build_agent(p / "agent/dgx-agent")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.shared, ignore_errors=True)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="dgx-home-"))
        self.stub = self.home / ".stub"
        for d in ("bin", "containers", "volumes", "images"):
            (self.stub / d).mkdir(parents=True)
        for name, src in (("docker", DOCKER), ("systemctl", SYSTEMCTL), ("ss", SS)):
            self.tool(name, f"#!{sys.executable}\n{src}")
        self.tool("python3", PYTHON3)
        self.tool("loginctl", "#!/bin/bash\necho yes\n")
        self.tool("nvidia-smi", "#!/bin/bash\necho 580\n")
        self.tool("systemd-run", "#!/bin/bash\nexit 0\n")
        self.dir = self.home / "dgx"
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("DGX_")}, "HOME": str(self.home), "USER": "tester",
                    "PATH": f"{self.stub}/bin:{os.environ['PATH']}", "STUB": str(self.stub), "REAL_CP": str(REAL_CP),
                    "REAL_PY": sys.executable, "DGX_ALLOW_ROOT": "1"}
        self.addCleanup(self.cleanup)

    def tool(self, name, text):
        f = self.stub / "bin" / name
        f.write_text(text)
        f.chmod(0o755)

    def cleanup(self):
        for f in self.stub.glob("*.pid"):
            try:
                os.killpg(int(f.read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        shutil.rmtree(self.home, ignore_errors=True)

    def sh(self, *args, ok=True, script=None):
        r = subprocess.run(["bash", str(script or self.pkg / "install.sh"), *args], env=self.env, capture_output=True, text=True,
                           timeout=240, stdin=subprocess.DEVNULL, check=False)
        self.out = r.stdout + r.stderr
        self.assertEqual(r.returncode == 0, ok, self.out[-3000:])
        return self.out

    def listeners(self):
        out = subprocess.run([str(self.stub / "bin/ss")], env=self.env, capture_output=True, text=True, check=True).stdout
        return sorted(x.split()[3] for x in out.splitlines())

    def ours(self):
        """Порты менеджера: чужие слушатели машины (CI) отсеиваем по номеру."""
        ports = {"4000", "8080", "8443", "8444", "9090", "9091", "15432", "18443"}
        return [x for x in self.listeners() if x.rsplit(":", 1)[1] in ports]

    def containers(self):
        return sorted(p.name for p in (self.stub / "containers").iterdir())

    def conf(self, name="cp.env"):
        return dict(x.split("=", 1) for x in (self.dir / name).read_text().splitlines() if "=" in x and not x.startswith("#"))

    def wait_gateway(self):
        import time
        for _ in range(100):
            if {"dgx-gateway", "dgx-prometheus"} <= set(self.containers()):
                return
            time.sleep(0.1)
        self.fail(f"CP не поднял шлюз: {self.containers()}")

    def searxng(self):
        """Поиск для чата ставится отдельно (scripts/spark/searxng.sh) — узнаётся по каталогу настроек."""
        (self.stub / "containers/dgx-searxng").write_text(json.dumps({"Config": {"Labels": {"dgx.managed": "searxng"}},
            "Mounts": [{"Source": str(self.dir / "data/searxng")}], "State": {"Running": True}, "listen": "127.0.0.1:18888"}))

    def secrets(self):
        return {f: (self.dir / f).read_text() for f in ("admin.pw", "data/gateway/gateway.env", "data/gateway/db.env")}


class Install(Base):
    def test_package_without_images_pulls_them(self):
        m = self.pkg / "images/manifest"
        full = m.read_text()
        dig = "@sha256:" + "a" * 64
        m.write_text("".join(f"{r} {i} - {i}{dig}\n" for r, i in (x.split()[:2] for x in full.splitlines())))
        self.addCleanup(m.write_text, full)
        (self.stub / "fail").write_text("pull")                 # сети нет — понятная ошибка, повтор продолжает
        self.assertIn("was not downloaded", self.sh(ok=False))
        (self.stub / "fail").unlink()
        self.sh()
        self.wait_gateway()                                     # шлюз есть, образ — по дайджесту, запуск — по имени
        self.assertEqual(self.conf()["DGX_GATEWAY_IMAGE"], "gw/litellm:1")
        log = (self.stub / "docker.log").read_text()
        self.assertIn(f"pull -q gw/litellm:1{dig}", log)
        self.assertIn(f"pull -q postgres:16{dig}", log)
        # обновление на новый пакет не качает и не меняет шлюз, на котором сидят клиенты
        m.write_text(m.read_text().replace("litellm:1", "litellm:2").replace("prom:3", "prom:4"))
        self.sh()
        log = (self.stub / "docker.log").read_text()
        self.assertNotIn("pull -q gw/litellm:2", log)
        self.assertIn("pull -q prom/prom:4", log)
        self.assertEqual(self.conf()["DGX_GATEWAY_IMAGE"], "gw/litellm:1")

    def test_clean_install_is_closed_then_lan_then_uninstall(self):
        out = self.sh()
        self.wait_gateway()
        self.assertIn("nodes online", out)
        self.assertIn("Nothing is open to the network", out)
        for p in ("8443", "8444", "4000", "15432"):
            self.assertIn(f"127.0.0.1:{p}", out)
        got = self.ours()
        self.assertEqual({x.rsplit(":", 1)[1] for x in got}, {"4000", "8080", "8443", "8444", "9090", "9091", "15432", "18443"})
        self.assertEqual([x for x in got if not x.startswith("127.0.0.1:")], [])
        for secret in self.secrets().values():
            self.assertNotIn(secret.strip().split("=", 1)[-1], out)
        # открыть для сети: те же секреты, шлюз и HTTPS — на всех адресах; HTTP CP и служебные — нет
        before = self.secrets()
        out = self.sh("--lan")
        self.assertIn("Open to the network", out)
        self.assertEqual(self.conf()["DGX_GATEWAY_HOST"], "0.0.0.0")
        self.assertEqual({x for x in self.ours() if not x.startswith("127.")} - {"0.0.0.0:4000"}, {"0.0.0.0:8443", "0.0.0.0:8444"})
        self.assertEqual(before, self.secrets())
        self.sh()                                           # обычное обновление адреса не меняет
        self.assertEqual(self.conf()["DGX_CP_TLS_LISTEN"], "0.0.0.0:8443")
        # модель этой установки и чужая (другой scope)
        for n, scope in (("dgx-model-a", ""), ("dgx-model-b", "test")):
            (self.stub / "containers" / n).write_text(json.dumps({"Config": {"Labels": {"dgx.managed": "1", **({"dgx.scope": scope} if scope else {})}},
                "Mounts": [], "State": {"Running": True}, "listen": "127.0.0.1:18000"}))
        self.searxng()
        out = self.sh("--uninstall")
        self.assertEqual(self.containers(), ["dgx-model-b"])
        self.assertIn("container dgx-searxng stopped", out)
        self.assertEqual(self.ours(), [])
        self.assertTrue((self.stub / "volumes/dgx-gateway-pg").exists() and (self.dir / "data/registry.sqlite").exists())
        self.assertIn("dgx-gateway-pg", out)
        # поставить обратно: данные и ключи те же
        self.sh()
        self.wait_gateway()
        self.assertEqual(before, self.secrets())
        self.sh("--uninstall")
        self.sh("--uninstall", "--purge", ok=False)         # без --yes и без терминала
        self.assertTrue(self.dir.exists())
        self.sh("--uninstall", "--purge", "--yes")
        self.assertFalse(self.dir.exists())
        self.assertEqual(list((self.stub / "volumes").iterdir()), [])

    def test_upgrade_keeps_manual_settings_and_old_addresses(self):
        self.sh("--lan")
        # установка «до 0.4.0»: адрес шлюза не записан, признака нет; владелец дописал своё в cp.env
        env = self.dir / "cp.env"
        env.write_text("".join(x for x in env.read_text().splitlines(True) if "GATEWAY_HOST" not in x) + "DGX_LOG_FORMAT=text\n# заметка\nDGX_PROMETHEUS_RETENTION=7d")
        (self.dir / ".aipossum-install").unlink()
        out = self.sh()
        self.assertIn("moved to cp.local.env: DGX_LOG_FORMAT DGX_PROMETHEUS_RETENTION", out)
        self.assertEqual(self.conf()["DGX_GATEWAY_HOST"], "0.0.0.0")       # клиенты из LAN не отвалились
        local = self.conf("cp.local.env")
        self.assertEqual(local, {"DGX_LOG_FORMAT": "text", "DGX_PROMETHEUS_RETENTION": "7d"})
        # адрес, закрытый вручную, обновление не открывает; свой файл не меняется и действует
        env.write_text(env.read_text().replace("DGX_GATEWAY_HOST=0.0.0.0", "DGX_GATEWAY_HOST=127.0.0.1"))
        with open(self.dir / "cp.local.env", "a") as f:
            f.write("DGX_COMFY_LISTEN=off")                                # без перевода строки
        text = (self.dir / "cp.local.env").read_text()
        out = self.sh()
        self.assertEqual(self.conf()["DGX_GATEWAY_HOST"], "127.0.0.1")
        self.assertEqual(text, (self.dir / "cp.local.env").read_text())
        self.assertNotIn("8444", " ".join(self.ours()))
        self.assertIn("DGX_COMFY_LISTEN is set", self.sh("--no-lan", ok=False))

    def test_stand_from_sources_becomes_a_package_install(self):
        """~/dgx-stage1 (stage-deploy.sh): нет признака, состояние агента в agent/, HTTPS-имена в cp.env."""
        self.sh("--lan")
        self.wait_gateway()
        (self.dir / ".aipossum-install").unlink()
        for f in (self.dir / "agent-state").iterdir():
            shutil.move(f, self.dir / "agent" / f.name)
        env = self.dir / "cp.env"
        env.write_text("".join(x for x in env.read_text().splitlines(True) if "GATEWAY_HOST" not in x and "MIGRATIONS" not in x)
                       + "DGX_CP_TLS_NAMES=my.spark\n")
        node = json.loads((self.dir / "agent/agent.json").read_text())["node_id"]
        runs = (self.stub / "docker.log").read_text().count("--name dgx-gateway ")
        if os.geteuid() == 0:                               # файлы от root в контейнере сборки: отказ до остановки CP
            os.chown(self.dir / "ui/dist", 12345, 12345)
            self.assertIn("files of another user (ui/dist)", self.sh(ok=False))
            self.assertIn("127.0.0.1:8080", self.ours())
            os.chown(self.dir / "ui/dist", 0, 0)
        out = self.sh()
        self.assertIn("nodes online", out)
        self.assertNotIn("joining the agent", out)
        self.assertEqual(json.loads((self.dir / "agent-state/agent.json").read_text())["node_id"], node)
        self.assertEqual(self.conf("cp.local.env"), {"DGX_CP_TLS_NAMES": "my.spark"})
        self.assertIn("state=installed", (self.dir / ".aipossum-install").read_text())
        self.assertEqual((self.stub / "docker.log").read_text().count("--name dgx-gateway "), runs)   # шлюз не пересоздан

    def test_upgrade_after_password_change(self):
        self.sh("--gateway-port", "0", "--no-prometheus", "--https", "off")
        con = sqlite3.connect(self.dir / "data/registry.sqlite")
        con.execute("UPDATE app_user SET password_hash='changed'")
        con.commit()
        con.close()
        out = self.sh()
        self.assertIn("nodes online", out)
        self.assertEqual(self.conf().get("DGX_CP_TLS_LISTEN"), None)
        self.assertNotIn("dgx-prometheus", self.containers())

    def test_interrupted_install_is_finished_by_rerun(self):
        fail = self.stub / "fail"
        steps = [("fail", r"^load .*postgres"), ("fail", r"^run .*--name dgx-gateway-db"), ("fail", r"^exec .*NEVER"),
                 ("fail-cp", "create-admin"), ("fail-cp", "admin-token")]
        for name, pat in steps:
            if "NEVER" in pat:
                continue
            (self.stub / name).write_text(pat + "\n")
            with self.subTest(step=pat):
                out = self.sh(ok=False)
                self.assertNotIn("OK: AIPossum", out)
                self.assertFalse(pat == "create-admin" and (self.dir / "admin.pw").exists())
            (self.stub / name).unlink()
        self.assertFalse(fail.exists())
        out = self.sh()
        self.assertIn("nodes online", out)
        self.assertIn("continuing from there", out)
        self.wait_gateway()
        for f, text in self.secrets().items():
            self.assertTrue(text.strip(), f)
        con = sqlite3.connect(self.dir / "data/registry.sqlite")
        self.assertEqual(con.execute("SELECT count(*) FROM app_user WHERE role='admin'").fetchone()[0], 1)
        con.close()

    def test_crash_between_admin_and_password_file(self):
        """Администратор создан, а переименовать admin.pw.new не успели — пароль не теряется."""
        self.sh("--gateway-port", "0", "--no-prometheus")
        (self.dir / "admin.pw").rename(self.dir / "admin.pw.new")
        pw = (self.dir / "admin.pw.new").read_text()
        self.sh()
        self.assertEqual((self.dir / "admin.pw").read_text(), pw)
        (self.dir / "admin.pw").unlink()                    # владелец убрал файл — новый с неверным паролем не появляется
        self.sh()
        self.assertEqual([p.name for p in self.dir.glob("admin.pw*")], [])

    def test_foreign_dir_untouched(self):
        for d in (self.home / "other", self.home):
            (d / "scripts").mkdir(parents=True, exist_ok=True)
            (d / "scripts/mine.txt").write_text("x")
            d.chmod(0o755)
            for args in ((), ("--check",), ("--join", "10.10.10.1", "--code", "X")):
                self.sh("--dir", str(d), *args, ok=False)
                self.assertTrue((d / "scripts/mine.txt").exists())
                self.assertEqual(d.stat().st_mode & 0o777, 0o755)
        self.sh("--dir", str(self.home / "other"), "--uninstall", "--purge", "--yes", ok=False)
        self.assertTrue((self.home / "other/scripts/mine.txt").exists())

    def test_second_install_does_not_touch_the_first(self):
        self.sh()
        self.wait_gateway()
        second = ("--dir", str(self.home / "dgx-test"), "--suffix", "-test")
        out = self.sh(*second, ok=False)
        self.assertIn("port 8080 is in use by something else", out)
        self.assertIn("container dgx-gateway belongs to another installation", out)
        self.assertFalse((self.home / "dgx-test").exists())
        self.sh(*second, "--cp-port", "8180", "--grpc-port", "18543", "--https", "off", "--gateway-port", "0", "--no-prometheus")
        self.assertIn("belong to", self.sh("--uninstall", "--suffix", "-test", ok=False))   # каталог не тот
        self.searxng()
        out = self.sh("--uninstall", *second, "--purge", "--yes")
        self.assertIn("dgx-gateway belongs to another installation, left alone", out)
        self.assertIn("dgx-searxng belongs to another installation, left alone", out)
        self.assertNotIn("docker rm", out)                  # не подсказывать удаление чужого (2026-12-31, spark-1)
        self.assertEqual(self.containers(), ["dgx-gateway", "dgx-gateway-db", "dgx-prometheus", "dgx-searxng"])
        self.assertEqual(len(self.ours()), 8)
        self.assertTrue((self.stub / "volumes/dgx-gateway-pg").exists())

    def test_check_changes_nothing(self):
        d = self.home / "a/b/dgx"
        out = self.sh("--check", "--dir", str(d))
        self.assertIn("this machine is ready", out)
        self.assertFalse((self.home / "a").exists())


if __name__ == "__main__":
    if not REAL_CP.exists():
        sys.exit("нет cp/.venv/bin/dgx-cp — python3 -m venv cp/.venv && cp/.venv/bin/pip install -e 'cp[dev]'")
    unittest.main(verbosity=2)
