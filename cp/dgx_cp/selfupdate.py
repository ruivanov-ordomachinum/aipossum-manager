"""Обновление менеджера кнопкой: скачать выпуск (или взять загруженный файл), проверить подпись, распаковать и передать
дело update_runner.py — он ставит пакет, проверяет новую версию и при неудаче возвращает прежнюю.

Само не запускается никогда: только администратор и только на версию новее. Подпись проверяют ключи работающей версии,
до распаковки. Если новая версия перезапустит шлюз, ход останавливается на «confirm» и ждёт согласия: клиенты шлюза
отключатся. Состояние — data/updates/state.json: до передачи его пишет CP, после — только runner.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, update_runner
from .db import now_ms
from .errors import ApiError
from .relsig import SignatureError, verify, verify_package
from .updates import fetch_latest, parse_version, repo

log = logging.getLogger("dgx_cp.selfupdate")
NAME = re.compile(r"dgx-spark-manager-(\d{1,5}\.\d{1,5}\.\d{1,5})-[0-9a-z]{1,40}-arm64\.tar")
SMALL = {".sha256": 1024, ".sha256.sig": 4096}
SPARE = 10 << 30                        # столько свободного места требует и install.sh
OURS, RUNNERS = ("downloading", "verifying", "unpacking"), ("starting", "installing", "rolling_back")
PUBLIC = ("phase", "from", "to", "source", "step", "progress_pct", "error", "restart_gateway",
          "started_at_ms", "finished_at_ms")


def newer(name: str) -> str:
    """Имя пакета → его версия; не пакет или не новее установленной — ApiError."""
    m = NAME.fullmatch(name)
    if not m:
        raise ApiError("bad_request", "это не пакет менеджера: нужен dgx-spark-manager-<версия>-<сборка>-arm64.tar")
    if (parse_version(m[1]) or (0,)) <= (parse_version(__version__) or (0,)):
        raise ApiError("conflict", f"в пакете версия {m[1]}, установлена {__version__} — обновиться можно только на более новую")
    return m[1]


class Cancelled(Exception):
    pass


class SelfUpdate:
    def __init__(self, con, data_dir: Path):
        self.con, self.data, self.root = con, data_dir, data_dir.resolve().parent
        self.work, self.incoming = data_dir / "updates", data_dir / "updates" / "incoming"
        self.units = Path.home() / ".config/systemd/user"
        self.host, self.fetch = "https://github.com", fetch_latest
        self._lock, self._stop = threading.Lock(), threading.Event()
        self._thread: threading.Thread | None = None
        st = self._state()
        if st.get("phase") in OURS:
            self._save(st, phase="failed", error="менеджер перезапустился во время подготовки, ничего не изменено",
                       finished_at_ms=now_ms())

    # ── состояние ──
    def _state(self) -> dict:
        try:
            return json.loads((self.work / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, st: dict, **kw) -> None:
        st.update(kw)
        self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.work / "state.json.tmp"
        tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.work / "state.json")

    def _suffix(self) -> str | None:
        """Суффикс юнитов этой установки (install.sh --suffix); None — юнита нет."""
        for f in sorted(self.units.glob("dgx-cp*.service")):
            if f"WorkingDirectory={self.root}" in f.read_text(encoding="utf-8", errors="replace").splitlines():
                return f.name.removeprefix("dgx-cp").removesuffix(".service")
        return None

    def unsupported(self) -> str | None:
        if not (self.root / ".aipossum-install").is_file():
            return "эта установка сделана не из пакета (install.sh) — обновляйте её так же, как ставили"
        if self._suffix() is None:
            return "менеджер запущен не службой systemd --user — обновите его через install.sh"
        return None

    def status(self) -> dict:
        st = self._state()
        why = self.unsupported()
        return {"supported": why is None, **({"reason": why} if why else {}),
                **{k: st[k] for k in PUBLIC if st.get(k) is not None}}

    def _busy(self) -> str | None:
        if self.con.execute("SELECT 1 FROM operation WHERE status IN ('queued','running')"
                            " AND kind NOT IN ('logs','net','weights_scan') LIMIT 1").fetchone():
            return "идёт другая операция (запуск модели, загрузка, установка движка) — дождитесь её конца"
        if self.con.execute("SELECT 1 FROM bench_run WHERE status='running' LIMIT 1").fetchone():
            return "идёт бенчмарк — дождитесь его конца или остановите"
        return None

    def _runner_alive(self, st: dict) -> bool:
        return subprocess.run(["systemctl", "--user", "is-active", "-q", f"dgx-update{st.get('suffix', '')}"],  # noqa: S603, S607
                              capture_output=True, timeout=30, check=False).returncode == 0

    # ── файл с этого компьютера ──
    def incoming_path(self, name: str, size: int) -> Path:
        """Куда писать загружаемый файл (до переименования — с хвостом .part)."""
        tail = next((t for t in (".sha256.sig", ".sha256") if name.endswith(t)), "")
        newer(name.removesuffix(tail))
        if why := self.unsupported():
            raise ApiError("conflict", why)
        if self._state().get("phase") in OURS + RUNNERS:
            raise ApiError("conflict", "обновление уже идёт")
        if tail and size > SMALL[tail]:
            raise ApiError("bad_request", f"{name}: файл слишком большой для суммы или подписи")
        self.incoming.mkdir(mode=0o700, parents=True, exist_ok=True)
        stem = name.removesuffix(tail)
        for f in self.incoming.iterdir():                   # пакет хранится один
            if not f.name.startswith(stem):
                f.unlink()
        self._room(size)
        return self.incoming / name

    def _room(self, size: int) -> None:
        need = size * 2 + SPARE                             # пакет и он же распакованный
        free = shutil.disk_usage(self.data).free
        if free < need:
            raise ApiError("conflict", f"мало места на диске: нужно {need >> 30} ГБ, свободно {free >> 30} ГБ")

    # ── запуск ──
    def start(self, file: str | None, by: str, restart_gateway: bool = False) -> None:
        with self._lock:
            if why := self.unsupported() or self._busy():
                raise ApiError("conflict", why)
            st = self._state()
            if self._thread and self._thread.is_alive() or st.get("phase") in RUNNERS and self._runner_alive(st):
                raise ApiError("conflict", "обновление уже идёт")
            if st.get("phase") == "confirm" and restart_gateway:
                st["restart_gateway"] = True
                target, args = self._handover, (st,)
            else:
                to = newer(file) if file else None
                if file and not (self.incoming / file).is_file():
                    raise ApiError("not_found", "файл не загружен")
                st = {"phase": "downloading" if not file else "verifying", "from": __version__, "to": to, "by": by,
                      "source": "file" if file else "github", "started_at_ms": now_ms(), "restart_gateway": restart_gateway}
                self._save(st)
                target, args = self._prepare, (st, file)
            log.info("manager update requested by %s: %s", by, file or "latest release")
            self._stop.clear()
            self._thread = threading.Thread(target=self._guard, args=(target, *args), name="self-update", daemon=True)
            self._thread.start()

    def cancel(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive() and self._state().get("phase") in OURS:
                self._stop.set()
                return
            st = self._state()
            if st.get("phase") != "confirm":
                raise ApiError("conflict", "отменять нечего: установка уже идёт или закончилась")
            self._clean()
            self._save(st, phase="cancelled", finished_at_ms=now_ms())

    def close(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _clean(self) -> None:
        for d in ("incoming", "package"):
            shutil.rmtree(self.work / d, ignore_errors=True)

    def _guard(self, f, st: dict, *a) -> None:
        try:
            f(st, *a)
        except Cancelled:
            self._clean()
            self._save(st, phase="cancelled", progress_pct=None, finished_at_ms=now_ms())
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, ApiError | SignatureError | OSError | ValueError | tarfile.TarError):
                log.exception("manager update failed")
            why = e.message if isinstance(e, ApiError) else str(getattr(e, "reason", None) or e)
            if isinstance(e, SignatureError):
                why = "подпись пакета не принята: " + why
            elif isinstance(e, urllib.error.HTTPError):
                why = f"GitHub ответил {e.code}"
            self._clean()
            self._save(st, phase="failed", progress_pct=None, error=why[:600], finished_at_ms=now_ms())

    def _tick(self) -> None:
        if self._stop.is_set():
            raise Cancelled

    # ── подготовка: CP работает, ничего не меняется ──
    def _download(self, st: dict) -> str:
        rel = self.fetch()
        st["to"] = rel["version"]
        if not rel.get("file"):
            raise ApiError("conflict", f"в выпуске {rel['version']} нет подписанного пакета")
        name = rel["file"]
        newer(name)
        shutil.rmtree(self.incoming, ignore_errors=True)
        self.incoming.mkdir(mode=0o700, parents=True)
        base = f"{self.host}/{repo()}/releases/download/{urllib.parse.quote(rel['tag'], safe='')}/"
        for tail, most in SMALL.items():
            with self._open(base + name + tail) as r:
                (self.incoming / (name + tail)).write_bytes(r.read(most + 1))
        # подпись суммы — до скачивания самого пакета: чужой не займёт ни сеть, ни диск
        verify((self.incoming / (name + ".sha256")).read_bytes(),
               (self.incoming / (name + ".sha256.sig")).read_text(encoding="ascii", errors="replace"))
        with self._open(base + name) as r, (self.incoming / name).open("wb") as f:
            total, got, shown = int(r.headers.get("Content-Length") or 0), 0, -1
            self._room(total)
            while chunk := r.read(1 << 20):
                self._tick()
                f.write(chunk)
                got += len(chunk)
                if total and (pct := got * 100 // total) != shown:
                    shown = pct
                    self._save(st, progress_pct=pct)
        if total and got != total:
            raise OSError("связь прервалась — пакет скачан не полностью")
        return name

    @staticmethod
    def _open(url: str):
        return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "aipossum-manager"}), timeout=60)  # noqa: S310 — адрес собран выше

    def _prepare(self, st: dict, file: str | None) -> None:
        name = file or self._download(st)
        self._save(st, phase="verifying", progress_pct=None)
        tar = self.incoming / name
        verify_package(tar)
        self._tick()
        self._save(st, phase="unpacking")
        out = self.work / "package"
        shutil.rmtree(out, ignore_errors=True)
        self._room(0)
        with tarfile.open(tar) as t:
            for m in t:
                self._tick()
                t.extract(m, out, filter="data")
        pkg = out / name.removesuffix(".tar")
        if not (pkg / "install.sh").is_file() or (pkg / "VERSION").read_text(encoding="utf-8").split()[0] != st["to"]:
            raise ValueError("содержимое пакета не соответствует его имени")
        tar.unlink()
        self._save(st, package=str(pkg.resolve()))
        plan = self._gateway_plan(pkg)
        log.info("manager update %s: gateway plan %s", st["to"], plan)
        if plan not in ("none", "off", "blocked", "run") and not st["restart_gateway"]:
            self._save(st, phase="confirm")
            return
        self._handover(st)

    def _gateway_plan(self, pkg: Path) -> str:
        """Что новая версия сделает с работающим шлюзом: спрашиваем её собственный код. Не ответил — «unknown»."""
        # assert: установленный dgx_cp не должен ответить вместо нового
        code = ("import sys, dgx_cp; assert dgx_cp.__file__.startswith(sys.argv[1]);"
                " from dgx_cp.cli import main; sys.exit(main(['gateway-plan']))")
        try:
            r = subprocess.run([sys.executable, "-P", "-c", code, str(pkg)],  # noqa: S603
                               env={**os.environ, "PYTHONPATH": str(pkg / "cp"), "DGX_DATA_DIR": str(self.data)}, cwd=pkg,
                               capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return "unknown"
        out = r.stdout.split()
        return out[-1] if r.returncode == 0 and out else "unknown"

    # ── передача ──
    def _handover(self, st: dict) -> None:
        if why := self._busy():                             # пока качали, могли запустить модель
            raise ApiError("conflict", why)
        self._tick()
        suffix = self._suffix()
        python = shutil.which("python3")
        if suffix is None or not python:
            raise ValueError("нет службы менеджера или python3")
        port = re.search(r"--port (\d+)", (self.units / f"dgx-cp{suffix}.service").read_text(encoding="utf-8"))
        if not port:
            raise ValueError(f"в службе dgx-cp{suffix} не указан --port")
        runner = self.work / "runner.py"
        shutil.copyfile(update_runner.__file__, runner)
        unit = f"dgx-update{suffix}"
        (self.units / f"{unit}.service").write_text(
            f"[Unit]\nDescription=AIPossum Manager update ({self.root})\n\n"
            f"[Service]\nWorkingDirectory={self.root}\nExecStart={python} -I {runner.resolve()} {self.root}\n"
            "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n", encoding="utf-8")
        self._save(st, phase="starting", suffix=suffix, port=int(port[1]), progress_pct=None)
        try:
            for a in (["daemon-reload"], ["enable", "--now", unit]):
                subprocess.run(["systemctl", "--user", *a], check=True, capture_output=True, text=True, timeout=60)  # noqa: S603, S607
        except subprocess.SubprocessError as e:
            (self.units / f"{unit}.service").unlink(missing_ok=True)
            raise ValueError("служба обновления не запустилась: " + str(getattr(e, "stderr", None) or e)[:300]) from e
