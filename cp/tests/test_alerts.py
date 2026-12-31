"""Алерты: alert_rule → правила Prometheus, firing → alert_event, API порогов и подтверждения."""

from dgx_cp.alerts import render_alert_rules, sync_events

from .test_models import _create


def _firing(rule_id, state="firing", value="80", **labels):
    return {"state": state, "value": value, "labels": {"rule_id": rule_id, **labels}}


def test_render_rules_from_registry(app):
    con = app.state.db
    rules = {r["alert"]: r for r in render_alert_rules(con)["groups"][0]["rules"]}
    assert rules["ar-temp-warning"]["expr"] == "dgx_node_gpu_temp_c >= 75.0"
    assert rules["ar-temp-warning"]["for"] == "5m" and rules["ar-temp-critical"]["for"] == "1m"
    assert rules["ar-offline-critical"]["expr"] == "time() - dgx_node_last_seen_unix_seconds > 30.0"
    assert rules["ar-ttft-warning"]["labels"] == {"rule_id": "ar-ttft-warning", "severity": "warning",
                                                  "metric": "ttft_p95_ms", "threshold": "3000.0"}
    con.execute("UPDATE alert_rule SET enabled=0 WHERE id='ar-ttft-warning'")
    assert "ar-ttft-warning" not in {r["alert"] for r in render_alert_rules(con)["groups"][0]["rules"]}


def test_sync_opens_and_resolves(admin, app):
    con = app.state.db
    mid = _create(admin).json()["id"]
    alerts = [_firing("ar-temp-warning", node_id="ghost"), _firing("ar-ttft-warning", value="412.5", model_id=mid),
              _firing("ar-temp-critical", state="pending"), _firing("no-such-rule")]
    assert sync_events(con, alerts) == (2, 0)
    assert sync_events(con, alerts) == (0, 0)                     # повторный тик не дублирует
    ev = {e["rule_id"]: e for e in admin.get("/api/v1/alerts/events?state=open").json()}
    assert set(ev) == {"ar-temp-warning", "ar-ttft-warning"}
    assert ev["ar-ttft-warning"]["value"] == 412.5 and ev["ar-ttft-warning"]["model_id"] == mid
    assert "node_id" not in ev["ar-temp-warning"]                  # неизвестный узел не ломает FK

    r = admin.post(f"/api/v1/alerts/events/{ev['ar-ttft-warning']['id']}/ack")
    assert r.status_code == 200 and r.json()["state"] == "acknowledged"
    assert admin.post(f"/api/v1/alerts/events/{ev['ar-ttft-warning']['id']}/ack").status_code == 409
    assert sync_events(con, alerts) == (0, 0)                     # подтверждённое не переоткрывается

    assert sync_events(con, alerts[:1]) == (0, 1)
    resolved = admin.get("/api/v1/alerts/events?state=resolved").json()
    assert [e["rule_id"] for e in resolved] == ["ar-ttft-warning"] and "resolved_at_ms" in resolved[0]
    assert len(admin.get(f"/api/v1/alerts/events?model_id={mid}").json()) == 1


def test_rules_api(admin, client):
    assert len(admin.get("/api/v1/alerts/rules").json()) == 8          # +ar-soc-warning (0019)
    r = admin.post("/api/v1/alerts/rules", json={"id": "ar-ttft-critical", "severity": "critical",
                                                  "metric": "ttft_p95_ms", "threshold": 2000, "scope": "model"})
    assert r.status_code == 201 and r.json()["enabled"] is True
    assert admin.post("/api/v1/alerts/rules", json={**r.json(), "id": "ar-ttft-critical"}).status_code == 409
    bad = admin.post("/api/v1/alerts/rules", json={"id": "x", "severity": "info", "metric": "rpm", "threshold": 1})
    assert bad.status_code == 400
    r = admin.patch("/api/v1/alerts/rules/ar-ttft-critical", json={"threshold": 1500, "enabled": False})
    assert r.json()["threshold"] == 1500 and r.json()["enabled"] is False
    assert admin.patch("/api/v1/alerts/rules/nope", json={"threshold": 1}).status_code == 404

    sync_events(client.app.state.db, [_firing("ar-ttft-critical")])
    assert admin.delete("/api/v1/alerts/rules/ar-ttft-critical").status_code == 204
    ev = admin.get("/api/v1/alerts/events").json()
    assert ev[0]["state"] == "resolved" and "rule_id" not in ev[0]
    assert len(admin.get("/api/v1/alerts/rules").json()) == 8          # +ar-soc-warning (0019)


def test_prometheus_gets_alerts_file(app):
    import json

    from dgx_cp.metrics import render_prometheus_config
    files = render_prometheus_config("127.0.0.1:9091", app.state.db)
    assert "/etc/prometheus/alerts.yml" in json.loads(files["prometheus.yml"])["rule_files"]
    assert len(json.loads(files["alerts.yml"])["groups"][0]["rules"]) == 8
