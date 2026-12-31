"""Журнал запросов: JSONL от callback LiteLLM → model_request → /models/{id}/requests."""

import json
import time

from dgx_cp.gateway import GatewayConfig, render_config
from dgx_cp.requestlog import CURRENT, PENDING, ingest, prune

from .test_models import _create

BASE = int(time.time()) - 600


def _rec(i, mid, **kw):
    return json.dumps({"id": f"req-{i}", "deployment": f"{mid}:ornith", "model_group": "ornith", "ts": BASE + i,
                       "ttft_s": 0.25, "latency_s": 3.5, "tokens_in": 100, "tokens_out": 20, "ok": True, **kw})


def test_ingest_two_phase_and_api(admin, app, tmp_path):
    con, mid = app.state.db, _create(admin).json()["id"]
    d = tmp_path / "log"
    d.mkdir()
    (d / CURRENT).write_text("\n".join([_rec(1, mid), _rec(2, mid, ok=False, ttft_s=3.5), _rec(3, "ghost"),
                                        "{broken", _rec(1, mid)]) + "\n")
    assert ingest(con, d) == 0                      # первый тик только переименовывает: писатель мог не дописать
    assert (d / PENDING).exists() and not (d / CURRENT).exists()
    (d / CURRENT).write_text(_rec(4, mid) + "\n")
    assert ingest(con, d) == 2                      # дубль req-1, чужая модель и мусор пропущены
    assert ingest(con, d) == 1 and not (d / PENDING).exists() and ingest(con, d) == 0

    rows = admin.get(f"/api/v1/models/{mid}/requests?from=0").json()
    assert [r["request_id"] for r in rows] == ["req-4", "req-2", "req-1"]
    assert rows[2] == {"ts_ms": (BASE + 1) * 1000, "request_id": "req-1", "model_id": mid, "tokens_in": 100,
                       "tokens_out": 20, "ttft_ms": 250, "latency_ms": 3500, "status": "ok"}
    assert "ttft_ms" not in rows[1] and rows[1]["status"] == "abort"
    assert [r["request_id"] for r in admin.get(f"/api/v1/models/{mid}/requests?from=0&status=abort").json()] == ["req-2"]
    assert admin.get(f"/api/v1/models/{mid}/requests?from=5&to=1").status_code == 400
    con.execute("UPDATE model_request SET ts_ms = ts_ms - 8 * 86400 * 1000 WHERE request_id='req-1'")
    assert admin.post("/api/v1/gateway/models", json={"model_id": mid, "name": "ornith"}).status_code == 201
    (d / CURRENT).write_text(_rec(5, "", deployment=None, model_group="ornith-1.5", ok=False) + "\n")
    ingest(con, d)
    assert ingest(con, d) == 1                      # ошибка без deployment — по алиасу в шлюзе
    con.execute("DELETE FROM model_request WHERE request_id='req-5'")
    assert prune(con) == 1 and len(admin.get(f"/api/v1/models/{mid}/requests").json()) == 2


def test_gateway_ships_callback(app, tmp_path):
    cfg = json.loads(render_config(app.state.db))
    assert cfg["litellm_settings"]["callbacks"] == ["dgx_log.proxy_handler_instance"]
    g = GatewayConfig(image="img", host="0.0.0.0", port=4000, dir=tmp_path / "gateway")  # noqa: S104
    args = g.run_args()
    assert f"{tmp_path / 'gateway-log'}:/var/log/dgx-gateway" in args
    assert "DGX_REQUEST_LOG=/var/log/dgx-gateway/requests.jsonl" in args


def test_global_requests_page(admin, app, tmp_path):
    con, mid = app.state.db, _create(admin).json()["id"]
    d = tmp_path / "log"
    d.mkdir()
    lines = [_rec(1, mid, key_alias="client-app", key_hash="h" * 64, client_ip="192.168.1.20"),
             _rec(2, mid, key_hash="abcdef0123456789" + "0" * 48),
             _rec(3, mid, ok=False, key_alias="client-app", error="400 · BadRequestError · context too long")]
    (d / CURRENT).write_text("\n".join(lines) + "\n")
    ingest(con, d)
    assert ingest(con, d) == 3
    r = admin.get("/api/v1/requests?from=0").json()
    assert [i["request_id"] for i in r["items"]] == ["req-3", "req-2", "req-1"]
    assert r["summary"] == {"requests": 3, "errors": 1, "tokens_in": 300, "tokens_out": 60}
    assert r["keys"] == [{"key": "client-app", "n": 2}, {"key": "abcdef012345", "n": 1}]
    one = r["items"][2]
    assert one["key"] == "client-app" and one["client_ip"] == "192.168.1.20" and one["model_name"]
    assert "key_hash" not in one and "key_alias" not in one
    assert r["items"][0]["error"].startswith("400 · BadRequestError")
    f = admin.get("/api/v1/requests?from=0&key=client-app&status=abort").json()
    assert [i["request_id"] for i in f["items"]] == ["req-3"] and f["summary"]["requests"] == 2
    p1 = admin.get("/api/v1/requests?from=0&limit=2").json()
    assert len(p1["items"]) == 2 and p1["next_before"] == p1["items"][-1]["ts_ms"]
    p2 = admin.get(f"/api/v1/requests?from=0&limit=2&before={p1['next_before']}").json()
    assert [i["request_id"] for i in p2["items"]] == ["req-1"] and p2["next_before"] is None
    per_model = admin.get(f"/api/v1/models/{mid}/requests?from=0").json()
    assert per_model[2]["key"] == "client-app" and "key_hash" not in per_model[2]
    assert admin.get("/api/v1/requests?from=5&to=1").status_code == 400


def test_gateway_keeps_litellm_log_without_prompts(app):
    gs = json.loads(render_config(app.state.db))["general_settings"]
    assert gs["disable_spend_logs"] is False and gs["store_prompts_in_spend_logs"] is False
    assert gs["maximum_spend_logs_retention_period"] == "7d"


def test_callback_record_fields(tmp_path, monkeypatch):
    """Callback из контейнера шлюза: ключ — только алиас/хеш, у ошибки — код/класс/начало сообщения."""
    import importlib
    import sys
    import types

    fake = types.ModuleType("litellm.integrations.custom_logger")
    fake.CustomLogger = object
    for name in ("litellm", "litellm.integrations"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger", fake)
    out = tmp_path / "r.jsonl"
    monkeypatch.setenv("DGX_REQUEST_LOG", str(out))
    mod = importlib.reload(importlib.import_module("dgx_cp.litellm_dgx_log"))
    slo = {"id": "x1", "model_id": "m:ornith", "startTime": 10.0, "endTime": 11.0, "status": "failure",
           "metadata": {"user_api_key_alias": "client-app", "user_api_key_hash": "h" * 64,
                        "requester_ip_address": "192.168.1.20"},
           "error_information": {"error_code": "400", "error_class": "BadRequestError", "error_message": "x " * 300}}
    mod.DgxLog()._write({"standard_logging_object": slo}, False, None, None)
    rec = json.loads(out.read_text())
    assert rec["key_alias"] == "client-app" and rec["client_ip"] == "192.168.1.20" and rec["ok"] is False
    assert rec["error"].startswith("400 · BadRequestError · x x") and len(rec["error"]) < 240
