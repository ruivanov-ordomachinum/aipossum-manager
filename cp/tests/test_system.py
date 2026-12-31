import sqlite3

from dgx_cp.db import connect, migrate


def test_healthz_root_and_api(client):
    for path in ("/healthz", "/api/v1/healthz", "/readyz", "/api/v1/readyz"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text)


def test_readyz_503_when_dependency_down(settings, tmp_path):
    from dataclasses import replace

    from fastapi.testclient import TestClient

    from dgx_cp.app import create_app

    s = replace(settings, data_dir=tmp_path / "d2", prometheus_url="http://127.0.0.1:9")
    with TestClient(create_app(s)) as c:
        r = c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["error"]["details"]["checks"] == {"registry": True, "prometheus": False}


def test_migrate_idempotent(settings, tmp_path):
    con = connect(tmp_path / "m.sqlite")
    first = migrate(con, settings.migrations_dir)
    assert first == ["0001_registry_base.sql", "0002_defaults.sql", "0003_adr001.sql", "0004_model_mounts_env.sql",
                     "0005_vllm_overhead.sql", "0006_ttft_threshold.sql", "0007_llamacpp.sql", "0008_model_protected.sql",
                     "0009_cache_threshold.sql", "0010_weights_inventory.sql",
                     "0011_vllm_jit_defaults.sql", "0012_model_sampling.sql", "0013_bench.sql",
                     "0014_request_log_keys.sql", "0015_node_address.sql", "0016_user_prefs.sql",
                     "0017_model_replicas.sql", "0018_weights_gguf_files.sql", "0019_soc_thresholds.sql",
                     "0020_comfyui_models.sql", "0021_engine_comfyui.sql", "0022_access_keys.sql", "0023_token_hosts.sql"]
    assert migrate(con, settings.migrations_dir) == []
    assert con.execute("PRAGMA user_version").fetchone()[0] == 23
    assert con.execute("SELECT count(*) FROM schema_migration").fetchone()[0] == 23


def test_migrate_failure_is_atomic(tmp_path):
    d = tmp_path / "mig"
    d.mkdir()
    (d / "0001_ok.sql").write_text("BEGIN;\nCREATE TABLE a (x INTEGER);\nCOMMIT;\n")
    (d / "0002_bad.sql").write_text("BEGIN;\nCREATE TABLE b (x INTEGER);\nINSERT INTO nope VALUES (1);\nCOMMIT;\n")
    con = connect(tmp_path / "m.sqlite")
    try:
        migrate(con, d)
    except sqlite3.Error:
        pass
    else:
        raise AssertionError("ожидалась ошибка")
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "a" in tables and "b" not in tables
    assert [r[0] for r in con.execute("SELECT version FROM schema_migration")] == [1]


def test_errors_have_unified_shape(client):
    r = client.get("/api/v1/nope")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_ui_static_and_spa_fallback(settings, tmp_path):
    from dataclasses import replace

    from fastapi.testclient import TestClient

    from dgx_cp.app import create_app

    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<html>spa</html>")
    (ui / "assets" / "app.js").write_text("js")
    (tmp_path / "secret.txt").write_text("nope")
    with TestClient(create_app(replace(settings, data_dir=tmp_path / "d3", ui_dir=ui))) as c:
        assert c.get("/").text == "<html>spa</html>"
        assert c.get("/nodes").text == "<html>spa</html>"          # клиентский роутинг
        assert c.get("/assets/app.js").text == "js"
        assert c.get("/../secret.txt").text != "nope"
        r = c.get("/api/v1/nope")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_applied_migrations_are_immutable(settings):
    """Применённую миграцию не правят (на узлах она второй раз не выполнится): правка — новая миграция.
    Новый файл — добавить строку в db/migrations/SHA256SUMS (cd db/migrations && sha256sum 0*.sql > SHA256SUMS)."""
    import hashlib
    d = settings.migrations_dir
    sums = dict(reversed(line.split()) for line in (d / "SHA256SUMS").read_text().splitlines() if line.strip())
    files = sorted(p.name for p in d.glob("*.sql"))
    assert sorted(sums) == files, "SHA256SUMS не совпадает со списком миграций"
    for name in files:
        assert hashlib.sha256((d / name).read_bytes()).hexdigest() == sums[name], f"{name} изменена после выпуска"


def test_trace_id_and_json_logs(client, caplog):
    import json as _json
    import logging

    from dgx_cp.logjson import JsonFormatter, incoming_trace

    caplog.set_level(logging.INFO, logger="dgx_cp.access")
    r = client.get("/api/v1/auth/me", headers={"traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"})
    assert r.headers["x-request-id"] == "a" * 32
    rec = next(x for x in caplog.records if x.name == "dgx_cp.access" and getattr(x, "path", "") == "/api/v1/auth/me")
    line = _json.loads(JsonFormatter().format(rec))
    assert line["status"] == 401 and line["method"] == "GET" and line["level"] == "info"
    r2 = client.get("/api/v1/auth/me", headers={"x-request-id": "req-12345678"})
    assert r2.headers["x-request-id"] == "req-12345678"
    assert len(client.get("/api/v1/auth/me", headers={"x-request-id": "bad id!"}).headers["x-request-id"]) == 32
    assert len(incoming_trace({})) == 32


def test_about_requires_login_and_reads_version_file(client, settings, monkeypatch):
    from dgx_cp import __version__

    from .conftest import login

    assert client.get("/api/v1/about").status_code == 401        # анониму сборка не раскрывается
    login(client)
    monkeypatch.setenv("DGX_GATEWAY_IMAGE", "ghcr.io/berriai/litellm:v1.115.1@sha256:" + "a" * 64)
    install = settings.data_dir.parent
    r = client.get("/api/v1/about").json()                         # dev: ни VERSION, ни REVISION
    assert r["product"] == "AIPossum Manager" and r["version"] == __version__ and r["commit"] is None
    assert r["gateway_image"] == "ghcr.io/berriai/litellm:v1.115.1"
    (install / "REVISION").write_text("abc1234\n")                 # старый стенд — коммит и время файла
    r = client.get("/api/v1/about").json()
    assert r["commit"] == "abc1234" and r["built_at"].endswith("Z")
    (install / "VERSION").write_text("0.4.0 def5678 2026-12-28T18:00:00Z\n")  # пакет / stage-deploy — приоритет
    r = client.get("/api/v1/about").json()
    assert (r["version"], r["commit"], r["built_at"]) == ("0.4.0", "def5678", "2026-12-28T18:00:00Z")
