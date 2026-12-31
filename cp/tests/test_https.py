"""HTTPS дашборда с LAN: самоподписанный сертификат узла, Secure-cookie на https."""

import datetime as dt
import ipaddress

from cryptography import x509

from dgx_cp import pki
from dgx_cp.pki import web_cert

from .conftest import ADMIN_PW


def _san(path):
    c = x509.load_pem_x509_certificate(path.read_bytes())
    s = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return c, set(s.get_values_for_type(x509.DNSName)), set(s.get_values_for_type(x509.IPAddress))


def test_web_cert_issue_reuse_reissue(tmp_path):
    names = ["gx10-0a1b", "gx10-0a1b.local", "localhost", "127.0.0.1", "192.168.1.10"]
    key, cert, new = web_cert(tmp_path, names)
    assert new and (key.stat().st_mode & 0o777) == 0o600
    c, dns, ips = _san(cert)
    assert dns == {"gx10-0a1b", "gx10-0a1b.local", "localhost"}
    assert ips == {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("192.168.1.10")}
    ca = x509.load_pem_x509_certificate((tmp_path / "web-ca.pem").read_bytes())
    assert c.issuer == ca.subject                                       # leaf под локальным корнем дашборда
    assert c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    assert ca.extensions.get_extension_for_class(x509.NameConstraints).critical
    assert ((tmp_path / "web-ca.key").stat().st_mode & 0o777) == 0o600
    chain = x509.load_pem_x509_certificates(cert.read_bytes())
    assert [x.subject for x in chain] == [c.subject, ca.subject]       # сервер отдаёт цепочку leaf + корень
    from cryptography.x509.verification import PolicyBuilder, Store
    v = PolicyBuilder().store(Store([ca])).build_server_verifier(x509.IPAddress(ipaddress.ip_address("192.168.1.10")))
    v.verify(chain[0], chain[1:])                                       # NameConstraints корня пропускают leaf
    assert c.not_valid_after_utc - c.not_valid_before_utc <= dt.timedelta(days=826)
    serial = c.serial_number

    assert web_cert(tmp_path, names[:3])[2] is False                    # подмножество имён — тот же сертификат
    assert _san(cert)[0].serial_number == serial
    ca_serial = ca.serial_number
    _k, _c, new = web_cert(tmp_path, [*names, "192.168.1.200"])         # сменился LAN-адрес — новый leaf,
    assert new and _san(cert)[0].serial_number != serial               # корень тот же: импорт на ПК не нужен
    assert x509.load_pem_x509_certificate((tmp_path / "web-ca.pem").read_bytes()).serial_number == ca_serial
    assert web_cert(tmp_path, [*names, "8.8.8.8"])[2] is False          # публичный адрес вне ограничений корня
    serial = _san(cert)[0].serial_number
    assert web_cert(tmp_path, names)[2] is False                        # .200 пропал — прежний сертификат
    assert web_cert(tmp_path, [*names, "192.168.1.200"])[2] is False    # и вернулся — без перевыпуска
    assert _san(cert)[0].serial_number == serial


def test_web_cert_renews_near_expiry(tmp_path, monkeypatch):
    web_cert(tmp_path, ["localhost"])
    monkeypatch.setattr(pki, "WEB_RENEW_DAYS", 900)                    # «до конца срока меньше порога»
    assert web_cert(tmp_path, ["localhost"])[2] is True


def test_host_names_skip_docker(monkeypatch):
    class R:
        stdout = ("1: lo    inet 127.0.0.1/8 scope host lo\n"
                  "2: enP7s7    inet 192.168.1.10/24 brd 192.168.1.255 scope global enP7s7\n"
                  "3: docker0    inet 172.17.0.1/16 scope global docker0\n"
                  "4: br-1a2b    inet 172.18.0.1/16 scope global br-1a2b\n"
                  "5: enp1s0f0np0    inet 10.10.10.1/30 scope global enp1s0f0np0\n")
    monkeypatch.setattr(pki.subprocess, "run", lambda *a, **k: R)
    monkeypatch.setattr(pki.socket, "gethostname", lambda: "gx10-0a1b")
    assert pki.host_names() == ["gx10-0a1b", "gx10-0a1b.local", "localhost", "127.0.0.1",
                                "192.168.1.10", "10.10.10.1"]


def test_cookie_secure_on_https_only(client):
    body = {"username": "admin", "password": ADMIN_PW}
    sc = client.post("https://testserver/api/v1/auth/login", json=body).headers["set-cookie"]
    assert "secure" in sc.lower()
    sc = client.post("http://testserver/api/v1/auth/login", json=body).headers["set-cookie"]  # туннель — http
    assert "secure" not in sc.lower()
