"""Реестр SQLite (ADR-001 §3): подключение и миграции из db/migrations."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_NUM_RE = re.compile(r"^(\d{4})_")
_lock = threading.RLock()


def now_ms() -> int:
    return int(time.time() * 1000)


class _Result:
    """Результат запроса, полностью прочитанный под замком: курсор одного на процесс соединения
    нельзя дочитывать параллельно из разных потоков (sqlite3 InterfaceError / испорченные строки)."""

    __slots__ = ("_rows", "_i", "rowcount", "lastrowid", "description")

    def __init__(self, cur: sqlite3.Cursor):
        self._rows, self._i = cur.fetchall(), 0
        self.rowcount, self.lastrowid, self.description = cur.rowcount, cur.lastrowid, cur.description

    def fetchone(self):
        if self._i >= len(self._rows):
            return None
        self._i += 1
        return self._rows[self._i - 1]

    def fetchall(self) -> list:
        out, self._i = self._rows[self._i:], len(self._rows)
        return out

    def __iter__(self):
        return iter(self.fetchall())


class _Connection(sqlite3.Connection):
    """Одно соединение на процесс (sync-роуты в threadpool, фоновые потоки): каждый запрос целиком —
    выполнение и чтение строк — под процессным замком. Транзакция tx() держит тот же RLock, так что
    чтения других потоков не видят её незакоммиченных изменений и не вклиниваются в неё."""

    def execute(self, sql, parameters=(), /):  # type: ignore[override]
        with _lock:
            return _Result(super().execute(sql, parameters))

    def executemany(self, sql, seq, /):  # type: ignore[override]
        with _lock:
            return _Result(super().executemany(sql, seq))

    def executescript(self, script, /):  # type: ignore[override]
        with _lock:
            return super().executescript(script)


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10, factory=_Connection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=5000")
    return con


def migrate(con: sqlite3.Connection, migrations_dir: Path) -> list[str]:
    """Применяет недостающие миграции по порядку (та же семантика, что db/migrate.py).

    Файлы миграций сами содержат BEGIN; … COMMIT; — отметку о применении вставляем
    перед последним COMMIT, чтобы схема и schema_migration менялись атомарно.
    """
    con.execute(
        "CREATE TABLE IF NOT EXISTS schema_migration ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at_ms INTEGER NOT NULL)"
    )
    done = {r[0] for r in con.execute("SELECT version FROM schema_migration")}
    applied: list[str] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        m = _NUM_RE.match(path.name)
        if not m or int(m.group(1)) in done:
            continue
        ver = int(m.group(1))
        sql = path.read_text(encoding="utf-8")
        name = path.name.replace("'", "''")
        mark = (f"INSERT INTO schema_migration (version, name, applied_at_ms) VALUES ({ver}, '{name}', {now_ms()});\n"  # noqa: S608 — ver int, name экранировано
                f"PRAGMA user_version={ver};\n")
        cut = sql.upper().rfind("COMMIT;")
        script = sql[:cut] + mark + sql[cut:] if cut >= 0 else f"BEGIN;\n{sql}\n;{mark}COMMIT;\n"
        with _lock:
            try:
                con.executescript(script)
            except sqlite3.Error:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        applied.append(path.name)
    return applied


@contextmanager
def tx(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Транзакция записи. Соединение одно на процесс (sync-роуты идут в threadpool),
    поэтому записи сериализуются процессным замком."""
    with _lock:
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")


def close(con: sqlite3.Connection) -> None:
    """Закрыть под тем же замком, что и записи: не посреди чужой транзакции."""
    with _lock:
        con.close()


def setting(con: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default
