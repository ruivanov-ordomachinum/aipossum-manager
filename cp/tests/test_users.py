from .conftest import login

PW = "operator-password-1"


def _create(c, username="op", role="operator", password=PW):
    return c.post("/api/v1/users", json={"username": username, "password": password, "role": role})


def test_crud(admin):
    r = _create(admin)
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    assert {u["username"] for u in admin.get("/api/v1/users").json()} == {"admin", "op"}
    r = admin.patch(f"/api/v1/users/{uid}", json={"display_name": "Оператор", "role": "viewer"})
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    assert admin.delete(f"/api/v1/users/{uid}").status_code == 204
    assert admin.delete(f"/api/v1/users/{uid}").status_code == 404


def test_validation(admin):
    assert _create(admin, password="short").status_code == 400
    assert _create(admin, username="Bad Name").status_code == 400
    assert _create(admin, role="root").status_code == 400
    assert _create(admin).status_code == 201
    assert _create(admin).status_code == 409


def test_non_admin_forbidden(admin):
    _create(admin, "viewer1", "viewer")
    admin.cookies.clear()
    login(admin, "viewer1", PW)
    r = admin.get("/api/v1/users")
    assert r.status_code == 403 and r.json()["error"]["details"]["required_role"] == "admin"
    assert admin.get("/api/v1/nodes").status_code == 200


def test_last_admin_protected(admin):
    me = admin.get("/api/v1/auth/me").json()["id"]
    assert admin.patch(f"/api/v1/users/{me}", json={"role": "viewer"}).status_code == 409
    assert admin.patch(f"/api/v1/users/{me}", json={"disabled": True}).status_code == 409
    assert admin.delete(f"/api/v1/users/{me}").status_code == 409


def test_role_change_revokes_sessions(admin, client):
    uid = _create(admin, "op2").json()["id"]
    admin_cookie = admin.cookies.get("dgx_session")
    client.cookies.clear()
    login(client, "op2", PW)
    op_cookie = client.cookies.get("dgx_session")
    client.cookies.clear()
    r = client.patch(f"/api/v1/users/{uid}", json={"role": "viewer"}, cookies={"dgx_session": admin_cookie})
    assert r.status_code == 200
    assert client.get("/api/v1/auth/me", cookies={"dgx_session": op_cookie}).status_code == 401


def test_disabled_user_cannot_login(admin):
    uid = _create(admin, "op3").json()["id"]
    admin.patch(f"/api/v1/users/{uid}", json={"disabled": True})
    r = admin.post("/api/v1/auth/login", json={"username": "op3", "password": PW})
    assert r.status_code == 401


def test_parallel_demotions_keep_one_admin(admin, app, monkeypatch):
    from .racing import both, meet
    _create(admin, "second", "admin")
    auth = app.state.auth
    ids = [u["id"] for u in admin.get("/api/v1/users").json()]
    monkeypatch.setattr(auth, "_active_admins", meet(auth._active_admins))
    both(lambda: auth.update_user(ids[0], role="viewer"), lambda: auth.delete_user(ids[1]))
    assert app.state.db.execute("SELECT count(*) FROM app_user WHERE role='admin' AND disabled=0").fetchone()[0] == 1
