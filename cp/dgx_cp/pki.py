"""Собственный CA в CP вместо SPIRE (ADR-001 §8, protocol-mtls-grpc.md).

- CA: ECDSA P-256, 10 лет, ключ data_dir/pki/ca.key (0600);
- leaf агента: SAN URI spiffe://dgx.local/node/{id}, EKU clientAuth, TTL settings.leaf_ttl_s,
  ротация на 80% TTL (RotateCredential). Ключ агента не покидает узел — CP подписывает его public key.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import socket
import subprocess  # noqa: S404 — ip addr, без shell
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .errors import ApiError

TRUST_DOMAIN = "dgx.local"
LEAF_BACKDATE = dt.timedelta(minutes=1)     # запас на расхождение часов узла и CP


def spiffe_id(node_id: str) -> str:
    return f"spiffe://{TRUST_DOMAIN}/node/{node_id}"


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


class CertificateAuthority:
    def __init__(self, pki_dir: Path):
        pki_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_path, cert_path = pki_dir / "ca.key", pki_dir / "ca.pem"
        if key_path.exists() and cert_path.exists():
            self.key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            self.cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        else:
            self.key, self.cert = self._create()
            _write_private(key_path, self.key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            cert_path.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))
        self.ca_pem = self.cert.public_bytes(serialization.Encoding.PEM).decode()

    @staticmethod
    def _create() -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DGX Spark Manager CA"),
                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, TRUST_DOMAIN)])
        now = dt.datetime.now(dt.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256())
        )
        return key, cert

    @staticmethod
    def load_agent_key(public_key_pem: str) -> ec.EllipticCurvePublicKey:
        try:
            pub = serialization.load_pem_public_key(public_key_pem.encode())
        except (ValueError, TypeError) as e:
            raise ApiError("bad_request", "public_key_pem не разобран") from e
        if not isinstance(pub, ec.EllipticCurvePublicKey) or pub.curve.name != "secp256r1":
            raise ApiError("bad_request", "ожидается ключ ECDSA P-256")
        return pub

    @staticmethod
    def fingerprint(pub: ec.EllipticCurvePublicKey) -> str:
        der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        h = hashes.Hash(hashes.SHA256())
        h.update(der)
        return h.finalize().hex()

    @staticmethod
    def issued_ms(leaf: x509.Certificate) -> int:
        """Когда CP выпустил сертификат узла (issue_leaf)."""
        return int((leaf.not_valid_before_utc + LEAF_BACKDATE).timestamp() * 1000)

    def issue_leaf(self, node_id: str, pub: ec.EllipticCurvePublicKey, ttl_s: int) -> tuple[str, int]:
        """→ (cert_pem, not_after_ms)."""
        now = dt.datetime.now(dt.UTC).replace(microsecond=0)
        not_after = now + dt.timedelta(seconds=ttl_s)
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"node-{node_id}")]))
            .issuer_name(self.cert.subject).public_key(pub)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - LEAF_BACKDATE)
            .not_valid_after(not_after)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=False, crl_sign=False,
                                         content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=True,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(spiffe_id(node_id))]),
                           critical=True)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                           critical=False)
            .sign(self.key, hashes.SHA256())
        )
        return cert.public_bytes(serialization.Encoding.PEM).decode(), int(not_after.timestamp() * 1000)

    def issue_server(self, ttl_days: int = 30) -> tuple[bytes, bytes]:
        """Серверный leaf CP для :18443 → (key_pem, cert_pem). Выпускается при каждом старте CP.
        Агент проверяет цепочку до pinned CA и SAN URI spiffe://dgx.local/cp, а не имя хоста —
        CP доступен узлам по IP прямого линка (ADR-001 §5)."""
        key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.UTC).replace(microsecond=0)
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dgx-cp")]))
            .issuer_name(self.cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(days=ttl_days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([
                x509.UniformResourceIdentifier(f"spiffe://{TRUST_DOMAIN}/cp"), x509.DNSName("localhost")]),
                critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                           critical=False)
            .sign(self.key, hashes.SHA256())
        )
        key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
        return key_pem, cert.public_bytes(serialization.Encoding.PEM)


WEB_TTL_DAYS = 825          # предел Apple для TLS-сертификатов сервера; браузеры на Windows/Linux его тоже принимают
WEB_RENEW_DAYS = 30


def _san_entries(names: list[str]) -> list[x509.GeneralName]:
    out: list[x509.GeneralName] = []
    for n in names:
        try:
            out.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            out.append(x509.DNSName(n))
    return out


def _covers(cert: x509.Certificate, names: list[str]) -> bool:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    have = {str(v) for v in san.get_values_for_type(x509.DNSName)} | \
           {str(v) for v in san.get_values_for_type(x509.IPAddress)}
    return all(n in have for n in names)


WEB_CA_TTL_DAYS = 3650
# Корень дашборда ограничен NameConstraints: даже утёкший ключ не подпишет чужой сайт — только имена этого узла и
# адреса его сетей (сеть целиком: новый адрес от DHCP не требует нового импорта на ПК). Браузеры (Chrome, Firefox,
# Windows) проверяют ограничения и у своих корней. Корни до 0.4.3 шире — все частные адреса и .local; они остаются как есть.
_PRIVATE_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "100.64.0.0/10")


def _private(ip: str) -> bool:
    return any(ipaddress.ip_address(ip) in ipaddress.ip_network(n) for n in _PRIVATE_NETS)


def _limits(names: list[str], nets: list[ipaddress.IPv4Network]) -> list[x509.GeneralName]:
    """Что разрешить новому корню: имена узла, localhost и сети, в которых он стоит."""
    host = socket.gethostname()
    dns = dict.fromkeys(["localhost", host, f"{host}.local", *[n for n in names if not _is_ip(n)]])
    ips = [ipaddress.ip_address(n) for n in names if _is_ip(n) and _private(n)]
    allowed = [ipaddress.ip_network("127.0.0.0/8"), *nets]
    allowed += [ipaddress.ip_network(ip) for ip in ips if not any(ip in n for n in allowed)]
    return [x509.DNSName(d) for d in dns] + [x509.IPAddress(n) for n in dict.fromkeys(allowed)]


def _permits(ca: x509.Certificate, name: str) -> bool:
    trees = ca.extensions.get_extension_for_class(x509.NameConstraints).value.permitted_subtrees or []
    if _is_ip(name):
        return any(isinstance(t, x509.IPAddress) and ipaddress.ip_address(name) in t.value for t in trees)
    return any(isinstance(t, x509.DNSName) and (name == t.value or name.endswith("." + t.value)) for t in trees)


def not_covered(pki_dir: Path, names: list[str]) -> list[str]:
    """Имена и частные адреса узла, на которые его корень не действует (узел переехал в другую сеть)."""
    ca = x509.load_pem_x509_certificate((pki_dir / "web-ca.pem").read_bytes())
    return [n for n in names if not _permits(ca, n) and (not _is_ip(n) or _private(n))]


def web_ca(pki_dir: Path, names: list[str],
           nets: list[ipaddress.IPv4Network]) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey, bool]:
    """Локальный корень дашборда (не CA кластера): web-ca.pem кладётся в доверенные на ПК один раз, а leaf
    под ним перевыпускается при смене адресов (DHCP Wi-Fi, QSFP-линк) без повторного импорта (2026-12-28)."""
    key_path, cert_path = pki_dir / "web-ca.key", pki_dir / "web-ca.pem"
    if key_path.exists() and cert_path.exists():
        return (x509.load_pem_x509_certificate(cert_path.read_bytes()),
                serialization.load_pem_private_key(key_path.read_bytes(), None), False)  # type: ignore[return-value]
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"DGX Spark Manager dashboard CA ({socket.gethostname()})"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "DGX Spark Manager")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=WEB_CA_TTL_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=False, key_cert_sign=True, crl_sign=True,
                                     content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.NameConstraints(permitted_subtrees=_limits(names, nets), excluded_subtrees=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    for p in (key_path, cert_path):
        p.unlink(missing_ok=True)
    _write_private(key_path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert, key, True


def web_cert(pki_dir: Path, names: list[str], nets: list[ipaddress.IPv4Network] | None = None) -> tuple[Path, Path, bool]:
    """Сертификат HTTPS дашборда → (key_path, cert_path, выпущен_заново). cert_path — цепочка leaf + корень.

    Leaf подписан локальным корнем web_ca (в доверенные на ПК кладётся web-ca.pem, один раз). Переиспользуется
    между рестартами; новый — если нет файла, подписан не этим корнем, до конца срока меньше WEB_RENEW_DAYS или в
    SAN не хватает имени/адреса. Прежние имена сохраняются: пропавший и вернувшийся адрес не перевыпускает снова."""
    pki_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    ca, ca_key, ca_new = web_ca(pki_dir, names, host_networks() if nets is None else nets)
    names = [n for n in names if _permits(ca, n)]         # имя вне ограничений корня сломало бы весь сертификат
    key_path, cert_path = pki_dir / "web.key", pki_dir / "web.pem"
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    if key_path.exists() and cert_path.exists() and not ca_new:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        if cert.issuer == ca.subject and cert.not_valid_after_utc - now > dt.timedelta(days=WEB_RENEW_DAYS) \
                and _covers(cert, names):
            return key_path, cert_path, False
        try:
            old = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            prev = [str(v) for v in old.get_values_for_type(x509.DNSName)] + \
                   [str(v) for v in old.get_values_for_type(x509.IPAddress)]
        except x509.ExtensionNotFound:
            prev = []
        names = list(dict.fromkeys([*names, *[n for n in prev if _permits(ca, n)]]))
    key = ec.generate_private_key(ec.SECP256R1())
    dns = next((n for n in names if not _is_ip(n)), "localhost")
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, dns),
                                 x509.NameAttribute(NameOID.ORGANIZATION_NAME, "DGX Spark Manager")]))
        .issuer_name(ca.subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(min(now + dt.timedelta(days=WEB_TTL_DAYS), ca.not_valid_after_utc))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=False, crl_sign=False,
                                     content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(_san_entries(names)), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    for p in (key_path, cert_path):
        p.unlink(missing_ok=True)
    _write_private(key_path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + ca.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path, True


def _is_ip(n: str) -> bool:
    try:
        ipaddress.ip_address(n)
        return True
    except ValueError:
        return False


_VIRTUAL_IF = ("lo", "docker", "br-", "veth", "virbr", "cni", "flannel", "tailscale", "zt")


def _interfaces() -> list[ipaddress.IPv4Interface]:
    """IPv4 физических интерфейсов: LAN, Wi-Fi, прямой линк."""
    try:
        out = subprocess.run(["ip", "-o", "-4", "addr", "show"],  # noqa: S607 — iproute2 из PATH
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = [line.split() for line in out.splitlines()]
    return [ipaddress.ip_interface(r[3]) for r in rows if len(r) >= 4 and not r[1].startswith(_VIRTUAL_IF)]


def host_networks() -> list[ipaddress.IPv4Network]:
    return list(dict.fromkeys(i.network for i in _interfaces() if _private(str(i.ip))))


def host_names() -> list[str]:
    """Имена и адреса, по которым к узлу ходят с ПК: hostname, hostname.local, localhost, 127.0.0.1 и IPv4
    физических интерфейсов (LAN, Wi-Fi, линк). Мосты docker/veth не берём — они появляются и пропадают,
    и сертификат перевыпускался бы на каждом старте модели."""
    host = socket.gethostname()
    return list(dict.fromkeys([host, f"{host}.local", "localhost", "127.0.0.1", *[str(i.ip) for i in _interfaces()]]))
