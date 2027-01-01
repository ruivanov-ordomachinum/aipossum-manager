"""Веса из Hugging Face и по URL (ADR-001 §10): HF-токены (AES-256-GCM), запрос состава репозитория, путь кэша на узле.

Скачивает агент (перед запуском контейнера, с докачкой и проверкой sha256). CP: хранит токены зашифрованными
(ключ data/keys/secrets.key, 0600, входит в бэкап), отдаёт агенту расшифрованный токен только внутри команды
START (mTLS-канал), показывает в UI состав и размер репозитория до создания модели.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .db import setting
from .errors import ApiError

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
REV_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
FILE_RE = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")
WEIGHT_EXT = (".safetensors", ".bin", ".pt", ".pth", ".gguf")


def endpoint() -> str:
    return os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")


class Cipher:
    """AES-256-GCM; AAD — имя секрета (шифртекст нельзя переставить на другое имя)."""

    def __init__(self, key: bytes):
        self._aead = AESGCM(key)

    def seal(self, name: str, value: str) -> str:
        nonce = os.urandom(12)
        return base64.b64encode(nonce + self._aead.encrypt(nonce, value.encode(), name.encode())).decode()

    def open(self, name: str, blob: str) -> str:
        raw = base64.b64decode(blob)
        return self._aead.decrypt(raw[:12], raw[12:], name.encode()).decode()


HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*(:[0-9]{1,5})?$")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def token_hosts(r: sqlite3.Row) -> list[str]:
    """Хосты, которым можно отдать токен; не заданы — только Hugging Face (HF_ENDPOINT)."""
    return json.loads(r["hosts"]) if r["hosts"] else [urllib.parse.urlsplit(endpoint()).netloc.lower()]


def check_token_url(r: sqlite3.Row, url: str) -> None:
    """Токен уходит только своему хосту и только по https (http — для localhost: он не покидает узел)."""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower().removesuffix(":443") if p.scheme == "https" else p.netloc.lower()
    if p.scheme != "https" and p.hostname not in LOOPBACK:
        raise ApiError("bad_request", "с токеном — только https: по http его увидит вся сеть", {"host": host})
    if host not in token_hosts(r):
        raise ApiError("bad_request", f"токен «{r['name']}» не разрешён для {host} — администратор может добавить хост"
                       " на странице «Веса» → «Токены»", {"token_name": r["name"], "host": host,
                                                          "hosts": token_hosts(r)})


def token_value(con: sqlite3.Connection, cipher: Cipher, token_id: str | None, url: str) -> str:
    """Расшифрованный токен для запроса по url. Хост сверяется и здесь, а не только при приёме запроса: список
    могли сузить, пока операция ждала узел."""
    if not token_id:
        return ""
    r = con.execute("SELECT name, secret_cipher, hosts FROM hf_token WHERE id=?", (token_id,)).fetchone()
    if not r:
        raise ApiError("unprocessable", "HF-токен модели удалён")
    check_token_url(r, url)
    return cipher.open(r["name"], r["secret_cipher"])


def token_id_by_name(con: sqlite3.Connection, name: str | None, url: str) -> str | None:
    if not name:
        return None
    r = con.execute("SELECT id, name, hosts FROM hf_token WHERE name=?", (name,)).fetchone()
    if not r:
        raise ApiError("unprocessable", "HF-токен с таким именем не найден", {"token_name": name})
    check_token_url(r, url)
    return r["id"]


KEY_PARAMS = ("token", "access_token", "auth_token", "api_key", "apikey", "key", "password", "secret")


def check_source_url(con: sqlite3.Connection, u: dict) -> None:
    """Источник url: адрес без логина и ключа (он попал бы в журнал операций), токен — своему хосту."""
    url = u.get("url") or ""
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("https", "http") or not p.netloc or p.username or p.password:
        raise ApiError("bad_request", "url.url — http(s) без логина/пароля в адресе", {"url": url[:200]})
    if any(k.lower().replace("-", "_") in KEY_PARAMS for k in urllib.parse.parse_qs(p.query)):
        raise ApiError("bad_request", "ключ в адресе попадёт в журнал операций — уберите его из ссылки и выберите "
                       "сохранённый токен (url.token_name)")
    sha = u.get("sha256")
    if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ApiError("bad_request", "url.sha256 — 64 hex", {"sha256": sha})
    token_id_by_name(con, u.get("token_name"), url)


# ── путь кэша на узле ────────────────────────────────────────────────────
def cache_dir(con: sqlite3.Connection) -> str:
    """settings.weights_cache_dir; по умолчанию — {первый mount_allowed_roots}/hub (каталог должен быть под ними)."""
    v = (setting(con, "weights_cache_dir", "") or "").strip()
    if v:
        return posixpath.normpath(v)
    roots = [x.strip() for x in (setting(con, "mount_allowed_roots", "") or "").split(",") if x.strip()]
    return posixpath.join(posixpath.normpath(roots[0]) if roots else "/var/lib/dgx/models", "hub")


def weights_path(con: sqlite3.Connection, w: sqlite3.Row | dict) -> str:
    """Где веса лежат на узле: local — как задано; hf snapshot — каталог {repo}@{rev}; hf file / url — файл."""
    kind = w["source_kind"]
    if kind == "local":
        return w["path"]
    base = cache_dir(con)
    if kind == "hf":
        d = posixpath.join(base, f"{w['repo_id'].replace('/', '--')}@{(w['revision'] or 'main').replace('/', '--')}")
        return posixpath.join(d, w["filename"]) if w["hf_mode"] == "file" else d
    u = urllib.parse.urlparse(w["url"])
    name = posixpath.basename(u.path) or "weights"
    return posixpath.join(base, "url", hashlib.sha256(w["url"].encode()).hexdigest()[:16], name)


def comfy_dir(con: sqlite3.Connection) -> str:
    """settings.comfyui_models_dir — каталог моделей ComfyUI на узлах (<dir>/<категория>/<файл>); "" — не задан."""
    v = (setting(con, "comfyui_models_dir", "") or "").strip()
    return posixpath.normpath(v) if v else ""


# ── HF API ───────────────────────────────────────────────────────────────
def _get_json(url: str, token: str, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "dgx-spark-manager"} |  # noqa: S310 — HF_ENDPOINT
                                 ({"Authorization": f"Bearer {token}"} if token else {}))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — https HF_ENDPOINT
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ApiError("unprocessable", "HF: нет доступа к репозиторию (приватный/gated — нужен токен с доступом)",
                           {"status": e.code}) from e
        if e.code == 404:
            raise ApiError("unprocessable", "HF: репозиторий или ревизия не найдены", {"status": 404}) from e
        raise ApiError("unavailable", "HF API вернул ошибку", {"status": e.code}) from e
    except (OSError, ValueError) as e:
        raise ApiError("unavailable", "HF API недоступен", {"error": str(e)[:200]}) from e


def select_files(siblings: list[dict], mode: str, file: str | None) -> list[dict]:
    """Какие файлы качает агент (та же логика в agent/internal/weights): snapshot — всё, кроме original/ и
    дублей .bin/.pt/.gguf, если есть safetensors; file — файл и остальные шарды того же GGUF (-0000N-of-0000M)."""
    files = [s for s in siblings if s.get("rfilename")]
    if mode == "file":
        m = re.match(r"^(.*)-\d{5}-of-(\d{5})\.gguf$", file or "")
        if m:
            pat = re.compile(re.escape(m.group(1)) + r"-\d{5}-of-" + m.group(2) + r"\.gguf$")
            return [s for s in files if pat.match(s["rfilename"])]
        return [s for s in files if s["rfilename"] == file]
    files = [s for s in files if not s["rfilename"].startswith("original/") and s["rfilename"] != ".gitattributes"]
    if any(s["rfilename"].endswith(".safetensors") for s in files):
        files = [s for s in files if not s["rfilename"].endswith((".bin", ".pt", ".pth", ".gguf"))]
    return files


def resolve(repo: str, revision: str, token: str, mode: str, file: str | None) -> dict:
    if not REPO_RE.match(repo) or not REV_RE.match(revision):
        raise ApiError("bad_request", "repo — owner/name, revision — ветка, тег или commit")
    info = _get_json(f"{endpoint()}/api/models/{repo}/revision/{urllib.parse.quote(revision, safe='')}?blobs=true",
                     token)
    sib = info.get("siblings") or []
    chosen = select_files(sib, mode, file)
    if mode == "file" and not chosen:
        raise ApiError("unprocessable", "файл не найден в репозитории", {"file": file})
    size = lambda s: (s.get("lfs") or {}).get("size") or s.get("size") or 0  # noqa: E731
    cfg = None
    if any(s.get("rfilename") == "config.json" for s in sib):
        try:
            cfg = config_summary(_get_json(f"{endpoint()}/{repo}/resolve/{info.get('sha') or revision}/config.json",
                                           token))
        except ApiError:
            cfg = None
    return {
        "repo": repo, "revision": revision, "commit": info.get("sha"), "gated": bool(info.get("gated")),
        "private": bool(info.get("private")), "mode": mode,
        "files": [{"name": s["rfilename"], "size_bytes": size(s),
                   "sha256": (s.get("lfs") or {}).get("sha256")} for s in chosen],
        "size_bytes": sum(size(s) for s in chosen),
        "gguf": [{"name": s["rfilename"], "size_bytes": size(s)} for s in sib
                 if s.get("rfilename", "").endswith(".gguf")],
        "has_safetensors": any(s.get("rfilename", "").endswith(".safetensors") for s in sib),
        **({"config": cfg} if cfg else {}),
    }


def config_summary(c: dict) -> dict:
    """Из config.json — то, по чему видно, подходит ли драфт speculative к модели (словарь и архитектура)."""
    t = c.get("text_config") if isinstance(c.get("text_config"), dict) else {}
    out = {"architectures": c.get("architectures") or t.get("architectures"),
           "model_type": c.get("model_type"), "vocab_size": c.get("vocab_size") or t.get("vocab_size"),
           "hidden_size": c.get("hidden_size") or t.get("hidden_size")}
    return {k: v for k, v in out.items() if v is not None}
