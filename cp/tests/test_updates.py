"""Проверка новой версии и подпись пакета выпуска (настоящий ssh-keygen, ключи — одноразовые)."""
import base64
import hashlib
import io
import json
import shutil
import subprocess
import urllib.error
from pathlib import Path

import pytest

from dgx_cp import __version__, cli, relsig, updates
from dgx_cp.relsig import SignatureError, verify_package

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "sign-release.sh"
TAR = "dgx-spark-manager-99.1.0-abc1234-arm64.tar"


def _run(*a, **kw):
    subprocess.run(a, check=True, capture_output=True, **kw)  # noqa: S603


def _release(tag="v99.1.0", assets=(), **kw):
    return {"tag_name": tag, "html_url": "https://github.com/o/r/releases/tag/" + tag, "published_at": "2027-01-01T00:00:00Z",
            "body": "one\r\ntwo", "assets": [{"name": n} for n in assets], **kw}


def test_github_limit_is_named():
    def err(code):
        return updates.http_error(urllib.error.HTTPError("https://x", code, "", {}, None))
    assert "через час" in err(403) and "через час" in err(429) and err(500) == "GitHub ответил 500"


def test_parse_release():
    r = updates.parse_release(_release(assets=[TAR, TAR + ".sha256"]))
    assert (r["version"], r["notes"], r["package"]) == ("99.1.0", "one\ntwo", False)          # подписи ещё нет
    assert updates.parse_release(_release(assets=[TAR, TAR + ".sha256", TAR + ".sha256.sig"]))["package"]
    old = TAR.replace("99.1.0", "98.0.0")
    assert not updates.parse_release(_release(assets=[old, old + ".sha256", old + ".sha256.sig"]))["package"]
    for bad in (_release("nightly"), _release(html_url="javascript:alert(1)"), {}):
        with pytest.raises(ValueError):
            updates.parse_release(bad)
    assert updates.parse_version("0.10.0") > updates.parse_version("0.9.9")


def test_api_check_and_switch(admin, app, monkeypatch):
    up = app.state.updates
    u = admin.get("/api/v1/updates").json()
    assert u == {"current": __version__, "enabled": True, "locked": False, "available": False, "install": u["install"]}
    assert up.due()

    up.fetch = lambda: updates.parse_release(_release())
    u = admin.post("/api/v1/updates/check").json()
    assert u["available"] and u["latest"]["version"] == "99.1.0" and "error" not in u and not up.due()

    def offline():
        raise urllib.error.URLError("no route")
    up.fetch = offline
    u = admin.post("/api/v1/updates/check").json()
    assert u["available"] and "no route" in u["error"]                                        # прежний результат остался

    def limited():
        raise urllib.error.HTTPError("u", 403, "rate", {}, io.BytesIO())
    up.fetch = limited
    assert "403" in admin.post("/api/v1/updates/check").json()["error"]

    up.fetch = lambda: updates.parse_release(_release("v" + __version__))
    assert not admin.post("/api/v1/updates/check").json()["available"]                        # уже стоит

    app.state.db.execute("UPDATE settings SET value='{}' WHERE key='update_state'")
    assert not admin.patch("/api/v1/updates", json={"enabled": False}).json()["enabled"] and not up.due()
    assert admin.patch("/api/v1/updates", json={"enabled": True}).json()["enabled"] and up.due()
    monkeypatch.setenv("DGX_UPDATE_CHECK", "0")
    assert not up.due() and admin.get("/api/v1/updates").json()["locked"]
    assert admin.post("/api/v1/updates/check").status_code == 409
    assert admin.patch("/api/v1/updates", json={"enabled": True}).status_code == 409


def test_request_reveals_nothing(monkeypatch):
    seen = {}

    def urlopen(req, timeout):
        seen.update(url=req.full_url, headers=dict(req.header_items()), data=req.data)
        return io.BytesIO(json.dumps(_release()).encode())
    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)
    assert updates.fetch_latest()["version"] == "99.1.0"
    assert seen["url"] == "https://api.github.com/repos/ruivanov-ordomachinum/aipossum-manager/releases/latest"
    assert seen["data"] is None and set(seen["headers"]) == {"Accept", "User-agent"}
    assert seen["headers"]["User-agent"] == "aipossum-manager"


@pytest.fixture
def signed(tmp_path):
    if not shutil.which("ssh-keygen"):
        pytest.skip("нет ssh-keygen")
    keys = []
    for n in ("key", "other"):
        _run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / n))
        keys.append((tmp_path / f"{n}.pub").read_text())
    tar = tmp_path / TAR
    tar.write_bytes(b"package" * 1000)
    (tmp_path / (TAR + ".sha256")).write_text(f"{hashlib.sha256(tar.read_bytes()).hexdigest()}  {TAR}\n")

    def sign(key="key"):
        _run("bash", str(SCRIPT), str(tar) + ".sha256",
             env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "RELEASE_KEY": str(tmp_path / key)})
    sign()
    return tar, keys, sign


def _fails(tar, keys, text):
    with pytest.raises(SignatureError, match=text):
        verify_package(tar, keys)


def test_signature(signed, monkeypatch, capsys):
    tar, (key, other), sign = signed
    sums, sig = Path(f"{tar}.sha256"), Path(f"{tar}.sha256.sig")
    good_sum, good_sig = sums.read_text(), sig.read_text()
    assert verify_package(tar, (other, key)) == good_sum[:64]
    _fails(tar, (), "ещё не задан")
    _fails(tar, (other,), "чужим ключом")

    monkeypatch.setattr(relsig, "RELEASE_KEYS", (key,))
    assert cli.main(["verify-package", str(tar)]) == 0 and "OK" in capsys.readouterr().out
    monkeypatch.setattr(relsig, "RELEASE_KEYS", ())
    assert cli.main(["verify-package", str(tar)]) == 1

    data = tar.read_bytes()
    tar.write_bytes(data + b"x")                                       # подменён пакет
    _fails(tar, (key,), "не совпадает с подписанной")
    sums.write_text(f"{hashlib.sha256(tar.read_bytes()).hexdigest()}  {TAR}\n")   # …и сумма
    _fails(tar, (key,), "не сходится")
    tar.write_bytes(data)
    sums.write_text(good_sum)

    newer = tar.with_name(TAR.replace("99.1.0", "99.2.0"))             # старый пакет под именем новой версии
    for a, b in ((tar, newer), (sums, Path(f"{newer}.sha256")), (sig, Path(f"{newer}.sha256.sig"))):
        shutil.copy(a, b)
    _fails(newer, (key,), "другого файла")

    sig.unlink()
    _run("ssh-keygen", "-q", "-Y", "sign", "-n", "git", "-f", str(tar.parent / "key"), str(sums))
    _fails(tar, (key,), "не для выпуска")
    for junk in ("", "hello", good_sig[:120], good_sig.replace("U1NIU0lH", "AAAAAAAA", 1)):
        sig.write_text(junk)
        _fails(tar, (key,), "подпис")
    sig.unlink()
    _fails(tar, (key,), "нет файла")
    sign()
    assert verify_package(tar, (key,))


def test_built_in_release_keys_are_valid():
    assert relsig.RELEASE_KEYS
    for k in relsig.RELEASE_KEYS:
        kind, raw = relsig._strings(relsig._key_blob(k), 2)
        assert kind == b"ssh-ed25519" and len(raw) == 32
    # отпечаток, который владелец сверил у себя (ssh-keygen -lf): случайная правка ключа не пройдёт
    prints = [base64.b64encode(hashlib.sha256(relsig._key_blob(k)).digest()).decode().rstrip("=") for k in relsig.RELEASE_KEYS]
    assert "4ikh/l/BF9uqwic0t5tfRIeVq2wRIP+e91XVj2MkOnk" in prints


@pytest.mark.parametrize("page,rc,says", [
    ("dgx-spark-manager-0.4.2-abc1234-arm64.tar.sha256", 0, "OK:"),
    ("", 1, "нет файла суммы"),
    ("FAIL", 1, "GitHub не отдал"),
])
def test_sign_release_by_tag_without_api_limit(tmp_path, page, rc, says):
    """api.github.com без входа — 60 запросов в час на адрес: кончились — 403, и скрипт винил сборку (2027-01-01)."""
    key, name = tmp_path / "key", "dgx-spark-manager-0.4.2-abc1234-arm64.tar"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)  # noqa: S603, S607
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/curl").write_text(f"""#!/bin/sh
case "$*" in
  *api.github.com*) echo "curl: (22) The requested URL returned error: 403" >&2; exit 22 ;;
  *expanded_assets/v0.4.2*) [ "{page}" != FAIL ] || exit 22; echo '<a href="/x/{page}">{page}</a>' ;;
  *"-o {name}.sha256 "*) echo "{'a' * 64}  {name}" > {name}.sha256 ;;
  *) exit 22 ;;
esac
""")
    (tmp_path / "bin/curl").chmod(0o755)
    r = subprocess.run(["bash", str(SCRIPT), "v0.4.2"], cwd=tmp_path, capture_output=True, text=True, check=False,  # noqa: S603, S607
                       env={"PATH": f"{tmp_path}/bin:/usr/bin:/bin", "RELEASE_KEY": str(key), "HOME": str(tmp_path)})
    assert r.returncode == rc and says in r.stdout, r.stdout + r.stderr
    assert (tmp_path / f"{name}.sha256.sig").exists() == (rc == 0)
