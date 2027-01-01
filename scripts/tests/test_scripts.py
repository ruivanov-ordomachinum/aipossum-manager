#!/usr/bin/env python3
"""Небольшие проверки скриптов узла: правило polkit, импорт комплекта, smoke vLLM, сканер уязвимостей.

Запуск: python3 scripts/tests/test_scripts.py  (node — для правила polkit, rsync — для комплекта)
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
NM = "org.freedesktop.NetworkManager."


class Polkit(unittest.TestCase):
    """network-admin.sh: агенту — только то, что он делает."""

    def answers(self, *asks):
        rule = subprocess.run(["bash", str(REPO / "scripts/network-admin.sh"), "rule"], check=True, capture_output=True, text=True,
                              env={**os.environ, "DGX_NET_USER": "spark"}).stdout
        js = ("let f; const polkit={addRule:g=>{f=g},Result:{YES:'yes'}};\n" + rule
              + f"\nconsole.log(JSON.stringify({json.dumps(asks)}.map(([id,user])=>f({{id}},{{user}})||null)))")
        return json.loads(subprocess.run(["node", "-e", js], check=True, capture_output=True, text=True).stdout)

    def test_only_needed_actions(self):
        need = ["network-control", "settings.modify.system", "checkpoint-rollback", "wifi.scan"]
        extra = ["sleep-wake", "enable-disable-network", "settings.modify.hostname", "settings.modify.global-dns", "reload",
                 "wifi.share.open"]
        got = self.answers(*[(NM + x, "spark") for x in need + extra], (NM + need[0], "guest"), ("org.freedesktop.login1.reboot", "spark"))
        self.assertEqual(got, ["yes"] * len(need) + [None] * (len(extra) + 2))

    def test_covers_what_agent_checks(self):
        go = (REPO / "agent/internal/netcfg/netcfg.go").read_text()
        ids = set(re.findall(r'"(org\.freedesktop\.NetworkManager\.[a-z.-]+)":', go))
        self.assertEqual(len(ids), 3)
        self.assertEqual(self.answers(*[(i, "spark") for i in sorted(ids)]), ["yes"] * 3)


class Kit(unittest.TestCase):
    """kit.py import: манифест с чужого диска не пишет мимо каталогов моделей."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home, self.kit = Path(t.name).resolve() / "home", Path(t.name).resolve() / "kit"
        (self.home / "dgx/data").mkdir(parents=True)
        (self.home / ".ssh").mkdir()
        con = sqlite3.connect(self.home / "dgx/data/registry.sqlite")
        with con:
            con.execute("CREATE TABLE settings (key TEXT, value TEXT)")
            con.execute("INSERT INTO settings VALUES ('mount_allowed_roots', '/home/rend/models,/home/rend/.cache/flashinfer')")
        con.close()
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            spec = importlib.util.spec_from_file_location("kit", REPO / "scripts/kit.py")
            self.mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.mod)

    def imp(self, *paths, home="/home/rend"):
        """Импорт комплекта с этими путями; → None (дошли до обращения к CP) или текст отказа."""
        files = []
        for p in paths:
            f = self.kit / "files" / p.lstrip("/")
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("data")
            files.append({"path": p, "bytes": 4})
        (self.kit / "manifest.json").write_text(json.dumps({"home": home, "files": files, "environments": [], "models": [],
                                                            "gateway": []}))

        class Reached(Exception):
            pass
        a = types.SimpleNamespace(kit=str(self.kit), dir=str(self.home / "dgx"), cp="", pw_file=None, client_key=None, start=False)
        with mock.patch.object(self.mod, "CP", side_effect=Reached), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            try:
                self.mod.do_import(a)
            except Reached:
                return None
            except SystemExit as e:
                return str(e.code)

    def test_model_files_are_imported(self):
        self.assertIsNone(self.imp("/home/rend/models/gguf/m.gguf", "/home/rend/.cache/flashinfer/x.so"))
        self.assertEqual((self.home / "models/gguf/m.gguf").read_text(), "data")
        self.assertTrue((self.home / ".cache/flashinfer/x.so").exists())

    def test_other_places_are_refused(self):
        for bad in ("/home/rend/.ssh/authorized_keys", "/home/rend/models/../.ssh/authorized_keys", "/home/rend/.bashrc",
                    "/home/rend/dgx/cp.local.env", str(self.home.parent / "elsewhere"), "/home/rend/models-other/x"):
            r = self.imp("/home/rend/models/ok.gguf", bad)
            self.assertIn("FAIL", r or "", bad)
            self.assertFalse((self.home / "models/ok.gguf").exists(), "отказ — до первого файла: " + bad)
        self.assertEqual(list((self.home / ".ssh").iterdir()), [])
        self.assertFalse((self.home.parent / "elsewhere").exists())

    def test_symlink_out_of_models_is_refused(self):
        (self.home / "models").mkdir()
        (self.home / "models/link").symlink_to(self.home / ".ssh")
        self.assertIn("FAIL", self.imp("/home/rend/models/link/authorized_keys") or "")
        self.assertEqual(list((self.home / ".ssh").iterdir()), [])

    def test_bad_home_in_manifest(self):
        for home in ("", "/", "/home/../etc"):
            self.assertIn("FAIL", self.imp("/home/rend/models/m.gguf", home=home) or "", home)


class SparkScripts(unittest.TestCase):
    def test_smoke_listens_on_localhost_and_runs_no_remote_script(self):
        s = (REPO / "scripts/spark/vllm_smoke.sh").read_text()
        self.assertRegex(s, r'-p "127\.0\.0\.1:\$PORT:\$PORT"')
        self.assertNotRegex(s, r"curl[^\n]*\|\s*(ba)?sh\b")
        self.assertNotIn('HF_TOKEN="$HF_TOKEN"', s, "токен в аргументах docker run виден в ps")

    def test_release_tools_are_pinned(self):
        """Всё, что исполняется при сборке пакета, задано дайджестом или хешем."""
        text = (REPO / "scripts/release.sh").read_text()
        code = "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))
        for ref in re.findall(r"\b(?:golang|node|python|postgres|prom/prometheus|searxng/searxng|ghcr\.io/[\w./-]+)[:@][\w.:@-]+", code):
            self.assertRegex(ref, r"@sha256:[0-9a-f]{64}$")
        self.assertRegex(code, r'PIP_PIN="pip==[\d.]+ --hash=sha256:[0-9a-f]{64}"')

    def test_images_with_docker_socket_are_pinned(self):
        """Сокет Docker = права root на узле: образ, которому его дают, — только по дайджесту."""
        seen = 0
        for p in sorted((REPO / "scripts").rglob("*.sh")):
            t = p.read_text().replace("\\\n", " ")
            for line in t.splitlines():
                if "docker run" in line and "docker.sock" in line:
                    seen += 1
                    vars_ = dict(re.findall(r"^(\w+)=(\S+)$", t, re.M))
                    line = re.sub(r'"?\$\{?(\w+)\}?"?', lambda m: vars_.get(m[1], m[0]), line)
                    self.assertRegex(line, r"@sha256:[0-9a-f]{64}", p.name)
        self.assertGreater(seen, 0)


if __name__ == "__main__":
    unittest.main()
