#!/usr/bin/env python3
"""SQLite registry migrator (ADR-000 §1). stdlib-only.

Использование:
    python3 db/migrate.py PATH.db            # применить все миграции по порядку
Идемпотентен: каждое применение обёрнуто в транзакцию и помечается в schema_migration;
повторный прогон — no-op. PRAGMA user_version = максимальный применённый номер.
"""
import re
import sqlite3
import sys
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
NUM_RE = re.compile(r"^(\d{4})_")


def applied_versions(con: sqlite3.Connection) -> set[int]:
    row = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migration'"
    ).fetchone()
    if not row:
        return set()
    return {r[0] for r in con.execute("SELECT version FROM schema_migration")}


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    db_path = Path(sys.argv[1])
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(
        "CREATE TABLE IF NOT EXISTS schema_migration ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at_ms INTEGER NOT NULL)"
    )
    done = applied_versions(con)
    count = 0
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        m = NUM_RE.match(path.name)
        if not m:
            print(f"SKIP (no numeric prefix): {path.name}")
            continue
        ver = int(m.group(1))
        if ver in done:
            continue
        sql = path.read_text(encoding="utf-8")
        con.execute("BEGIN")
        try:
            con.executescript(sql)
            import time

            con.execute(
                "INSERT INTO schema_migration (version, name, applied_at_ms) VALUES (?,?,?)",
                (ver, path.name, int(time.time() * 1000)),
            )
            con.execute(f"PRAGMA user_version={ver}")
            con.execute("COMMIT")
        except sqlite3.Error as e:
            con.execute("ROLLBACK")
            print(f"FAIL {path.name}: {e}")
            con.close()
            return 1
        count += 1
        print(f"APPLIED {path.name}")
    con.close()
    print(f"OK: {count} миграций применено ({db_path})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
