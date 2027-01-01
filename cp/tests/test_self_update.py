"""Обновление менеджера кнопкой: подготовка в CP (подпись, версия, согласие на перезапуск шлюза, передача runner).
Сама установка и возврат — scripts/tests/test_self_update.py."""
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from dgx_cp import __version__, relsig, updates
from dgx_cp.selfupdate import SelfUpdate

STEM = "dgx-spark-manager-99.1.0-abc1234-arm64"
TAR = STEM + ".tar"
FILES = (TAR, TAR + ".sha256", TAR + ".sha256.sig")
API = "/api/v1/updates"


def make_tar(path: Path, version="99.1.0", stem=STEM):
    with tarfile.open(path, "w") as t:
        for name, data in (("install.sh", b"exit 0\n"), ("VERSION", f"{version} abc1234 now\n".encode()), ("cp/x.py", b"")):
            i = tarfile.TarInfo(f"{stem}/{name}")
            i.size = len(data)
            t.addfile(i, io.BytesIO(data))


def keygen(*a):
    subprocess.run(["ssh-keygen", "-q", *a], check=True, capture_output=True)  # noqa: S603, S607


def sign(tar: Path, key: Path):
    sums = Path(f"{tar}.sha256")
    sums.write_text(f"{hashlib.sha256(tar.read_bytes()).hexdigest()}  {tar.name}\n")
    Path(f"{sums}.sig").unlink(missing_ok=True)
    keygen("-Y", "sign", "-n", "aipossum-release", "-f", str(key), str(sums))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Каталог установки с признаком install.sh, юнит CP и заглушка systemctl. До app: SelfUpdate берёт HOME при создании."""
    if not shutil.which("ssh-keygen"):
        pytest.skip("нет ssh-keygen")
    monkeypatch.setenv("HOME", str(tmp_path))
    units = tmp_path / ".config/systemd/user"
    units.mkdir(parents=True)
    (tmp_path / ".aipossum-install").write_text("state=installed\n")
    (units / "dgx-cp-t.service").write_text(f"[Service]\nWorkingDirectory={tmp_path}\nExecStart=x serve --port 8181\n")
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "systemctl").write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/systemctl.log\n[ "$2" != is-active ]\n')
    (stub / "systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub}:/usr/bin:/bin")
    for n in ("key", "other"):
        keygen("-t", "ed25519", "-N", "", "-f", str(tmp_path / n))
    monkeypatch.setattr(relsig, "RELEASE_KEYS", ((tmp_path / "key.pub").read_text(),))
    (tmp_path / "rel").mkdir()
    make_tar(tmp_path / "rel" / TAR)
    sign(tmp_path / "rel" / TAR, tmp_path / "key")
    return tmp_path


@pytest.fixture
def su(home, app, monkeypatch):
    monkeypatch.setattr(app.state.self_update, "_gateway_plan", lambda pkg: "none")
    return app.state.self_update


def until(ok):
    for _ in range(100):
        if ok():
            return True
        time.sleep(0.05)
    return False


def wait(admin, *phases):
    for _ in range(100):
        i = admin.get(API).json()["install"]
        if i.get("phase") in phases:
            return i
        time.sleep(0.05)
    raise AssertionError(i)


def upload(admin, home, names=FILES):
    for n in names:
        r = admin.put(f"{API}/files/{n}", content=(home / "rel" / n).read_bytes())
        assert r.status_code == 204, r.text


def test_only_package_installs_are_supported(admin):
    i = admin.get(API).json()["install"]
    assert i["supported"] is False and "install.sh" in i["reason"]
    assert admin.post(f"{API}/install", json={}).status_code == 409
    assert admin.put(f"{API}/files/{TAR}", content=b"x").status_code == 409


def test_retry_right_after_failure(home, su, admin, monkeypatch):
    """Состояние «не удалось» уже видно, а поток подготовки ещё завершается: повтор принимается."""
    save = su._save

    def slow(st, **kw):
        save(st, **kw)
        if kw.get("phase") == "failed":
            time.sleep(0.3)
    monkeypatch.setattr(su, "_save", slow)
    for _ in range(2):
        upload(admin, home, FILES[:2])
        assert admin.post(f"{API}/install", json={"file": TAR}).status_code == 202
        wait(admin, "failed")


def test_from_file(home, su, admin):
    assert admin.get(API).json()["install"] == {"supported": True}
    assert admin.post(f"{API}/install", json={"file": TAR}).status_code == 404          # ещё не загружен
    for bad in ("x.tar", STEM + ".zip", "..%2Fstate.json", TAR + ".md5"):
        assert admin.put(f"{API}/files/{bad}", content=b"x").status_code in (400, 404), bad
    old = TAR.replace("99.1.0", __version__)
    assert "более новую" in admin.put(f"{API}/files/{old}", content=b"x").json()["error"]["message"]
    assert admin.put(f"{API}/files/{TAR}.sha256", content=b"x" * 2000).status_code == 400

    upload(admin, home, FILES[:2])                                                       # подпись не приложена
    assert admin.post(f"{API}/install", json={"file": TAR}).status_code == 202
    assert "подпись пакета не принята" in wait(admin, "failed")["error"]
    assert not (su.work / "incoming").exists() and not (home / "systemctl.log").exists()

    upload(admin, home)
    assert admin.post(f"{API}/install", json={"file": TAR}).status_code == 202
    i = wait(admin, "starting")
    assert (i["from"], i["to"], i["source"]) == (__version__, "99.1.0", "file") and "error" not in i
    unit = (home / ".config/systemd/user/dgx-update-t.service").read_text()
    assert f"-I {su.work}/runner.py {home}" in unit and "WantedBy=default.target" in unit
    assert (su.work / "runner.py").is_file() and (su.work / "package" / STEM / "install.sh").is_file()
    log = home / "systemctl.log"                     # служба запускается после записи «starting» — дождаться команды
    assert until(lambda: log.exists() and "--user enable --now dgx-update-t" in log.read_text())
    st = json.loads((su.work / "state.json").read_text())
    assert (st["port"], st["suffix"], st["by"]) == (8181, "-t", "admin")
    assert admin.delete(f"{API}/install").status_code == 409                             # уже не отменить


def test_wrong_signature_or_content(home, su, admin):
    tar = home / "rel" / TAR
    sign(tar, home / "other")
    upload(admin, home)
    admin.post(f"{API}/install", json={"file": TAR})
    assert "чужим ключом" in wait(admin, "failed")["error"]
    make_tar(tar, version="99.2.0")
    sign(tar, home / "key")
    upload(admin, home)
    admin.post(f"{API}/install", json={"file": TAR})
    assert "не соответствует" in wait(admin, "failed")["error"]
    assert not (home / "systemctl.log").exists()


def test_from_github(home, su, admin, monkeypatch):
    asked = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            asked.append(self.path)
            f = home / "rel" / Path(self.path).name
            self.send_response(200 if f.exists() else 404)
            self.send_header("Content-Length", str(f.stat().st_size if f.exists() else 0))
            self.end_headers()
            if f.exists():
                self.wfile.write(f.read_bytes())

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    su.host = f"http://127.0.0.1:{srv.server_port}"
    names = list(FILES)
    su.fetch = lambda: updates.parse_release({"tag_name": "v99.1.0", "html_url": "https://github.com/o/r",
                                              "assets": [{"name": n} for n in names]})
    try:
        sign(home / "rel" / TAR, home / "other")
        assert admin.post(f"{API}/install", json={}).status_code == 202
        assert "чужим ключом" in wait(admin, "failed")["error"]
        assert not any(p.endswith(".tar") for p in asked)                                # до пакета дело не дошло
        sign(home / "rel" / TAR, home / "key")
        admin.post(f"{API}/install", json={})
        assert wait(admin, "starting")["source"] == "github"
        assert asked[-1] == f"/ruivanov-ordomachinum/aipossum-manager/releases/download/v99.1.0/{TAR}"
        names.pop()                                                                      # подписи в выпуске нет
        # прошлая передача ещё может запускать службу — до её конца новое обновление не принимается
        assert until(lambda: admin.post(f"{API}/install", json={}).status_code == 202)
        assert "нет подписанного пакета" in wait(admin, "failed")["error"]
        monkeypatch.setenv("DGX_UPDATE_CHECK", "0")
        assert admin.post(f"{API}/install", json={}).status_code == 409
    finally:
        srv.shutdown()


def test_gateway_restart_needs_consent(home, su, admin, monkeypatch):
    monkeypatch.setattr(su, "_gateway_plan", lambda pkg: "recreate")
    for _ in range(2):
        upload(admin, home)
        admin.post(f"{API}/install", json={"file": TAR})
        wait(admin, "confirm")
        assert not (home / "systemctl.log").exists()
        if _ == 0:
            assert admin.delete(f"{API}/install").json()["install"]["phase"] == "cancelled"
            assert not (su.work / "package").exists()
    assert admin.post(f"{API}/install", json={"restart_gateway": True}).status_code == 202
    wait(admin, "starting")


def test_busy_and_interrupted(home, su, admin, app):
    con = app.state.db
    con.execute("INSERT INTO node (id, name, status) VALUES ('n1', 'spark-2', 'online')")
    con.execute("INSERT INTO operation (id, kind, status, payload, created_at_ms) VALUES"
                " ('o','start','running','{\"node_id\": \"n1\", \"model_id\": \"gone\"}',1763142007000)")
    why = admin.post(f"{API}/install", json={}).json()["error"]["message"]                # видно, чего ждать
    assert all(x in why for x in ("другая операция", "запуск модели", "spark-2", "2025-11-14 17:40 UTC")), why
    su._save({}, phase="downloading", to="99.1.0")
    assert SelfUpdate(app.state.db, su.data).status()["phase"] == "failed"
    su._save({}, phase="installing", to="99.1.0")                                        # этим занят runner — не трогаем
    assert SelfUpdate(app.state.db, su.data).status()["phase"] == "installing"


def test_gateway_plan_runs_the_new_code(su, tmp_path):
    plan = lambda: SelfUpdate._gateway_plan(su, tmp_path / "new")  # noqa: E731 — настоящий метод, не заглушка из su
    pkg = tmp_path / "new/cp/dgx_cp"
    pkg.mkdir(parents=True)
    assert plan() == "unknown"                                                           # код новой версии не запустился
    (pkg / "__init__.py").touch()
    (pkg / "cli.py").write_text("def main(a):\n    print('restart' if a == ['gateway-plan'] else '?')\n    return 0\n")
    assert plan() == "restart"
