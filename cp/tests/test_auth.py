from .conftest import ADMIN_PW, login


def test_login_cookie_and_me(client):
    body = login(client)
    assert body["user"]["username"] == "admin" and body["user"]["role"] == "admin"
    assert "password_hash" not in body["user"]
    cookie = client.cookies.get("dgx_session")
    assert cookie
    r = client.get("/api/v1/auth/me")
    assert r.status_code == 200 and r.json()["username"] == "admin"


def test_cookie_flags(client):
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PW})
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=strict" in sc and "path=/" in sc


def test_bearer_jwt(client):
    tok = login(client)["access_token"]
    client.cookies.clear()
    r = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200
    r = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer garbage"})
    assert r.status_code == 401


def test_wrong_password_and_unknown_user_look_same(client):
    a = client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password!"})
    b = client.post("/api/v1/auth/login", json={"username": "ghost", "password": "wrong-password!"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_unauthenticated(client):
    r = client.get("/api/v1/auth/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


def test_rate_limit(client):
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "x"}).status_code == 401
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    # другой логин с того же IP не блокируется
    assert client.post("/api/v1/auth/login", json={"username": "other", "password": "x"}).status_code == 401


def test_logout_revokes_cookie_and_jwt(client):
    tok = login(client)["access_token"]
    cookie = client.cookies.get("dgx_session")
    assert client.post("/api/v1/auth/logout").status_code == 204
    client.cookies.clear()
    assert client.get("/api/v1/auth/me", cookies={"dgx_session": cookie}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def test_oidc_not_configured(client):
    assert client.get("/api/v1/auth/oidc/login").status_code == 404


def test_my_prefs(client):
    login(client)
    assert "prefs" not in client.get("/api/v1/auth/me").json()                 # умолчание — тема системы, язык браузера
    r = client.patch("/api/v1/auth/me/prefs", json={"theme": "light"})
    assert r.status_code == 200 and r.json()["prefs"] == {"theme": "light"}
    assert client.patch("/api/v1/auth/me/prefs", json={"lang": "en"}).json()["prefs"] == {"theme": "light", "lang": "en"}
    assert client.get("/api/v1/auth/me").json()["prefs"] == {"theme": "light", "lang": "en"}
    assert client.patch("/api/v1/auth/me/prefs", json={"theme": None}).json()["prefs"] == {"lang": "en"}
    assert client.patch("/api/v1/auth/me/prefs", json={"lang": "ja"}).json()["prefs"] == {"lang": "ja"}
    assert client.patch("/api/v1/auth/me/prefs", json={"lang": "tlh"}).status_code == 400
    assert client.patch("/api/v1/auth/me/prefs", json={"color": "red"}).status_code == 400
