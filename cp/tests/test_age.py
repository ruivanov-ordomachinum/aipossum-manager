"""Шифрование копий в формате age v1 (X25519): совместимость с самой утилитой age."""

import base64
import io
import shutil
import subprocess
import tempfile

import pytest

from dgx_cp.age import AgeError, Writer, decrypt, new_identity, recipient_of

# ключ и файл сделаны утилитой age 1.x; больше нигде не используются
KEY = "AGE-SECRET-KEY-1RA9X7JAWAMY9JJX53NQ5Q5SCC4VZGTL72YJJNHJANZMJA7SN9HUSGVULZ9"
PUB = "age1zlac6fja684xukrt8qgtgpelvqapcdljkdreqwxyyf4nzclqw4msedw3e6"
VECTOR = base64.b64decode(
    "YWdlLWVuY3J5cHRpb24ub3JnL3YxCi0+IFgyNTUxOSB1MWN2c2hCU2NGdVVuT25iUE42MjNLaWhHQ05VdytSRE9aOGNGY0ZIaEdBClRlSFFObGUrY3BWcVE2K1VLSUVnQ0RpcktaRkI5VE9OcGZLb0E3YVZKb3cKLS0tIDFDZUZ6NzFUdnNQUm5GcFFIOHFQMmlsbjRRQkNSSmlKRXhYd25ncHZOQUUKpUiOdvHj0ZmBVMVMNc6Ty/JQM2w+/j81FTdgvicKJfa7l/VXLvVTpKLXUslFU+AGwA==")
CHUNK = 64 * 1024


def seal(data: bytes, to: str, piece: int = 10_000) -> bytes:
    out = io.BytesIO()
    w = Writer(out, to)
    for i in range(0, len(data), piece):
        w.write(data[i:i + piece])
    w.close()
    return out.getvalue()


def unseal(blob: bytes, key: str) -> bytes:
    out = io.BytesIO()
    decrypt(io.BytesIO(blob), out, key)
    return out.getvalue()


def test_reads_file_made_by_age():
    assert recipient_of(KEY) == PUB
    assert unseal(VECTOR, KEY).decode() == "привет, age"


@pytest.mark.parametrize("n", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK])
def test_roundtrip(n):
    key, pub = new_identity()
    data = bytes(i * 7 % 251 for i in range(n))
    blob = seal(data, pub)
    assert unseal(blob, key) == data
    if age := shutil.which("age"):
        with tempfile.NamedTemporaryFile("w", suffix=".key") as f, tempfile.NamedTemporaryFile(suffix=".age") as b:
            f.write(key)
            f.flush()
            b.write(blob)
            b.flush()
            assert subprocess.run([age, "-d", "-i", f.name, b.name],  # noqa: S603
                                  capture_output=True, check=True).stdout == data


def test_wrong_key_damage_and_truncation():
    key, pub = new_identity()
    blob = seal(b"x" * (2 * CHUNK), pub)
    with pytest.raises(AgeError, match="другим ключом"):
        unseal(blob, KEY)
    for bad in (blob[:-1] + bytes([blob[-1] ^ 1]), blob[:-(CHUNK + 16)], blob[:-20], blob.replace(b"X25519", b"X25518")):
        with pytest.raises(AgeError):
            unseal(bad, key)
    with pytest.raises(AgeError, match="age"):
        unseal(b"PK\x03\x04", key)


@pytest.mark.parametrize("bad", ["", "age1", PUB[:-1], PUB[:-1] + ("q" if PUB[-1] != "q" else "p"), KEY, "ssh-ed25519 AAAA"])
def test_bad_recipient(bad):
    with pytest.raises(AgeError):
        Writer(io.BytesIO(), bad)
