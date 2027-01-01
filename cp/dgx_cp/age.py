"""Шифрование файлов в формате age v1 с ключом X25519 (age-encryption.org/v1).

Резервная копия шифруется открытым ключом (age1…), а секретный (AGE-SECRET-KEY-1…) хранится у владельца вне узла.
Формат — стандартный: копию открывает и этот модуль, и утилита age без нашего кода.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

INTRO = b"age-encryption.org/v1\n"
CHUNK, TAG = 64 * 1024, 16
RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class AgeError(ValueError):
    pass


# ── bech32 (BIP 173): так age записывает ключи ──
_B32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(values: list[int]) -> int:
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i, g in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            chk ^= g if top >> i & 1 else 0
    return chk


def _expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _regroup(data, frm: int, to: int, pad: bool) -> list[int]:
    acc = bits = 0
    out = []
    for v in data:
        acc = acc << frm | v
        bits += frm
        while bits >= to:
            bits -= to
            out.append(acc >> bits & (1 << to) - 1)
    if pad and bits:
        out.append(acc << to - bits & (1 << to) - 1)
    elif not pad and (bits >= frm or acc & (1 << bits) - 1):
        raise AgeError("ключ повреждён")
    return out


def _encode(hrp: str, raw: bytes) -> str:
    d = _regroup(raw, 8, 5, True)
    chk = _polymod(_expand(hrp) + d + [0] * 6) ^ 1
    return hrp + "1" + "".join(_B32[x] for x in d + [chk >> 5 * (5 - i) & 31 for i in range(6)])


def _decode(hrp: str, s: str) -> bytes:
    s = s.strip()
    low = s.lower()
    body = low.removeprefix(hrp + "1")
    if s not in (low, s.upper()) or body == low or not body or any(c not in _B32 for c in body):
        raise AgeError("это не ключ age: " + ("ожидается age1…" if hrp == "age" else "ожидается AGE-SECRET-KEY-1…"))
    d = [_B32.index(c) for c in body]
    if _polymod(_expand(hrp) + d) != 1:
        raise AgeError("в ключе age опечатка")
    raw = bytes(_regroup(d[:-6], 5, 8, False))
    if len(raw) != 32:
        raise AgeError("ключ age неверной длины")
    return raw


# ── ключи ──
def _public(k: X25519PrivateKey) -> bytes:
    return k.public_key().public_bytes(*RAW)


def new_identity() -> tuple[str, str]:
    """→ (секретный ключ AGE-SECRET-KEY-1…, открытый age1…)."""
    raw = os.urandom(32)
    return _encode("age-secret-key-", raw).upper(), _encode("age", _public(X25519PrivateKey.from_private_bytes(raw)))


def recipient_of(identity: str) -> str:
    return _encode("age", _public(X25519PrivateKey.from_private_bytes(_decode("age-secret-key-", identity))))


def check_recipient(recipient: str) -> str:
    return _encode("age", _decode("age", recipient))


# ── формат ──
def _b64(b: bytes) -> bytes:
    return base64.b64encode(b).rstrip(b"=")


def _unb64(b: bytes) -> bytes:
    try:
        return base64.b64decode(b + b"=" * (-len(b) % 4), validate=True)
    except ValueError as e:
        raise AgeError("заголовок файла повреждён") from e


def _hkdf(key: bytes, salt: bytes, info: bytes) -> bytes:
    return HKDF(hashes.SHA256(), 32, salt, info).derive(key)


def _wrap_key(shared: bytes, eph: bytes, pub: bytes) -> ChaCha20Poly1305:
    return ChaCha20Poly1305(_hkdf(shared, eph + pub, b"age-encryption.org/v1/X25519"))


def _mac(file_key: bytes, head: bytes) -> bytes:
    return hmac.new(_hkdf(file_key, b"", b"header"), head, hashlib.sha256).digest()


def _nonce(n: int, last: bool) -> bytes:
    return n.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


class Writer:
    """Файл только для записи: шифрует и пишет в out. close() обязателен — без него файл считается обрезанным."""

    def __init__(self, out: BinaryIO, recipient: str):
        pub = _decode("age", recipient)
        eph = X25519PrivateKey.generate()
        file_key, nonce = os.urandom(16), os.urandom(16)
        share = _public(eph)
        wrapped = _wrap_key(eph.exchange(X25519PublicKey.from_public_bytes(pub)), share, pub).encrypt(bytes(12), file_key, None)
        head = INTRO + b"-> X25519 " + _b64(share) + b"\n" + _b64(wrapped) + b"\n---"
        self.out, self.buf, self.n = out, bytearray(), 0
        self.aead = ChaCha20Poly1305(_hkdf(file_key, nonce, b"payload"))
        out.write(head + b" " + _b64(_mac(file_key, head)) + b"\n" + nonce)

    def write(self, data) -> int:
        self.buf += data
        while len(self.buf) > CHUNK:                        # последний кусок, даже полный, пишет close()
            self._put(False)
        return len(data)

    def _put(self, last: bool) -> None:
        self.out.write(self.aead.encrypt(_nonce(self.n, last), bytes(self.buf[:CHUNK]), None))
        del self.buf[:CHUNK]
        self.n += 1

    def close(self) -> None:
        self._put(True)

    def __enter__(self) -> Writer:
        return self

    def __exit__(self, kind, *_) -> None:
        if kind is None:                                    # после ошибки файл должен остаться заведомо обрезанным
            self.close()


def _header(src: BinaryIO) -> tuple[bytes, list[tuple[list[bytes], bytes]], bytes]:
    """→ (заголовок до MAC, получатели (аргументы, тело), MAC)."""
    if src.readline(len(INTRO)) != INTRO:
        raise AgeError("это не файл age")
    head, stanzas = INTRO, []
    for _ in range(1000):
        line = src.readline(4096)
        if line.startswith(b"--- "):
            return head + b"---", stanzas, _unb64(line[4:].rstrip(b"\n"))
        if line.startswith(b"-> "):
            stanzas.append((line[3:].split(), b""))
        elif line.endswith(b"\n") and stanzas:
            stanzas[-1] = (stanzas[-1][0], stanzas[-1][1] + line[:-1])
        else:
            break
        head += line
    raise AgeError("заголовок файла повреждён")


def decrypt(src: BinaryIO, out: BinaryIO, identity: str) -> None:
    """src → out. Пишет по мере чтения: при AgeError уже записанное использовать нельзя."""
    key = X25519PrivateKey.from_private_bytes(_decode("age-secret-key-", identity))
    head, stanzas, mac = _header(src)
    file_key = None
    for args, body in stanzas:
        if len(args) != 2 or args[0] != b"X25519":
            continue
        share = _unb64(args[1])
        try:
            shared = key.exchange(X25519PublicKey.from_public_bytes(share))
            file_key = _wrap_key(shared, share, _public(key)).decrypt(bytes(12), _unb64(body), None)
            break
        except (InvalidTag, ValueError):
            continue
    if file_key is None:
        raise AgeError("файл зашифрован другим ключом")
    if not hmac.compare_digest(mac, _mac(file_key, head)):
        raise AgeError("заголовок файла повреждён")
    aead = ChaCha20Poly1305(_hkdf(file_key, src.read(16), b"payload"))
    n, block = 0, src.read(CHUNK + TAG)
    while True:
        following = src.read(CHUNK + TAG)
        try:
            out.write(aead.decrypt(_nonce(n, not following), block, None))
        except (InvalidTag, ValueError) as e:
            raise AgeError("файл повреждён или обрезан") from e
        if not following:
            return
        n, block = n + 1, following
