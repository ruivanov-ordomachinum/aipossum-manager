"""Бэкап CP: консистентный снимок реестра + ключи + gateway.env, права 0600, ротация."""

import sqlite3
import tarfile

from dgx_cp.backup import PREFIX, Backup, make_backup


def test_backup_contents_and_rotation(app, settings):
    d = settings.data_dir
    (d / "gateway").mkdir(exist_ok=True)
    (d / "gateway" / "gateway.env").write_text("LITELLM_MASTER_KEY=x\n")
    app.state.db.execute("INSERT INTO settings (key, value) VALUES ('marker', 'before-backup')")
    p = make_backup(d, keep=2)
    assert oct(p.stat().st_mode & 0o777) == "0o600" and oct((d / "backups").stat().st_mode & 0o777) == "0o700"
    with tarfile.open(p) as t:
        names = t.getnames()
        assert {"registry.sqlite", "gateway/gateway.env", "BACKUP-INFO"} <= set(names)
        assert any(n.startswith("keys") for n in names) and any(n.startswith("pki") for n in names)
        t.extract("registry.sqlite", d / "x", filter="data")
    con = sqlite3.connect(d / "x" / "registry.sqlite")
    assert con.execute("SELECT value FROM settings WHERE key='marker'").fetchone()[0] == "before-backup"
    assert con.execute("PRAGMA user_version").fetchone()[0] >= 8
    for i in range(3):
        (d / "backups" / f"{PREFIX}2000010{i}T000000Z.tar.gz").write_bytes(b"old")
    make_backup(d, keep=2)
    assert len(list((d / "backups").glob(PREFIX + "*.tar.gz"))) == 2


def test_thread_respects_interval(app, settings):
    b = Backup(app.state.db, settings.data_dir)
    assert b.tick() is not None and b.tick() is None          # второй раз — рано, интервал 24 ч
    app.state.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('backup_interval_h', '0')")
    assert b.tick() is not None


def test_gateway_db_dump_included(app, settings, monkeypatch):
    import subprocess
    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        if args[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(args, 0, "true\n", "")
        kw["stdout"].write(b"-- dump\nCREATE TABLE \"LiteLLM_VerificationToken\" ();\n")
        return subprocess.CompletedProcess(args, 0, None, b"")
    monkeypatch.setattr("dgx_cp.backup.subprocess.run", fake_run)
    p = make_backup(settings.data_dir)
    with tarfile.open(p) as t:
        assert "gateway-db.sql" in t.getnames()
        assert b"VerificationToken" in t.extractfile("gateway-db.sql").read()
        assert b"gateway_db=ok" in t.extractfile("BACKUP-INFO").read()
    dump = calls[1][-1]
    assert "pg_dump" in dump and "LiteLLM_SpendLogs" in dump and "PGPASSWORD" in dump and "$POSTGRES_PASSWORD" in dump


def test_gateway_db_dump_failure_keeps_backup(app, settings, monkeypatch):
    import subprocess

    def fake_run(args, **kw):
        if args[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(args, 0, "true\n", "")
        return subprocess.CompletedProcess(args, 1, None, b"pg_dump: error:\nconnection refused")
    monkeypatch.setattr("dgx_cp.backup.subprocess.run", fake_run)
    p = make_backup(settings.data_dir)
    with tarfile.open(p) as t:
        assert "gateway-db.sql" not in t.getnames() and "registry.sqlite" in t.getnames()
        assert b"gateway_db=error: pg_dump: error: connection refused" in t.extractfile("BACKUP-INFO").read()
