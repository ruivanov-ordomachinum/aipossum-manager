"""Бэкап CP (dev-plan Этап 6: RTO 300 с / RPO 24 ч).

Архив data_dir/backups/dgx-backup-<UTC>.tar.gz (0600, каталог 0700) содержит всё, без чего CP не поднять
с прежним состоянием:
- registry.sqlite — консистентная копия через sqlite backup API (CP работает, WAL не мешает);
- keys/, pki/ — ключи JWT и CA узлов (без них агенты пришлось бы сопрягать заново);
- gateway/gateway.env, gateway/db.env — master key, DATABASE_URL и пароль Postgres шлюза (секреты! поэтому 0600;
  шифрование — отдельный пункт Этапа 6);
- gateway-db.sql — pg_dump своего Postgres шлюза (dgx-gateway-db, scripts/spark/gateway-db.sh), если он запущен:
  виртуальные ключи, пользователи, бюджеты; данные LiteLLM_SpendLogs не входят (сотни МБ журнала трат).
Раз в settings.backup_interval_h (24) часа + хранится settings.backup_keep (14) последних.
Восстановление — scripts/spark/restore.sh <архив> (CP остановлен, текущее состояние откладывается рядом).
Ручной запуск: python -m dgx_cp.backup [data_dir]
"""

from __future__ import annotations

import io
import logging
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from .db import setting

log = logging.getLogger("dgx_cp.backup")
PREFIX = "dgx-backup-"
INCLUDE_DIRS = ("keys", "pki")
INCLUDE_FILES = ("gateway/gateway.env", "gateway/db.env")
GATEWAY_DB = "dgx-gateway-db"
PG_DUMP = ("PGPASSWORD=\"$POSTGRES_PASSWORD\" exec pg_dump -h 127.0.0.1 -p 15432 -U litellm --no-owner --no-acl"
           " --exclude-table-data='\"LiteLLM_SpendLogs\"' litellm")


def dump_gateway_db(out: Path, timeout_s: float = 600) -> str:
    """pg_dump своего Postgres шлюза в out → 'ok' | 'absent' | 'error: …' (бэкап реестра от этого не зависит)."""
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", GATEWAY_DB],  # noqa: S603, S607
                           capture_output=True, text=True, timeout=30, check=False)
        if r.returncode != 0 or r.stdout.strip() != "true":
            return "absent"
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            r = subprocess.run(["docker", "exec", GATEWAY_DB, "sh", "-c", PG_DUMP],  # noqa: S603, S607
                               stdout=f, stderr=subprocess.PIPE, timeout=timeout_s, check=False)
        if r.returncode != 0:
            return "error: " + " ".join(r.stderr.decode(errors="replace").split())[-300:]
        return "ok"
    except FileNotFoundError:                       # нет docker (dev, тесты)
        return "absent"
    except (OSError, subprocess.SubprocessError) as e:
        return f"error: {e}"


def make_backup(data_dir: Path, keep: int = 14, gateway_db: bool = True) -> Path:
    out_dir = data_dir / "backups"
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    out_dir.chmod(0o700)
    name = PREFIX + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + ".tar.gz"
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        snap = Path(tmp) / "registry.sqlite"
        src = sqlite3.connect(f"file:{data_dir / 'registry.sqlite'}?mode=ro", uri=True)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)
            ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
            ver = dst.execute("PRAGMA user_version").fetchone()[0]
        finally:
            dst.close()
            src.close()
        if ok != "ok":
            raise RuntimeError(f"integrity_check копии: {ok}")
        gw = dump_gateway_db(Path(tmp) / "gateway-db.sql") if gateway_db else "absent"
        if gw.startswith("error"):
            log.warning("бэкап: pg_dump Postgres шлюза не удался — %s", gw)
        part = out_dir / (name + ".part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w:gz") as tar:
            tar.add(snap, "registry.sqlite")
            for d in INCLUDE_DIRS:
                if (data_dir / d).is_dir():
                    tar.add(data_dir / d, d)
            for rel in INCLUDE_FILES:
                if (data_dir / rel).is_file():
                    tar.add(data_dir / rel, rel)
            if gw == "ok":
                tar.add(Path(tmp) / "gateway-db.sql", "gateway-db.sql")
            meta = f"schema_version={ver}\ncreated_unix={int(time.time())}\ngateway_db={gw}\n".encode()
            info = tarfile.TarInfo("BACKUP-INFO")
            info.size, info.mtime = len(meta), int(time.time())
            tar.addfile(info, io.BytesIO(meta))
        part.replace(out_dir / name)
    for old in sorted(out_dir.glob(PREFIX + "*.tar.gz"))[:-keep or None]:
        old.unlink()
    return out_dir / name


def last_backup_age_s(data_dir: Path) -> float | None:
    files = sorted((data_dir / "backups").glob(PREFIX + "*.tar.gz"))
    return time.time() - files[-1].stat().st_mtime if files else None


class Backup(threading.Thread):
    def __init__(self, con: sqlite3.Connection, data_dir: Path, check_s: float = 600):
        super().__init__(name="backup", daemon=True)
        self.con, self.dir, self.check = con, data_dir, check_s
        self.stop_event = threading.Event()
        self.last_error: str | None = None

    def tick(self) -> Path | None:
        interval = float(setting(self.con, "backup_interval_h", "24") or 24) * 3600
        age = last_backup_age_s(self.dir)
        if age is not None and age < interval:
            return None
        p = make_backup(self.dir, int(setting(self.con, "backup_keep", "14") or 14))
        log.info("бэкап: %s (%.1f МБ)", p.name, p.stat().st_size / 1e6)
        return p

    def run(self) -> None:
        while True:
            try:
                self.tick()
                self.last_error = None
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e)
                log.exception("backup failed")
            if self.stop_event.wait(self.check):
                return


if __name__ == "__main__":
    d = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DGX_DATA_DIR", "/var/lib/dgx"))
    print(make_backup(d))
