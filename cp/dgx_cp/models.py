"""Модели: валидация, бюджет памяти и fit (ADR-001 §6), переходы статусов (B12), снапшот для агента.

API ↔ БД: context_length↔max_model_len, quant↔quantization, engine↔env_key, serving_port↔port,
error↔error_message; веса — model_weights (local_path↔path, hf.repo↔repo_id, hf.file↔filename).
"""

from __future__ import annotations

import json
import math
import posixpath
import re
import sqlite3
import urllib.parse
import uuid
from typing import Any

from .db import now_ms, setting, tx
from .errors import ApiError
from .hf import (
    FILE_RE,
    REPO_RE,
    REV_RE,
    Cipher,
    cache_dir,
    check_source_url,
    comfy_dir,
    endpoint,
    token_id_by_name,
    token_value,
    weights_path,
)
from .pb import agent_pb2 as pb

ACTIVE = ("queued", "loading", "serving")          # занимают память и порт
PORT_MIN, PORT_MAX = 18000, 18999                   # B14
# Флаги, которыми управляет CP: в extra_args их подменять нельзя.
MANAGED_FLAGS = {"--port", "--host", "--served-model-name", "--kv-cache-memory-bytes", "--max-model-len",
                 "--max-num-seqs", "--kv-cache-dtype", "--chat-template", "--speculative-config"}
# llama-server: поля модели → -m/--alias/-c/-np/-ngl/-b/--cache-type-*/--chat-template(-file), агент ставит --metrics
MANAGED_FLAGS_LLAMA = {"-m", "--model", "--alias", "-a", "--host", "--port", "-c", "--ctx-size", "-np", "--parallel",
                       "-ngl", "--n-gpu-layers", "--gpu-layers", "-b", "--batch-size", "--cache-type-k", "-ctk",
                       "--cache-type-v", "-ctv", "--chat-template", "--chat-template-file", "--metrics"}
_SECRET_ENV = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY)", re.I)
_FORBIDDEN_TARGETS = ("/", "/etc", "/proc", "/sys", "/dev", "/usr", "/bin", "/sbin", "/lib", "/root", "/var/run")


# ── сериализация ─────────────────────────────────────────────────────────
def _j(v: str | None, default: Any = None) -> Any:
    return json.loads(v) if v else default


def draft_of(m: sqlite3.Row | dict) -> dict | None:
    """Источник весов драфт-модели speculative (speculative.draft) или None."""
    spec = _j(m["speculative"]) if "speculative" in m.keys() else None
    d = spec.get("draft") if isinstance(spec, dict) else None
    return d if isinstance(d, dict) else None


def draft_row(d: dict) -> dict:
    """speculative.draft → строка в форме model_weights (для weights_path). vLLM — каталог (snapshot),
    llama.cpp — один файл .gguf (hf.file)."""
    hf = d.get("hf") or {}
    file = hf.get("file") or None
    return {"source_kind": d["source_kind"], "path": d.get("local_path"), "repo_id": hf.get("repo"),
            "revision": hf.get("revision") or "main", "hf_mode": "file" if file else "snapshot", "filename": file,
            "url": None}


def budget_bytes(con: sqlite3.Connection, m: sqlite3.Row | dict, weights_size: int | None) -> int:
    """веса + веса драфта speculative + KV (у vLLM KV драфта берётся из того же kv-cache-memory-bytes) + накладные."""
    engine = engine_of(m["env_key"])
    overhead = int(setting(con, f"engine_overhead_bytes_{engine}", "0") or 0)
    draft = int((draft_of(m) or {}).get("size_bytes") or 0)
    return int(weights_size or 0) + draft + int(m["kv_cache_bytes"] or 0) + overhead


def model_out(con: sqlite3.Connection, m: sqlite3.Row) -> dict:
    w = con.execute("SELECT * FROM model_weights WHERE model_id=?", (m["id"],)).fetchone()
    weights: dict[str, Any] = {"source_kind": w["source_kind"] if w else "local"}
    if w:
        if w["source_kind"] == "local":
            weights["local_path"] = w["path"]
        elif w["source_kind"] == "hf":
            tok = con.execute("SELECT name FROM hf_token WHERE id=?", (m["hf_token_ref"],)).fetchone() \
                if m["hf_token_ref"] else None
            weights["hf"] = {k: v for k, v in (("repo", w["repo_id"]), ("file", w["filename"]),
                                                ("revision", w["revision"]), ("mode", w["hf_mode"]),
                                                ("token_name", tok["name"] if tok else None)) if v}
        elif w["source_kind"] == "url":
            weights["url"] = {k: v for k, v in (("url", w["url"]), ("sha256", w["sha256"])) if v}
        if w["source_kind"] != "local":
            weights["cache_path"] = weights_path(con, w)
            if w["downloaded_at_ms"]:
                weights["downloaded_at_ms"] = w["downloaded_at_ms"]
        if w["size_bytes"] is not None:
            weights["size_bytes"] = w["size_bytes"]
        if w["sha256"]:
            weights["sha256"] = w["sha256"]
    out = {
        "id": m["id"], "name": m["name"], "display_name": m["display_name"], "status": m["status"],
        "task": m["task"], "engine": m["env_key"], "quant": m["quantization"],
        "context_length": m["max_model_len"], "n_gpu_layers": m["n_gpu_layers"], "n_parallel": m["n_parallel"],
        "batch_size": m["batch_size"], "format": m["format"], "kv_cache_bytes": m["kv_cache_bytes"],
        "kv_cache_dtype": m["kv_cache_dtype"], "chat_template": m["chat_template"],
        "speculative": _spec_out(con, m), "sampling": _j(m["sampling"]) or None, "extra_args": _j(m["extra_args"], []),
        "mounts": _j(m["mounts"], []), "env": _j(m["env"], {}),
        "placement_node_id": m["placement_node_id"], "relocation_policy": m["relocation_policy"],
        "protected": bool(m["protected"]),
        "aliases": _j(m["aliases"], []), "budget_bytes": budget_bytes(con, m, w["size_bytes"] if w else None),
        "weights": weights, "node_ids": [m["node_id"]] if m["node_id"] else [],
        "serving_port": m["port"], "error": m["error_message"],
        "created_at_ms": m["created_at_ms"], "updated_at_ms": m["updated_at_ms"],
    }
    if m["replica_of"]:
        out["replica_of"] = m["replica_of"]
    else:
        reps = [r[0] for r in con.execute("SELECT id FROM model WHERE replica_of=? ORDER BY name", (m["id"],))]
        if reps:
            out["replicas"] = reps
    if m["status"] in ("queued", "loading"):
        op = con.execute("SELECT result FROM operation WHERE kind='start' AND status IN ('queued','running')"
                         " AND json_extract(payload,'$.model_id')=? ORDER BY created_at_ms DESC LIMIT 1",
                         (m["id"],)).fetchone()
        res = json.loads(op["result"]) if op and op["result"] else {}
        if res.get("message"):
            out["progress"] = {"pct": res.get("progress_pct", 0), "message": res["message"]}
    if m["status"] in ("queued", "loading", "serving") and (op := pending_stop(con, m["id"])):
        p = json.loads(op["payload"])           # до подтверждения агента статус прежний: контейнер ещё жив
        out["stopping"] = {"action": p.get("action", "restart") if p.get("then") else "stop", "since_ms": op["created_at_ms"]}
    return {k: v for k, v in out.items() if v is not None}


def pending_stop(con: sqlite3.Connection, model_id: str) -> sqlite3.Row | None:
    """Остановка (или перезапуск), которую агент ещё не подтвердил; stray — лишний контейнер на прежнем узле, не она."""
    return con.execute("SELECT * FROM operation WHERE kind='stop' AND status IN ('queued','running')"
                       " AND json_extract(payload,'$.model_id')=? AND json_extract(payload,'$.stray') IS NULL"
                       " ORDER BY created_at_ms LIMIT 1", (model_id,)).fetchone()


def _spec_out(con: sqlite3.Connection, m: sqlite3.Row) -> dict | None:
    spec = _j(m["speculative"])
    d = draft_of(m)
    if d:
        spec = {**spec, "draft": {**d, "cache_path": weights_path(con, draft_row(d))}} if d["source_kind"] != "local" \
            else spec
    return spec


def get_model(con: sqlite3.Connection, model_id: str) -> sqlite3.Row:
    r = con.execute("SELECT * FROM model WHERE id=? OR name=?", (model_id, model_id)).fetchone()
    if not r:
        raise ApiError("not_found", "модель не найдена")
    return r


# ── валидация ────────────────────────────────────────────────────────────
def _abs_norm(p: str, what: str) -> str:
    if not p.startswith("/") or "\x00" in p:
        raise ApiError("bad_request", f"{what}: нужен абсолютный путь", {"path": p})
    n = posixpath.normpath(p)
    if n != (p.rstrip("/") or "/"):
        raise ApiError("bad_request", f"{what}: путь должен быть нормализован (без .. и //)", {"path": p})
    return n


def _under(path: str, roots: list[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def allowed_roots(con: sqlite3.Connection) -> list[str]:
    raw = setting(con, "mount_allowed_roots", "") or ""
    return [posixpath.normpath(x.strip()) for x in raw.split(",") if x.strip()]


def engine_of(env_key: str | None) -> str:
    return (env_key or "vllm:").split(":", 1)[0]


CUDA_MIN_DRIVER = {13: 580, 12: 525, 11: 450}   # минимальный драйвер Linux для мажорной версии CUDA (NVIDIA)


def _ver(s) -> tuple[int, ...]:
    out = []
    for part in str(s or "").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits:
            break
        out.append(int(digits))
    return tuple(out)


def compat_problems(compat: dict | None, node: sqlite3.Row) -> list[str]:
    """Почему образ окружения не запустится на узле (RT-18): архитектура GPU и драйвер. Пусто — совместим или
    данных нет (узел ещё не прислал capabilities / в каталоге нет требований) — тогда решает гейт на железе."""
    c, out = compat or {}, []
    need, have = _ver(c.get("gpu_capability")), _ver(node["gpu_capability"])
    if need and have and (have[0] != need[0] or have < need):
        out.append(f"образ собран для GPU sm_{''.join(map(str, need))}, у узла sm_{''.join(map(str, have))}")
    drv = _ver(node["driver_version"])
    if drv:
        mins = [(_ver(c.get("driver_min")), f"драйвер ≥ {c.get('driver_min')}")]
        cuda = _ver(c.get("cuda_min"))
        if cuda and cuda[0] in CUDA_MIN_DRIVER:
            mins.append(((CUDA_MIN_DRIVER[cuda[0]],), f"CUDA {c['cuda_min']} (драйвер ≥ {CUDA_MIN_DRIVER[cuda[0]]})"))
        out += [f"нужен {what}, у узла драйвер {node['driver_version']}" for v, what in mins if v and drv[:len(v)] < v]
    return out


def validate(con: sqlite3.Connection, f: dict, current_env_key: str | None = None) -> None:
    """Проверки, не выражаемые pydantic-схемой. Ошибка → 400/422. current_env_key — при PATCH без engine."""
    if f.get("engine") is not None:
        env = con.execute("SELECT engine FROM environment WHERE key=?", (f["engine"],)).fetchone()
        if not env:
            raise ApiError("unprocessable", "неизвестное окружение engine:version", {"engine": f["engine"]})
    engine = engine_of(f.get("engine") or current_env_key)
    if engine == "comfyui":
        _validate_comfy(con, f)
    if engine == "llama.cpp":
        lp = (f.get("weights") or {}).get("local_path")
        if lp is not None and not lp.endswith(".gguf"):
            raise ApiError("bad_request", "для llama.cpp weights.local_path — файл .gguf (первый шард)", {"path": lp})
    roots = allowed_roots(con)
    w = f.get("weights")
    if w is not None and engine != "comfyui":
        _validate_weights(con, w, engine, roots)
    for mnt in f.get("mounts") or []:
        src = _abs_norm(mnt["source"], "mounts.source")
        dst = _abs_norm(mnt["target"], "mounts.target")
        if not _under(src, roots):
            raise ApiError("bad_request", "mounts.source вне settings.mount_allowed_roots",
                           {"source": src, "allowed_roots": roots})
        if dst in _FORBIDDEN_TARGETS:
            raise ApiError("bad_request", "mounts.target закрывает системный каталог контейнера", {"target": dst})
    for k in (f.get("env") or {}):
        if _SECRET_ENV.search(k):
            raise ApiError("bad_request", "секреты в env не передаются (используйте hf.token_name)", {"name": k})
    managed = MANAGED_FLAGS_LLAMA if engine == "llama.cpp" else MANAGED_FLAGS_COMFY if engine == "comfyui" \
        else MANAGED_FLAGS
    for a in f.get("extra_args") or []:
        if a.split("=", 1)[0] in managed:
            raise ApiError("bad_request", "флаг задаётся полем модели, а не extra_args", {"arg": a})
    tpl = f.get("chat_template")
    if isinstance(tpl, str) and tpl.startswith("/") and not _under(_abs_norm(tpl, "chat_template"), roots):
        raise ApiError("bad_request", "chat_template вне settings.mount_allowed_roots", {"path": tpl})
    if f.get("speculative"):
        if engine == "llama.cpp":
            _validate_spec_llama(con, f["speculative"], roots)
        else:
            _validate_spec(con, f["speculative"], roots)


# ComfyUI: адрес/порт задаёт агент, каталоги — менеджер; ComfyUI-Manager (установка узлов из интернета) запрещён
MANAGED_FLAGS_COMFY = {"--listen", "--port", "--enable-manager", "--output-directory", "--input-directory",
                       "--user-directory", "--base-directory", "--extra-model-paths-config", "--enable-cors-header",
                       "--tls-keyfile", "--tls-certfile", "--temp-directory"}
COMFY_HOME = "/opt/ComfyUI"                     # каталог ComfyUI в образе docker/comfyui-gb10


def _validate_comfy(con: sqlite3.Connection, f: dict) -> None:
    """ComfyUI как «модель»: весов нет — модели ComfyUI с хоста (settings.comfyui_models_dir); weights.size_bytes —
    резерв памяти узла (учитывается размещением как бюджет). LLM-поля не применяются."""
    base = comfy_dir(con)
    if not base:
        raise ApiError("unprocessable", "сначала укажите каталог моделей ComfyUI на странице «Веса»")
    if f.get("name") == "mcp":                       # https://<хост>:8444/mcp — MCP-сервер для агентов
        raise ApiError("bad_request", "имя «mcp» занято MCP-сервером ComfyUI", {"name": "mcp"})
    w = f.get("weights")
    if w is not None:
        size = w.get("size_bytes") or 0
        if size < 2**30:
            raise ApiError("bad_request", "weights.size_bytes — резерв памяти ComfyUI, не меньше 1 GiB",
                           {"size_bytes": size})
        f["weights"] = {"source_kind": "local", "local_path": base, "size_bytes": size}
    for k in ("speculative", "chat_template", "kv_cache_bytes", "context_length", "sampling"):
        if f.get(k):
            raise ApiError("bad_request", f"{k} не применяется к ComfyUI", {"field": k})


SPEC_NO_DRAFT = ("mtp", "ngram", "suffix")          # методы без отдельной драфт-модели
# драфт — отдельная модель или встроен в чекпойнт (Inkling-2-Mini: {"method":"dspark"} без model, 2026-11-21)
SPEC_OPTIONAL_DRAFT = ("dspark", "dflash")


def _validate_spec(con: sqlite3.Connection, spec: dict, roots: list[str]) -> None:
    """speculative — vLLM --speculative-config; вместо model можно задать draft (источник весов как у модели:
    local или hf) — CP подставит путь на узле, агент скачает, CP смонтирует. Нормализует spec на месте."""
    method = spec.get("method")
    if method is not None and not (isinstance(method, str) and re.fullmatch(r"[a-z0-9_]{1,32}", method)):
        raise ApiError("bad_request", "speculative.method — имя метода vLLM (mtp, eagle3, ngram…)", {"method": method})
    n = spec.get("num_speculative_tokens")
    if n is not None and not (isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 32):
        raise ApiError("bad_request", "speculative.num_speculative_tokens — целое 1–32", {"value": n})
    d = spec.get("draft")
    if d is not None:
        if "model" in spec:
            raise ApiError("bad_request", "speculative: либо draft (источник весов драфта), либо model (путь)")
        if method in SPEC_NO_DRAFT:
            raise ApiError("bad_request", f"для метода {method} драфт-модель не нужна")
        if not isinstance(d, dict) or d.get("source_kind") not in ("local", "hf"):
            raise ApiError("bad_request", "speculative.draft.source_kind — local или hf")
        if d["source_kind"] == "hf":
            d["hf"] = {**(d.get("hf") or {}), "mode": "snapshot"}
            d["hf"].pop("file", None)
        if d.get("size_bytes") is not None and not (isinstance(d["size_bytes"], int) and d["size_bytes"] >= 0):
            raise ApiError("bad_request", "speculative.draft.size_bytes — байты, целое ≥ 0")
        _validate_weights(con, d, "vllm", roots)
        for k in list(d):
            if k not in ("source_kind", "local_path", "hf", "size_bytes"):
                d.pop(k)
    elif isinstance(spec.get("model"), str) and spec["model"].startswith("/"):
        if not _under(_abs_norm(spec["model"], "speculative.model"), roots):
            raise ApiError("bad_request", "speculative.model вне settings.mount_allowed_roots", {"path": spec["model"]})
    elif method not in SPEC_NO_DRAFT + SPEC_OPTIONAL_DRAFT and not spec.get("model"):
        raise ApiError("bad_request", f"speculative: для метода {method or 'по драфту'} нужна драфт-модель (draft)")


# llama-server --spec-type: методы с отдельным файлом-драфтом (-md), MTP (голова — отдельный файл или встроена),
# и n-gram (без драфта). Список — из llama.cpp b12383.
LLAMA_SPEC_DRAFT = ("draft-simple", "draft-eagle3", "draft-dflash", "draft-dflash2", "draft-dspark", "draft-lilicorr")
LLAMA_SPEC_OPTIONAL = ("draft-mtp",)
LLAMA_SPEC_NO_DRAFT = ("ngram-simple", "ngram-map-k", "ngram-map-k4v", "ngram-mod", "ngram-cache")


def _validate_spec_llama(con: sqlite3.Connection, spec: dict, roots: list[str]) -> None:
    """speculative для llama.cpp: {method: --spec-type, draft?: файл .gguf (local или hf.file), n_max?, p_min?}.
    CP сам добавит -md/--spec-type/--spec-draft-n-max/--spec-draft-p-min; агент скачает драфт на узел модели.
    Нормализует spec на месте."""
    method = spec.get("method")
    if method not in LLAMA_SPEC_DRAFT + LLAMA_SPEC_OPTIONAL + LLAMA_SPEC_NO_DRAFT:
        raise ApiError("bad_request", "speculative.method для llama.cpp — тип --spec-type",
                       {"method": method, "allowed": list(LLAMA_SPEC_DRAFT + LLAMA_SPEC_OPTIONAL + LLAMA_SPEC_NO_DRAFT)})
    n = spec.get("n_max")
    if n is not None and not (isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 32):
        raise ApiError("bad_request", "speculative.n_max — целое 1–32", {"value": n})
    p = spec.get("p_min")
    if p is not None and not (isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1):
        raise ApiError("bad_request", "speculative.p_min — число 0–1", {"value": p})
    d = spec.get("draft")
    if d is None:
        if method in LLAMA_SPEC_DRAFT:
            raise ApiError("bad_request", f"speculative: для {method} нужен файл драфта (draft)")
    else:
        if method in LLAMA_SPEC_NO_DRAFT:
            raise ApiError("bad_request", f"для {method} драфт не нужен")
        if not isinstance(d, dict) or d.get("source_kind") not in ("local", "hf"):
            raise ApiError("bad_request", "speculative.draft.source_kind — local или hf")
        if d["source_kind"] == "local" and not str(d.get("local_path") or "").endswith(".gguf"):
            raise ApiError("bad_request", "speculative.draft.local_path — файл .gguf", {"path": d.get("local_path")})
        if d["source_kind"] == "hf":
            hf = d.get("hf") or {}
            if not str(hf.get("file") or "").endswith(".gguf"):
                raise ApiError("bad_request", "speculative.draft.hf.file — файл .gguf в репозитории")
            d["hf"] = {**hf, "mode": "file"}
        if d.get("size_bytes") is not None and not (isinstance(d["size_bytes"], int) and d["size_bytes"] >= 0):
            raise ApiError("bad_request", "speculative.draft.size_bytes — байты, целое ≥ 0")
        _validate_weights(con, d, "llama.cpp", roots)
        for k in list(d):
            if k not in ("source_kind", "local_path", "hf", "size_bytes"):
                d.pop(k)
    for k in list(spec):
        if k not in ("method", "draft", "n_max", "p_min"):
            spec.pop(k)


def llama_spec_args(spec: dict | None, draft_path: str | None) -> list[str]:
    """speculative llama.cpp → флаги llama-server."""
    if not spec or not spec.get("method"):
        return []
    a = (["-md", draft_path] if draft_path else []) + ["--spec-type", spec["method"]]
    if spec.get("n_max") is not None:
        a += ["--spec-draft-n-max", str(spec["n_max"])]
    if spec.get("p_min") is not None:
        a += ["--spec-draft-p-min", str(spec["p_min"])]
    return a


def _validate_weights(con: sqlite3.Connection, w: dict, engine: str, roots: list[str]) -> None:
    """local — путь под mount_allowed_roots; hf/url — кэш узла (settings.weights_cache_dir) под ними же.
    Нормализует w на месте: hf.revision=main, hf.mode по движку (vLLM — snapshot, llama.cpp — file)."""
    kind = w["source_kind"]
    if kind == "local":
        lp = _abs_norm(w.get("local_path") or "", "weights.local_path")
        if not _under(lp, roots):
            raise ApiError("bad_request", "weights.local_path вне settings.mount_allowed_roots",
                           {"path": lp, "allowed_roots": roots})
        return
    cache = cache_dir(con)
    if not _under(cache, roots):
        raise ApiError("unprocessable", "settings.weights_cache_dir вне mount_allowed_roots — некуда скачивать",
                       {"weights_cache_dir": cache, "allowed_roots": roots})
    if kind == "hf":
        hf = w.get("hf") or {}
        if not REPO_RE.match(hf.get("repo") or ""):
            raise ApiError("bad_request", "hf.repo — owner/name", {"repo": hf.get("repo")})
        hf["revision"] = hf.get("revision") or "main"
        if not REV_RE.match(hf["revision"]) or ".." in hf["revision"]:
            raise ApiError("bad_request", "hf.revision — ветка, тег или commit", {"revision": hf["revision"]})
        hf["mode"] = hf.get("mode") or ("file" if engine == "llama.cpp" else "snapshot")
        if hf["mode"] == "file":
            f = hf.get("file") or ""
            if not FILE_RE.match(f) or ".." in f.split("/"):
                raise ApiError("bad_request", "hf.file обязателен при mode=file", {"file": f})
        else:
            hf.pop("file", None)
        if engine == "llama.cpp" and not (hf["mode"] == "file" and hf["file"].endswith(".gguf")):
            raise ApiError("bad_request", "для llama.cpp — hf.mode=file и .gguf (первый шард)")
        token_id_by_name(con, hf.get("token_name"), endpoint())
        w["hf"] = hf
    elif kind == "url":
        u = w.get("url") or {}
        check_source_url(con, u)
        if engine == "llama.cpp" and not urllib.parse.urlparse(u["url"]).path.endswith(".gguf"):
            raise ApiError("bad_request", "для llama.cpp url — файл .gguf")


def _clip(s: str, n: int = 4000) -> str:
    """Длинная причина (traceback) — начало и конец: тип исключения обычно в последних строках."""
    return s if len(s) <= n else s[: n // 4] + "\n…\n" + s[-(n - n // 4):]


# ── статусы ──────────────────────────────────────────────────────────────
def transition(con: sqlite3.Connection, model_id: str, to: str, reason: str, **cols: Any) -> None:
    """Вызывать внутри tx(). Пишет журнал переходов (B12)."""
    r = con.execute("SELECT status FROM model WHERE id=?", (model_id,)).fetchone()
    if not r:
        return
    sets = ["status=?", "updated_at_ms=?"] + [f"{k}=?" for k in cols]
    con.execute(f"UPDATE model SET {', '.join(sets)} WHERE id=?",  # noqa: S608 — имена колонок из кода
                (to, now_ms(), *cols.values(), model_id))
    if r["status"] != to:
        con.execute("INSERT INTO model_status_event (ts_ms, model_id, from_status, to_status, reason) VALUES (?,?,?,?,?)",
                    (now_ms(), model_id, r["status"], to, _clip(reason)))


# ── размещение и fit ─────────────────────────────────────────────────────
def node_fit(con: sqlite3.Connection, node: sqlite3.Row, new_budget: int, unmanaged: int,
             exclude_model: str | None = None) -> dict:
    headroom = float(setting(con, "headroom_pct", "10") or 10)
    total = node["mem_total_bytes"] or int(setting(con, "node_ram_bytes", "0") or 0)
    capacity = int(total * (1 - headroom / 100))
    used = 0
    for m in con.execute(f"SELECT * FROM model WHERE node_id=? AND status IN {ACTIVE} AND id!=?",  # noqa: S608
                         (node["id"], exclude_model or "")):
        w = con.execute("SELECT size_bytes FROM model_weights WHERE model_id=?", (m["id"],)).fetchone()
        used += budget_bytes(con, m, w["size_bytes"] if w else None)
    ratio = (used + unmanaged + new_budget) / capacity if capacity else float("inf")
    verdict = "fit" if ratio <= 0.9 else "tight" if ratio <= 1.0 else "nofit"
    return {"node_id": node["id"], "capacity_bytes": capacity, "headroom_pct": headroom,
            "available_bytes": max(0, capacity - used - unmanaged), "reserve_bytes": used + unmanaged,
            "fit_ratio": round(ratio, 4), "verdict": verdict}


def candidate_nodes(con: sqlite3.Connection, m: sqlite3.Row, node_id: str | None) -> list[sqlite3.Row]:
    want = node_id or m["placement_node_id"]
    q = "SELECT * FROM node WHERE revoked=0 AND paired_at_ms IS NOT NULL"
    rows = con.execute(q + (" AND id=?" if want else "") + " ORDER BY name", (want,) if want else ()).fetchall()
    if want and not rows:
        raise ApiError("unprocessable", "узел размещения не найден", {"node_id": want})
    return rows


# параметры запуска, которые реплика берёт у основной модели (своё: id, имя, узел, порт, статус, перенос)
REPLICA_SHARED = ("task", "quantization", "env_key", "placement_mode", "placement_strategy", "gpu_memory_percent",
                  "max_model_len", "max_load", "timeout_idle_s", "hf_token_ref", "extra", "format", "kv_cache_bytes",
                  "kv_cache_dtype", "chat_template", "speculative", "extra_args", "mounts", "env", "n_parallel",
                  "batch_size", "n_gpu_layers", "protected", "sampling")
WEIGHTS_COLS = ("source_kind", "path", "url", "repo_id", "filename", "revision", "hf_anonymous", "sha256",
                "size_bytes", "hf_mode")


def copy_launch_config(con: sqlite3.Connection, src_id: str, dst_id: str) -> None:
    """Параметры запуска и веса основной модели → реплике. Вызывать внутри tx()."""
    src = con.execute("SELECT * FROM model WHERE id=?", (src_id,)).fetchone()
    con.execute(f"UPDATE model SET {', '.join(f'{c}=?' for c in REPLICA_SHARED)}, updated_at_ms=? WHERE id=?",  # noqa: S608
                (*(src[c] for c in REPLICA_SHARED), now_ms(), dst_id))
    w = con.execute("SELECT * FROM model_weights WHERE model_id=?", (src_id,)).fetchone()
    con.execute("DELETE FROM model_weights WHERE model_id=?", (dst_id,))
    if w:
        con.execute(f"INSERT INTO model_weights (model_id, {', '.join(WEIGHTS_COLS)})"  # noqa: S608
                    f" VALUES (?{', ?' * len(WEIGHTS_COLS)})", (dst_id, *(w[c] for c in WEIGHTS_COLS)))


def sync_replica(con: sqlite3.Connection, m: sqlite3.Row) -> sqlite3.Row:
    """Реплика перед стартом/перезапуском берёт текущие параметры основной модели."""
    if not m["replica_of"]:
        return m
    with tx(con):
        copy_launch_config(con, m["replica_of"], m["id"])
    return con.execute("SELECT * FROM model WHERE id=?", (m["id"],)).fetchone()


def env_nodes(con: sqlite3.Connection, env_key: str) -> set[str]:
    """Узлы, где окружение установлено (environment_node.status=installed)."""
    return {r[0] for r in con.execute("SELECT en.node_id FROM environment_node en JOIN environment e ON e.id=en.env_id"
                                      " WHERE e.key=? AND en.status='installed'", (env_key,))}


def node_name(con: sqlite3.Connection, node_id: str) -> str:
    r = con.execute("SELECT name FROM node WHERE id=?", (node_id,)).fetchone()
    return (r[0] if r else None) or node_id


def local_weights_on_node(con: sqlite3.Connection, model_id: str, node_id: str) -> bool | None:
    """Есть ли локальные веса модели на узле по последнему сканированию библиотеки весов.
    None — неизвестно (веса не локальные, узел не сканировали или путь вне корней сканирования)."""
    w = con.execute("SELECT * FROM model_weights WHERE model_id=?", (model_id,)).fetchone()
    if not w or w["source_kind"] != "local" or not w["path"]:
        return None
    if not con.execute("SELECT 1 FROM weights_scan WHERE node_id=?", (node_id,)).fetchone():
        return None
    p = w["path"].rstrip("/")
    rows = [r[0] for r in con.execute("SELECT path FROM weights_entry WHERE node_id=?", (node_id,))]
    if any(x == p or p.startswith(x.rstrip("/") + "/") or x.startswith(p + "/") for x in rows):
        return True
    roots = allowed_roots(con)
    return False if any(p.startswith(r.rstrip("/") + "/") for r in roots) else None


def allocate_port(con: sqlite3.Connection, node_id: str) -> int:
    # порты уникальны по кластеру, а не по узлу: при переносе модель может вернуться на узел, где её старый контейнер
    # ещё держит порт, и два «узла» стенда на одном Spark делят host network
    busy = {r[0] for r in con.execute(
        "SELECT port FROM model WHERE port IS NOT NULL AND status IN ('queued','loading','serving','needs_relocation')")}
    for p in range(PORT_MIN, PORT_MAX + 1):
        if p not in busy:
            return p
    raise ApiError("conflict", "на узле нет свободных портов 18000–18999")


# ── снапшот для агента ───────────────────────────────────────────────────
def model_spec(con: sqlite3.Connection, m: sqlite3.Row, port: int, cipher: Cipher | None = None) -> pb.ModelSpec:
    """cipher — расшифровать HF-токен модели (только в команду START по mTLS)."""
    w = con.execute("SELECT * FROM model_weights WHERE model_id=?", (m["id"],)).fetchone()
    env = con.execute("SELECT * FROM environment WHERE key=?", (m["env_key"],)).fetchone()
    image = env["image"]   # image_digest — id образа на узле (локальные сборки без RepoDigest), в ref не добавляем
    mounts = [pb.Mount(source=x["source"], target=x["target"], read_only=x.get("read_only", True))
              for x in _j(m["mounts"], [])]
    # значения по умолчанию движка (JIT-кэши и лимиты сборки ядер vLLM) — если модель не задала то же сама
    engine = engine_of(m["env_key"])
    env_vars = {**json.loads(setting(con, f"engine_default_env_{engine}", "{}") or "{}"), **_j(m["env"], {})}
    for x in json.loads(setting(con, f"engine_default_mounts_{engine}", "[]") or "[]"):
        if x["target"] not in {y.target for y in mounts}:
            mounts.append(pb.Mount(source=x["source"], target=x["target"], read_only=x.get("read_only", True)))
    spec = _j(m["speculative"])
    draft_ws = None
    if spec and isinstance(spec.get("draft"), dict):          # draft → путь на узле (--speculative-config / -md)
        d = spec.pop("draft")
        dr = draft_row(d)
        spec["model"] = weights_path(con, dr)
        hf = d.get("hf") or {}
        tid = token_id_by_name(con, hf.get("token_name"), endpoint())
        draft_ws = pb.WeightsSpec(source_kind=d["source_kind"], local_path=spec["model"],
                                  size_bytes=d.get("size_bytes") or 0, hf_repo=dr["repo_id"] or "",
                                  hf_revision=dr["revision"] if d["source_kind"] == "hf" else "",
                                  hf_mode=dr["hf_mode"] if d["source_kind"] == "hf" else "",
                                  hf_file=(dr["filename"] or "") if d["source_kind"] == "hf" else "",
                                  hf_token=token_value(con, cipher, tid, endpoint()) if cipher else "")
    spec_args: list[str] = []
    if engine == "llama.cpp" and spec:                        # llama.cpp: не --speculative-config, а флаги
        spec_args = llama_spec_args(spec, spec.get("model"))
        if spec.get("model"):
            spec["model"] = posixpath.dirname(spec["model"])  # для монтирования ниже — каталог файла драфта
    targets = {x.target for x in mounts}
    # драфт-модель speculative и веса монтируются ro по тем же путям, если пользователь не смонтировал их сам
    path = weights_path(con, w)
    weights_dir = path
    if engine_of(m["env_key"]) == "llama.cpp" or (w["source_kind"] == "hf" and w["hf_mode"] == "file") \
            or w["source_kind"] == "url":
        if engine_of(m["env_key"]) == "llama.cpp" and not (path or "").endswith(".gguf"):
            raise ApiError("unprocessable", "для llama.cpp weights.local_path — файл .gguf", {"path": path})
        weights_dir = posixpath.dirname(path)           # шарды и mmproj лежат рядом с первым файлом
    if engine == "comfyui":
        # модели ComfyUI — ro; workflows (user), входы и выходы — rw, из той же установки ComfyUI на хосте
        home = posixpath.dirname(path)
        for sub, ro in (("models", True), ("user", False), ("input", False), ("output", False)):
            tgt = f"{COMFY_HOME}/{sub}"
            if tgt not in targets:
                mounts.append(pb.Mount(source=path if sub == "models" else f"{home}/{sub}", target=tgt, read_only=ro))
                targets.add(tgt)
        weights_dir = ""
    tpl = m["chat_template"] or ""
    extra = ([spec["model"]] if spec and str(spec.get("model", "")).startswith("/") else []) + \
        ([tpl] if tpl.startswith("/") else [])           # файл шаблона из другого каталога (не из весов модели)
    # llama.cpp: файлы из аргументов движка (драфт -md, --mmproj, ...) из другого каталога — монтируем их каталог,
    # иначе внутри контейнера файла нет. Только под mount_allowed_roots (как и веса).
    roots = allowed_roots(con)
    if engine_of(m["env_key"]) == "llama.cpp":
        for a in _j(m["extra_args"], []):
            v = str(a).split("=", 1)[1] if str(a).startswith("--") and "=" in str(a) else str(a)
            q = posixpath.normpath(v) if v.startswith("/") else ""
            if q.endswith(".gguf") and any(q.startswith(r.rstrip("/") + "/") for r in roots):
                extra.append(posixpath.dirname(q))
    for p in [weights_dir] + extra:
        if p and p not in targets and not any(p.startswith(t.rstrip("/") + "/") for t in targets):
            mounts.append(pb.Mount(source=p, target=p, read_only=True))
            targets.add(p)
    return pb.ModelSpec(
        model_id=m["id"], name=m["name"], env_key=m["env_key"], image=image,
        weights=pb.WeightsSpec(source_kind=w["source_kind"], local_path=path or "", size_bytes=w["size_bytes"] or 0,
                               hf_repo=w["repo_id"] or "", hf_file=w["filename"] or "", hf_revision=w["revision"] or "",
                               hf_mode=w["hf_mode"] or "", url=w["url"] or "", sha256=w["sha256"] or "",
                               hf_token=token_value(con, cipher, m["hf_token_ref"], endpoint())
                               if cipher and w["source_kind"] == "hf" else ""),
        task=m["task"], context_length=m["max_model_len"] or 0, kv_cache_bytes=m["kv_cache_bytes"] or 0,
        n_gpu_layers=m["n_gpu_layers"] or 0,
        kv_cache_dtype=m["kv_cache_dtype"] or "", n_parallel=m["n_parallel"] or 0, batch_size=m["batch_size"] or 0,
        chat_template=m["chat_template"] or "",
        speculative_json=json.dumps(spec) if spec and engine != "llama.cpp" else "",
        extra_args=spec_args + sampling_args(engine, _j(m["sampling"]), _j(m["extra_args"], []))
        + vllm_gpu_util_args(con, m, budget_bytes(con, m, w["size_bytes"])), serving_port=port,
        budget_bytes=budget_bytes(con, m, w["size_bytes"]), start_timeout_s=start_timeout(con, m, w["size_bytes"]),
        memory_limit_bytes=memory_limit(con, m, budget_bytes(con, m, w["size_bytes"])),
        mounts=mounts, env=env_vars, draft_weights=draft_ws,
        evict_dirs=sorted({*allowed_roots(con), cache_dir(con)} - {"", "/"}),
    )


def start_timeout(con: sqlite3.Connection, m: sqlite3.Row, size_bytes: int | None) -> int:
    """Таймаут запуска: 15 мин + 1 мин на каждые 10 GiB весов (чтение с диска), первый запуск модели — ещё +15 мин
    (холодные JIT/FlashInfer-кэши: ornith на новом образе 2026-11-22 не уложился в 15 мин). Первый — нет serving
    после последнего «параметры изменены» (смена окружения/образа — тоже правка модели). Не больше 60 мин."""
    t = 900 + 60 * ((size_bytes or 0) // (10 * 2**30))
    # updated_at_ms не годится: transition() обновляет его на каждом переходе (queued/loading — прямо перед этим вызовом)
    r = con.execute("SELECT MAX(ts_ms) FROM model_status_event WHERE model_id=? AND reason='параметры изменены'",
                    (m["id"],)).fetchone()
    since = (r[0] if r else None) or 0
    if not con.execute("SELECT 1 FROM model_status_event WHERE model_id=? AND to_status='serving' AND ts_ms>? LIMIT 1",
                       (m["id"], since)).fetchone():
        t += 900
    return min(t, 3600)


def vllm_gpu_util_args(con: sqlite3.Connection, m: sqlite3.Row, budget: int) -> list[str]:
    """vLLM с явным --kv-cache-memory-bytes: --gpu-memory-utilization = доля бюджета модели (+2 GiB) от памяти узла.
    KV он не задаёт, но новые vLLM (nightly 2026-11, Inkling-2-Mini) проверяют на старте free ≥ util × total с
    дефолтом 0.92 — рядом с другой моделью старт падал. Значение пользователя в extra_args не трогаем."""
    if engine_of(m["env_key"]) != "vllm" or not m["kv_cache_bytes"] or not budget:
        return []
    if any(str(a).split("=", 1)[0] == "--gpu-memory-utilization" for a in _j(m["extra_args"], [])):
        return []
    r = con.execute("SELECT mem_total_bytes FROM node WHERE id=?", (m["node_id"],)).fetchone() if m["node_id"] else None
    total = (r[0] if r else 0) or 0
    if total <= 0:
        return []
    u = min(0.9, max(0.05, math.ceil((budget + 2 * 2**30) / total * 100) / 100))
    return ["--gpu-memory-utilization", f"{u:.2f}"]


MEMORY_LIMIT_PCT_DEFAULT = {"llama.cpp": "120", "vllm": "0"}


def memory_limit(con: sqlite3.Connection, m: sqlite3.Row, budget: int) -> int:
    """cgroup-лимит контейнера модели: бюджет × engine_memory_limit_pct_{engine}% + 2 GiB. Без лимита перерасход
    (неверный размер весов, mmap-файлы больше памяти) не убивает модель, а вешает весь узел: страницы mmap earlyoom
    считает доступными, и узел уходит в thrashing (2026-11-14, spark-2). С лимитом page cache модели тоже в её cgroup.
    Защищённые модели — без лимита; vLLM по умолчанию без лимита (его память — в KV-бюджете)."""
    engine = engine_of(m["env_key"])
    pct = float(setting(con, f"engine_memory_limit_pct_{engine}", MEMORY_LIMIT_PCT_DEFAULT.get(engine, "0")) or 0)
    if m["protected"] or pct <= 0 or budget <= 0:
        return 0
    return int(budget * pct / 100) + (2 << 30)


def reasoning_kwargs(level: str | None) -> dict | None:
    """Уровень рассуждений → chat_template_kwargs. Шаблоны Qwen3-типа знают enable_thinking, шаблоны с уровнями —
    reasoning_effort; шлём оба, лишнее шаблон игнорирует."""
    if not level:
        return None
    if level in ("off", "none"):
        return {"enable_thinking": False, "reasoning_effort": "none"}
    if level == "on":
        return {"enable_thinking": True}
    return {"enable_thinking": True, "reasoning_effort": level}


_LLAMA_SAMPLING = {"temperature": "--temp", "top_p": "--top-p", "top_k": "--top-k", "min_p": "--min-p",
                   "repetition_penalty": "--repeat-penalty", "max_tokens": "--n-predict"}
_LLAMA_SAMPLING_ALL = set(_LLAMA_SAMPLING.values()) | {"-n", "--chat-template-kwargs"}


def sampling_args(engine: str, sampling: dict | None, extra_args: list[str]) -> list[str]:
    """extra_args + флаги параметров генерации по умолчанию. Если sampling задан, его флаги заменяют такие же,
    вписанные руками в extra_args (vLLM --override-generation-config / --default-chat-template-kwargs)."""
    sp = {k: v for k, v in (sampling or {}).items() if v is not None}
    if not sp:
        return extra_args
    if engine == "llama.cpp":
        own = _LLAMA_SAMPLING_ALL
    else:
        own = {"--override-generation-config", "--default-chat-template-kwargs"}
    out, skip = [], False
    for a in extra_args:                                  # убрать «ручные» флаги, которые sampling перекрывает
        if skip:
            skip = False
            continue
        if a in own:
            skip = True
            continue
        if a.split("=", 1)[0] in own:
            continue
        out.append(a)
    kw = reasoning_kwargs(sp.pop("reasoning", None))
    if engine == "llama.cpp":
        for k, flag in _LLAMA_SAMPLING.items():
            if k in sp:
                out += [flag, str(sp[k])]
        if kw:
            out += ["--chat-template-kwargs", json.dumps(kw)]
        return out
    gen = {("max_new_tokens" if k == "max_tokens" else k): v for k, v in sp.items()}
    if gen:
        out += ["--override-generation-config", json.dumps(gen)]
    if kw:
        out += ["--default-chat-template-kwargs", json.dumps(kw)]
    return out


def new_id() -> str:
    return str(uuid.uuid4())
