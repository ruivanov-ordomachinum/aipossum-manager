#!/usr/bin/env python3
"""Обновление менеджера кнопкой, от начала до конца: настоящие install.sh, CP, агент и update_runner.py, подписанный пакет.

Удачное обновление и все способы сломаться: новый CP не стартует, не готов, миграция с ошибкой, пакет не проходит
проверки, питание пропало посреди установки. После каждой неудачи — прежняя версия, прежний реестр, работающий CP.
Заглушки — как в test_install.py; с SYSTEMD=real службы ведёт настоящий пользовательский systemd (так запускает CI).
Запуск: [SYSTEMD=real] python3 scripts/tests/test_self_update.py [SelfUpdate.имя …]; нужны cp/.venv, go, ssh-keygen.
"""

import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_install import REAL_CP, REPO, Base  # noqa: E402

REAL = os.environ.get("SYSTEMD") == "real"
SUFFIX = "-updtest"
API = "http://127.0.0.1:8080"
NAME = "dgx-spark-manager-99.1.0-abc1234-arm64"
CP = '#!/bin/bash\n{}\nexec "$REAL_CP" "$@"\n'       # CP «новой версии»: обёртка над настоящим


class SelfUpdate(Base):
    def setUp(self):
        super().setUp()
        self.keys = self.home / ".keys"
        (self.keys / "site").mkdir(parents=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.keys / "k")], check=True)
        # ключ выпуска подменяется только так, снаружи: в самом менеджере такой настройки нет
        (self.keys / "site/sitecustomize.py").write_text(
            "try:\n    import dgx_cp.relsig as r\n    r.RELEASE_KEYS = (" + repr((self.keys / "k.pub").read_text()) + ",)\nexcept ImportError:\n    pass\n")
        self.env |= {"PYTHONPATH": str(self.keys / "site"), "DGX_UPDATE_WAIT_S": "25", "DGX_UPDATE_CHECK": "0"}
        self.units = self.home / ".config/systemd/user"
        if REAL:
            self.units = Path.home() / ".config/systemd/user"
            (self.stub / "bin/systemctl").unlink()
            (self.stub / "bin/systemd-run").unlink()
            self.env["HOME"] = str(Path.home())
            names = ("SYSTEMD", "PATH", "STUB", "REAL_CP", "REAL_PY", "PYTHONPATH", "DGX_UPDATE_WAIT_S", "DGX_UPDATE_CHECK", "DGX_ALLOW_ROOT")
            self.ctl("set-environment", *(f"{k}={self.env[k]}" for k in names))
            self.addCleanup(self.ctl, "unset-environment", *(n for n in names if n != "PATH"))
            self.addCleanup(self.ctl, "set-environment", f"PATH={os.environ['PATH']}")
            self.addCleanup(self.sh, *self.args(), "--uninstall")
        self.sh(*self.args())
        self.wait_gateway()
        self.sql("INSERT INTO settings (key, value) VALUES ('mine', 'kept')")
        self.before = self.look()

    def args(self):
        return ("--dir", str(self.dir), "--suffix", SUFFIX)

    def ctl(self, *a):
        return subprocess.run(["systemctl", "--user", *a], env=self.env, capture_output=True, text=True, check=False)

    def sql(self, q):
        con = sqlite3.connect(self.dir / "data/registry.sqlite", timeout=10)
        try:
            with con:
                return con.execute(q).fetchall()
        finally:
            con.close()

    def look(self):
        """То, что после неудачного обновления должно быть прежним."""
        files = {n: hashlib.sha256((self.dir / n).read_bytes()).hexdigest()
                 for n in ("VERSION", "cp.env", ".venv/bin/dgx-cp", "openapi.yaml", "agent/dist/dgx-agent", ".aipossum-install")}
        units = {n: (self.units / f"{n}{SUFFIX}.service").read_text() for n in ("dgx-cp", "dgx-agent")}
        return files, units, self.sql("SELECT value FROM settings WHERE key='mine'"), \
            self.sql("SELECT name FROM sqlite_master ORDER BY name"), self.gateway()

    def gateway(self):
        return [x for x in (self.stub / "docker.log").read_text().splitlines() if x.startswith(("run", "rm", "restart", "stop"))]

    def api(self, method, path, body=None, raw=None):
        tok = subprocess.run([str(REAL_CP), "admin-token"], env={**self.env, "DGX_DATA_DIR": str(self.dir / "data")},
                             capture_output=True, text=True, check=True).stdout.strip()
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/octet-stream" if raw is not None else "application/json"}
        with urllib.request.urlopen(urllib.request.Request(API + "/api/v1" + path, data, h, method=method), timeout=10) as r:
            return json.loads(r.read() or b"null")

    def tree(self, edit=None, cp=None, migration=None):
        """Каталог пакета версии 99.1.0 из текущего дерева; edit(каталог) портит его."""
        root = self.home / ".new" / NAME
        shutil.copytree(self.pkg, root)
        shutil.copytree(REPO / "cp/dgx_cp", root / "cp/dgx_cp", ignore=shutil.ignore_patterns("__pycache__"))
        (root / "VERSION").write_text("99.1.0 abc1234 now\n")
        (root / "wheels/dgx-cp").write_text(CP.format(cp or ""))
        if migration:
            (root / "db/migrations/9999_test.sql").write_text(migration)
        if edit:
            edit(root)
        return root

    def package(self, **kw):
        """Подписанный пакет из tree()."""
        root = self.tree(**kw)
        tar = root.parent / f"{NAME}.tar"
        with tarfile.open(tar, "w") as t:
            t.add(root, NAME)
        shutil.rmtree(root)
        sums = Path(f"{tar}.sha256")
        sums.write_text(f"{hashlib.sha256(tar.read_bytes()).hexdigest()}  {tar.name}\n")
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-n", "aipossum-release", "-f", str(self.keys / "k"), str(sums)],
                       check=True, capture_output=True)
        for f in (sums, Path(f"{sums}.sig"), tar):
            self.api("PUT", f"/updates/files/{f.name}", raw=f.read_bytes())

    def state(self):
        return json.loads((self.dir / "data/updates/state.json").read_text())

    def wait(self, *phases, timeout=150):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if (s := self.state())["phase"] in phases:
                return s
            time.sleep(0.2)
        self.fail(f"{self.state()}\n{self.logs()}")

    def logs(self):
        f = self.dir / "data/updates/install.log"
        return (f.read_text()[-2500:] if f.exists() else "") + "".join(p.read_text()[-1500:] for p in self.stub.glob("dgx-*.log"))

    def update(self, *phases, **kw):
        self.package(**kw)
        self.api("POST", "/updates/install", {"file": NAME + ".tar"})
        s = self.wait(*phases, "failed", "confirm", "done", "rolled_back")
        self.assertIn(s["phase"], phases, f"{s}\n{self.logs()}")
        return s

    def settled(self):
        """Юнит обновления убран, лишнее стёрто, CP и агент работают."""
        unit = self.units / f"dgx-update{SUFFIX}.service"
        for _ in range(50):
            if not unit.exists():
                break
            time.sleep(0.1)
        self.assertFalse(unit.exists())
        self.assertEqual({p.name for p in (self.dir / "data/updates").iterdir()} - {"install.log"}, {"runner.py", "state.json"})
        i = None
        for _ in range(100):
            try:
                i = self.api("GET", "/updates")["install"]
                urllib.request.urlopen(API + "/readyz", timeout=5).close()        # шлюз и Prometheus на месте
                if any(n["status"] == "online" for n in self.api("GET", "/nodes")):
                    return i
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(0.2)
        self.fail(f"агент не вернулся: {i}\n{self.logs()}")

    def rolled_back(self, why, **kw):
        s = self.update("rolled_back", **kw)
        self.assertIn(why, s["error"])
        self.settled()
        self.assertEqual(self.before, self.look())

    # ── сценарии ──
    def test_good_update(self):
        self.update("done", migration="BEGIN;\nCREATE TABLE zz_new (x);\nCOMMIT;\n", cp="export DGX_NEW=1")
        i = self.settled()
        self.assertEqual((i["phase"], i["to"], i.get("error")), ("done", "99.1.0", None))
        files, _, mine, tables, gw = self.look()
        self.assertEqual((self.dir / "VERSION").read_text(), "99.1.0 abc1234 now\n")
        self.assertIn("DGX_NEW", (self.dir / ".venv/bin/dgx-cp").read_text())
        self.assertNotEqual(files, self.before[0])
        self.assertEqual(mine, [("kept",)])
        self.assertIn(("zz_new",), tables)
        self.assertEqual(gw, self.before[4])                      # шлюз, его БД и Prometheus не перезапускались

    def test_new_version_does_not_start(self):
        self.rolled_back("the manager did not start", cp='[ "$1" = serve ] && exit 1', migration="BEGIN;\nCREATE TABLE zz_new (x);\nCOMMIT;\n")

    def test_new_version_is_not_ready(self):
        self.rolled_back("не готова", cp='[ "$1" = serve ] && export DGX_LITELLM_URL=http://127.0.0.1:1')

    def test_broken_migration(self):
        self.rolled_back("", migration="BEGIN;\nDELETE FROM settings;\nCREATE TABLE zz_a (x);\nCOMMIT;\nSELECT * FROM no_such_table;\n")

    def test_failed_checks_do_not_stop_the_manager(self):
        pid = self.sql("SELECT 1") and self.main_pid()
        self.rolled_back("SHA256SUMS", edit=lambda p: (p / "SHA256SUMS").write_text("0" * 64 + "  VERSION\n"))
        self.assertEqual(pid, self.main_pid())

    def by_hand(self, ok, *args, **kw):
        """Обновление из консоли: bash install.sh из распакованного пакета."""
        out = self.sh(*self.args(), *args, ok=ok, script=self.tree(**kw) / "install.sh")
        self.settled()
        return out

    def test_by_hand_good(self):
        out = self.by_hand(True, "--lan", cp="export DGX_NEW=1")
        self.assertIn("the new version works", out)
        self.assertNotRegex(out, "[а-яё]")                       # консоль говорит по-английски
        self.assertEqual((self.dir / "VERSION").read_text(), "99.1.0 abc1234 now\n")
        self.assertEqual(self.conf()["DGX_GATEWAY_HOST"], "0.0.0.0")      # флаги дошли
        self.assertIn("Listening:", out)

    def test_by_hand_goes_back(self):
        out = self.by_hand(False, "--lan", cp='[ "$1" = serve ] && exit 1',
                           migration="BEGIN;\nCREATE TABLE zz_new (x);\nCOMMIT;\n")
        self.assertIn("the previous version is back", out)
        self.assertNotRegex(out, "[а-яё]")
        self.assertIn("the manager did not start", out)
        self.assertNotIn("phase=", out)
        self.assertEqual(self.before, self.look())

    def test_by_hand_ctrl_c(self):
        def pause(p):
            f = p / "install.sh"
            f.write_text(f.read_text().replace('step "configuration"\n', 'step "configuration"\nsleep 100\n', 1))
        pkg = self.tree(edit=pause)
        p = subprocess.Popen(["bash", str(pkg / "install.sh"), *self.args()], env=self.env, stdout=subprocess.PIPE, text=True,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        said = []
        for line in p.stdout:
            said.append(line)
            if "== configuration" in line:
                os.killpg(p.pid, signal.SIGINT)                  # как Ctrl+C: всей группе терминала
        self.assertNotEqual(p.wait(60), 0)
        self.assertIn("the previous version is back", "".join(said))
        self.settled()
        self.assertEqual(self.before, self.look())

    def main_pid(self):
        if REAL:
            return self.ctl("show", "-p", "MainPID", "--value", f"dgx-cp{SUFFIX}").stdout.strip()
        return (self.stub / f"dgx-cp{SUFFIX}.pid").read_text()

    def test_power_cut_in_the_middle(self):
        def pause(p):                                            # код уже заменён, CP остановлен
            f = p / "install.sh"
            f.write_text(f.read_text().replace('step "configuration"\n', 'step "configuration"\nsleep 100\n', 1))
        self.package(edit=pause)
        self.api("POST", "/updates/install", {"file": NAME + ".tar"})
        end = time.monotonic() + 60
        while self.state().get("step") != "configuration":
            self.assertLess(time.monotonic(), end, self.state())
            time.sleep(0.2)
        self.assertNotEqual(self.before[0]["VERSION"], hashlib.sha256((self.dir / "VERSION").read_bytes()).hexdigest())
        unit = f"dgx-update{SUFFIX}"
        if REAL:
            self.ctl("kill", "-s", "KILL", unit)                 # systemd поднимает его снова сам
        else:
            os.kill(int((self.stub / f"{unit}.pid").read_text()), signal.SIGKILL)
            subprocess.run(["pkill", "-f", str(self.dir / "data/updates/package")], check=False)
            self.ctl("start", unit)                              # как при загрузке: юнит включён
        self.assertIn("прервалась", self.wait("rolled_back", "failed", "done")["error"])
        self.settled()
        self.assertEqual(self.before, self.look())


if __name__ == "__main__":
    if not REAL_CP.exists():
        sys.exit("нет cp/.venv/bin/dgx-cp — python3 -m venv cp/.venv && cp/.venv/bin/pip install -e 'cp[dev]'")
    unittest.main(verbosity=2)
