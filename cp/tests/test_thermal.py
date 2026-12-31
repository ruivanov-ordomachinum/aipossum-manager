"""Термо-политика (NF-6): уровни по порогам alert_rule, гистерезис, shed незащищённых после удержания critical."""

from types import SimpleNamespace

from dgx_cp.thermal import ThermalPolicy, thresholds

from .test_models import _create


def _node(con, nid="n1"):
    con.execute("INSERT INTO node (id, name, status, last_seen_ms, paired_at_ms, tags) VALUES (?,?,?,?,?,?)",
                (nid, nid, "online", 1, 1, "[]"))


def _run(con, mid, nid="n1"):
    con.execute("UPDATE model SET status='serving', node_id=?, port=18000 WHERE id=?", (nid, mid))


def test_thresholds_follow_rules(app):
    con = app.state.db
    assert thresholds(con) == {"gpu_temp_c": {"warning": 75.0, "critical": 85.0},
                               "soc_temp_c": {"warning": 90.0, "critical": 97.0}}      # 0019: свои пороги SoC
    con.execute("DELETE FROM alert_rule WHERE id='ar-soc-warning'")
    con.execute("UPDATE alert_rule SET threshold=80 WHERE id='ar-temp-warning'")
    con.execute("UPDATE alert_rule SET threshold=95 WHERE id='ar-soc-critical'")
    con.execute("UPDATE alert_rule SET enabled=0 WHERE id='ar-temp-critical'")
    assert thresholds(con) == {"gpu_temp_c": {"warning": 80.0, "critical": 85.0},   # нет critical — по умолчанию
                               "soc_temp_c": {"warning": 90.0, "critical": 95.0}}   # warning GPU на SoC не влияет


def test_levels_and_shed(admin, app):
    con = app.state.db
    _node(con)
    keep = _create(admin, name="client-app").json()["id"]
    drop = _create(admin, name="extra", aliases=[]).json()["id"]
    admin.patch(f"/api/v1/models/{keep}", json={"protected": True})
    _run(con, keep)
    _run(con, drop)
    tel, stops = {"n1": SimpleNamespace(gpu_temp_c=40, soc_temp_c=0)}, []
    tp = ThermalPolicy(con, tel, lambda mid, nid, why: stops.append((mid, nid, why)))

    assert tp.tick(1000) == [] and tp.blocked("n1") is None
    tel["n1"] = SimpleNamespace(gpu_temp_c=70, soc_temp_c=88)                # SoC 88 < своего warning 90
    tp.tick(1500)                                                              # (раньше — warning GPU 75 и стоп в 85)
    assert tp.blocked("n1") is None
    tel["n1"] = SimpleNamespace(gpu_temp_c=50, soc_temp_c=91)                # SoC по своим порогам
    tp.tick(2000)
    assert "SoC 91" in tp.blocked("n1") and "warning" in tp.blocked("n1")
    tel["n1"] = SimpleNamespace(gpu_temp_c=86, soc_temp_c=0)
    assert tp.tick(3000) == []                                                 # critical, но ещё не 60 с
    assert tp.tick(3000 + 60_000) == [drop]
    assert stops == [(drop, "n1", "термо-политика: GPU 86 °C ≥ 85 °C")]
    assert tp.tick(3000 + 120_000) == []                                       # один shed за эпизод
    tel["n1"] = SimpleNamespace(gpu_temp_c=73, soc_temp_c=0)
    tp.tick(200_000)
    assert tp.blocked("n1") is not None                                        # гистерезис 3 °C
    tel["n1"] = SimpleNamespace(gpu_temp_c=71, soc_temp_c=0)
    tp.tick(210_000)
    assert tp.blocked("n1") is None


def test_start_refused_on_hot_node(admin, app):
    m = _create(admin).json()
    app.state.thermal.state["n9"] = SimpleNamespace(level="warning", temp_c=80)
    con = app.state.db
    _node(con, "n9")
    r = admin.post(f"/api/v1/models/{m['id']}/start", json={})
    assert r.status_code == 409 and "n9" in r.json()["error"]["details"]["thermal"]
    assert admin.get(f"/api/v1/models/{m['id']}").json()["protected"] is False
    con.execute("UPDATE model SET status='serving', node_id='n9', port=18000 WHERE id=?", (m["id"],))
    r = admin.patch(f"/api/v1/models/{m['id']}", json={"protected": True})        # у работающей — можно
    assert r.status_code == 200 and r.json()["protected"] is True and r.json()["status"] == "serving"
    assert admin.patch(f"/api/v1/models/{m['id']}", json={"n_parallel": 2}).status_code == 409
