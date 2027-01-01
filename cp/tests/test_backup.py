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


def test_encrypted_backup(app, settings, tmp_path):
    from dgx_cp.age import decrypt, new_identity
    key, pub = new_identity()
    d, b = settings.data_dir, Backup(app.state.db, settings.data_dir)
    app.state.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('backup_recipient', ?)", (pub,))
    p = b.tick()
    assert p.name.endswith(".tar.gz.age") and oct(p.stat().st_mode & 0o777) == "0o600"
    raw = p.read_bytes()
    assert raw.startswith(b"age-encryption.org/v1\n") and b"SQLite" not in raw
    assert b.tick() is None                                   # возраст считается и по зашифрованным
    out = tmp_path / "b.tar.gz"
    with p.open("rb") as src, out.open("wb") as dst:
        decrypt(src, dst, key)
    with tarfile.open(out) as t:
        assert "registry.sqlite" in t.getnames() and any(n.startswith("pki") for n in t.getnames())
    assert sorted(x.name for x in (d / "backups").iterdir()) == [p.name]          # открытых остатков рядом нет


def test_rotation_counts_both_kinds(app, settings):
    from dgx_cp.age import new_identity
    d = settings.data_dir / "backups"
    d.mkdir()
    for i, tail in enumerate((".tar.gz", ".tar.gz.age", ".tar.gz")):
        (d / f"{PREFIX}2000010{i}T000000Z{tail}").write_bytes(b"old")
    p = make_backup(settings.data_dir, keep=2, gateway_db=False, recipient=new_identity()[1])
    assert sorted(x.name for x in d.iterdir()) == [f"{PREFIX}20000102T000000Z.tar.gz", p.name]


def test_backup_key_command(app, settings, tmp_path, monkeypatch, capsys):
    from dgx_cp.cli import main
    monkeypatch.setenv("DGX_DATA_DIR", str(settings.data_dir))
    old = make_backup(settings.data_dir, gateway_db=False)
    plain, mtime = old.read_bytes(), old.stat().st_mtime
    assert main(["backup-key", "show"]) == 0 and "not encrypted" in capsys.readouterr().out
    assert main(["backup-key", "set", "age1typo"]) == 1 and old.exists()
    capsys.readouterr()
    assert main(["backup-key", "new"]) == 0
    key = next(x.strip() for x in capsys.readouterr().out.splitlines() if "AGE-SECRET-KEY-1" in x)
    enc = old.with_name(old.name + ".age")
    assert not old.exists() and enc.stat().st_mtime == mtime  # прежние копии зашифрованы, порядок ротации сохранён
    for f in settings.data_dir.rglob("*"):                    # секретный ключ на узле не остаётся
        assert not f.is_file() or key.encode() not in f.read_bytes(), f
    kf, out = tmp_path / "k", tmp_path / "o.tar.gz"
    kf.write_text(key + "\n")
    assert main(["backup-open", str(enc), str(out), "--key", str(kf)]) == 0
    assert out.read_bytes() == plain and oct(out.stat().st_mode & 0o777) == "0o600"
    enc.write_bytes(enc.read_bytes()[:-5])
    out.unlink()
    assert main(["backup-open", str(enc), str(out), "--key", str(kf)]) == 1 and not out.exists()
    assert main(["backup-key", "off"]) == 0
    assert make_backup(settings.data_dir, gateway_db=False).suffix == ".gz"


def test_restore_script_opens_encrypted(app, settings, tmp_path):
    """restore.sh на каталоге установки с подменёнными службами: состояние из зашифрованной копии возвращается."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    from dgx_cp.age import new_identity
    repo = Path(__file__).resolve().parents[2]
    key, pub = new_identity()
    root = tmp_path / "dgx"
    (root / "scripts/spark").mkdir(parents=True)
    (root / ".venv/bin").mkdir(parents=True)
    (root / "data/backups").mkdir(parents=True)
    (root / "scripts/spark/lib.sh").write_text("stop_all() { :; }\nrestart_cp() { :; }\nrestart_agent() { :; }\n")
    cli = root / ".venv/bin/dgx-cp"
    cli.write_text(f'#!/bin/sh\nPYTHONPATH={repo}/cp exec {sys.executable} -m dgx_cp.cli "$@"\n')
    cli.chmod(0o755)
    app.state.db.execute("INSERT INTO settings (key, value) VALUES ('marker', 'from-backup')")
    made = make_backup(settings.data_dir, gateway_db=False, recipient=pub)
    arch = root / "data/backups" / made.name
    made.rename(arch)
    (root / "data/registry.sqlite").write_bytes(b"broken")
    (tmp_path / "key.txt").write_text(f"# created: …\n{key}\n")

    def run(*a):
        return subprocess.run(["bash", str(repo / "scripts/spark/restore.sh"), *a], cwd=tmp_path, text=True,  # noqa: S603, S607
                              capture_output=True, env={**os.environ, "DGX_STAGE_DIR": str(root), "TMPDIR": str(tmp_path)})
    assert made.name in run().stdout and "бэкапов нет" not in run().stdout
    r = run("--check", "--key", "key.txt", f"data/backups/{made.name}")
    assert r.returncode == 0 and "integrity ok" in r.stdout, r.stdout + r.stderr
    assert (root / "data/registry.sqlite").read_bytes() == b"broken"
    r = run("--key", "key.txt", f"data/backups/{made.name}")
    assert r.returncode == 0 and made.name in r.stdout, r.stdout + r.stderr
    con = sqlite3.connect(root / "data/registry.sqlite")
    assert con.execute("SELECT value FROM settings WHERE key='marker'").fetchone()[0] == "from-backup"
    (tmp_path / "key.txt").write_text(new_identity()[0])
    r = run("--key", "key.txt", f"data/backups/{made.name}")
    assert r.returncode != 0 and "другим ключом" in r.stderr
    assert not list(tmp_path.glob("tmp.*"))                     # открытая копия за собой убрана
