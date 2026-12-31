"""Подпись пакета выпуска: пакету верят, только если его контрольную сумму подписал владелец проекта.

GitHub собирает `<пакет>.tar` и `<пакет>.tar.sha256`; владелец подписывает файл суммы своим ключом, которого на GitHub
нет (`scripts/sign-release.sh`, обычный `ssh-keygen -Y sign`). Поэтому захваченный аккаунт GitHub не даёт права
выпустить обновление. Имя файла входит в подписанное: старый подписанный пакет не выдать за новую версию.

RELEASE_KEYS — открытые ключи (строки `ssh-ed25519 AAAA…`). Замена ключа: сначала выпуск, подписанный старым, где есть оба.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import struct
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

RELEASE_KEYS: tuple[str, ...] = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E aipossum-release",   # 2026-12-31
)
NAMESPACE = b"aipossum-release"
_LINE = re.compile(r"([0-9a-f]{64}) [ *]([A-Za-z0-9][A-Za-z0-9._-]*\.tar)\n?")


class SignatureError(Exception):
    pass


def _strings(b: bytes, n: int) -> list[bytes]:
    """n строк SSH (длина uint32 + байты) подряд, без остатка."""
    out = []
    for _ in range(n):
        if len(b) < 4 or len(b) - 4 < (k := struct.unpack(">I", b[:4])[0]):
            raise SignatureError("подпись повреждена")
        out.append(b[4:4 + k])
        b = b[4 + k:]
    if b:
        raise SignatureError("подпись повреждена")
    return out


def _string(b: bytes) -> bytes:
    return struct.pack(">I", len(b)) + b


def _key_blob(line: str) -> bytes:
    kind, blob = line.split()[:2]
    if kind != "ssh-ed25519":
        raise SignatureError("ключ выпуска должен быть ssh-ed25519")
    return base64.b64decode(blob)


def verify(message: bytes, armored: str, keys: tuple[str, ...] | None = None) -> None:
    """Формат SSHSIG (PROTOCOL.sshsig). Не подошла — SignatureError."""
    keys = RELEASE_KEYS if keys is None else keys
    if not keys:
        raise SignatureError("ключ выпуска ещё не задан — подпись проверить нечем")
    m = re.fullmatch(r"\s*-----BEGIN SSH SIGNATURE-----\s+([A-Za-z0-9+/=\s]+?)\s+-----END SSH SIGNATURE-----\s*", armored)
    try:
        raw = base64.b64decode("".join(m[1].split()), validate=True) if m else b""
    except binascii.Error:
        raw = b""
    if raw[:10] != b"SSHSIG" + struct.pack(">I", 1):
        raise SignatureError("это не подпись SSH")
    pub, ns, reserved, alg, sig = _strings(raw[10:], 5)
    if ns != NAMESPACE:
        raise SignatureError("подпись сделана не для выпуска")
    if pub not in [_key_blob(k) for k in keys]:
        raise SignatureError("подписано чужим ключом")
    if alg not in (b"sha512", b"sha256"):
        raise SignatureError("подпись повреждена")
    sig_kind, sig_raw = _strings(sig, 2)
    _, key_raw = _strings(pub, 2)
    signed = b"SSHSIG" + b"".join(map(_string, (ns, reserved, alg, hashlib.new(alg.decode(), message).digest())))
    try:
        if sig_kind != b"ssh-ed25519":
            raise InvalidSignature
        Ed25519PublicKey.from_public_bytes(key_raw).verify(sig_raw, signed)
    except (InvalidSignature, ValueError) as e:
        raise SignatureError("подпись не сходится") from e


def verify_package(tar: Path, keys: tuple[str, ...] | None = None) -> str:
    """Рядом с пакетом лежат `.sha256` и `.sha256.sig`. → sha256 пакета; иначе SignatureError."""
    sums, sig = tar.with_name(tar.name + ".sha256"), tar.with_name(tar.name + ".sha256.sig")
    for f in (tar, sums, sig):
        if not f.is_file():
            raise SignatureError(f"нет файла {f.name}")
    if sums.stat().st_size > 1024 or sig.stat().st_size > 4096:
        raise SignatureError("файл суммы или подписи слишком большой")
    message = sums.read_bytes()
    try:
        verify(message, sig.read_text(encoding="ascii"), keys)
    except UnicodeDecodeError as e:
        raise SignatureError("это не подпись SSH") from e
    m = _LINE.fullmatch(message.decode("utf-8", "replace"))
    if not m or m[2] != tar.name:
        raise SignatureError("подписана сумма другого файла")
    with tar.open("rb") as f:
        got = hashlib.file_digest(f, "sha256").hexdigest()
    if got != m[1]:
        raise SignatureError("пакет не совпадает с подписанной суммой")
    return got
