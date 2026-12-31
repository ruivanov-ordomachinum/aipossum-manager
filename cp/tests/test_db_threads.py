"""Одно соединение на процесс читают параллельные потоки: без замка — InterfaceError / испорченные строки."""

import threading

from dgx_cp.db import connect, tx


def test_parallel_reads_and_writes(tmp_path):
    con = connect(tmp_path / "t.sqlite")
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER NOT NULL, b TEXT NOT NULL)")
    with tx(con):
        con.executemany("INSERT INTO t (a, b) VALUES (?, ?)", [(i, str(i)) for i in range(200)])
    errors: list[BaseException] = []

    def reader():
        try:
            for _ in range(300):
                rows = con.execute("SELECT a, b FROM t ORDER BY id").fetchall()
                assert len(rows) >= 200 and all(r["a"] is not None and str(r["a"]) == r["b"] for r in rows)
                assert con.execute("SELECT count(*) FROM t").fetchone()[0] >= 200
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    def writer():
        try:
            for i in range(100):
                with tx(con):
                    con.execute("INSERT INTO t (a, b) VALUES (?, ?)", (1000 + i, str(1000 + i)))
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=reader) for _ in range(6)] + [threading.Thread(target=writer)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors, errors[:3]
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 300
    r = con.execute("SELECT * FROM t WHERE id=1")
    assert r.fetchone()["a"] == 0 and r.fetchone() is None
