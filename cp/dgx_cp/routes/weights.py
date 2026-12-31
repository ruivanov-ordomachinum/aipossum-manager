"""/weights — библиотека весов: что лежит на узлах (каталоги моделей, GGUF, кэш HF/URL), кто это использует,
скачать заранее, удалить неиспользуемое. Опись делает агент (WEIGHTS_SCAN) и присылает после каждой операции."""

from __future__ import annotations

import json
import posixpath
import re
import sqlite3
import urllib.parse
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from ..auth import Principal, require
from ..commands import submit_and_flush
from ..db import tx
from ..errors import ApiError
from ..hf import (
    FILE_RE,
    REPO_RE,
    REV_RE,
    cache_dir,
    check_source_url,
    comfy_dir,
    endpoint,
    token_id_by_name,
    weights_path,
)
from ..models import _j, _validate_weights, allowed_roots, draft_of, draft_row
from ._common import db
from .operations import get_op, op_out

router = APIRouter(prefix="/weights", tags=["weights"])


def model_refs(con: sqlite3.Connection) -> list[tuple[str, dict, bool]]:
    """→ (путь на узле, {id, name, role}, путь — сами веса/драфт). Веса и драфт «используют» и каталог, в котором
    лежат (файл GGUF внутри каталога кэша), и записи внутри своего каталога; шаблон и mounts — только свою запись."""
    out: list[tuple[str, dict, bool]] = []
    for m in con.execute("SELECT * FROM model").fetchall():
        ref = lambda role, m=m: {"id": m["id"], "name": m["name"], "role": role}  # noqa: E731
        w = con.execute("SELECT * FROM model_weights WHERE model_id=?", (m["id"],)).fetchone()
        if w and (p := weights_path(con, w)):
            out.append((p, ref("веса"), True))
        d = draft_of(m)
        spec = _j(m["speculative"]) or {}
        if d:
            out.append((weights_path(con, draft_row(d)), ref("драфт"), True))
        elif isinstance(spec.get("model"), str) and spec["model"].startswith("/"):
            out.append((spec["model"], ref("драфт"), True))
        if (m["chat_template"] or "").startswith("/"):
            out.append((m["chat_template"], ref("шаблон"), False))
        for mt in _j(m["mounts"], []):
            out.append((mt["source"], ref("монтирование"), False))
    return out


def used_by(path: str, refs: list[tuple[str, dict, bool]]) -> list[dict]:
    seen, out = set(), []
    for p, r, own in refs:
        if p == path or p.startswith(path.rstrip("/") + "/") or (own and path.startswith(p.rstrip("/") + "/")):
            key = (r["id"], r["role"])
            if key not in seen:
                seen.add(key)
                out.append(r)
    return out


def _online(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return con.execute("SELECT id, name FROM node WHERE status='online' AND revoked=0 ORDER BY name").fetchall()


@router.get("")
def library(request: Request, _: Principal = require("viewer")) -> dict:
    con = db(request)
    refs = model_refs(con)
    names = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM node")}
    entries = []
    for e in con.execute("SELECT * FROM weights_entry ORDER BY path, node_id").fetchall():
        x: dict[str, Any] = {k: e[k] for k in ("node_id", "path", "kind", "format", "size_bytes", "mtime_ms",
                                               "repo", "revision") if e[k] is not None}
        x["complete"] = bool(e["complete"])
        x["node_name"] = names.get(e["node_id"], e["node_id"])
        x["used_by"] = used_by(e["path"], refs)
        if e["kind"] == "comfy":
            x["category"] = e["category"]
        entries.append(x)
    ops = [op_out(r) for r in con.execute(
        "SELECT * FROM operation WHERE kind LIKE 'weights_%' AND (status IN ('queued','running')"
        " OR finished_at_ms > (strftime('%s','now') - 600) * 1000) ORDER BY created_at_ms DESC LIMIT 20")]
    scans = [{"node_id": r["node_id"], "node_name": names.get(r["node_id"], r["node_id"]),
              "scanned_at_ms": r["scanned_at_ms"], "truncated": bool(r["truncated"])}
             for r in con.execute("SELECT * FROM weights_scan ORDER BY node_id")]
    # GGUF-файлы, скачанные с HF в кэш: в сканировании они внутри записи-каталога hub, а форме модели нужен путь
    # к файлу (первому шарду) — берём из выполненных загрузок, если каталог hub ещё на узле
    hub = {(e["node_id"], e["path"]) for e in entries if e["kind"] == "hf"}
    gguf, seen = [], set()
    # снимок всего репозитория: файлы GGUF внутри каталога hub перечисляет сканирование узла
    for e in con.execute("SELECT node_id, path, repo, gguf_files FROM weights_entry WHERE kind='hf' AND complete=1"
                         " AND gguf_files IS NOT NULL ORDER BY path, node_id").fetchall():
        for p in _j(e["gguf_files"], []):
            if (e["node_id"], p) not in seen:
                seen.add((e["node_id"], p))
                gguf.append({"node_id": e["node_id"], "node_name": names.get(e["node_id"], e["node_id"]), "path": p,
                             "repo": e["repo"], "size_bytes": 0})
    for r in con.execute("SELECT json_extract(payload,'$.node_id') node_id, json_extract(payload,'$.fetch.path') path,"
                         " json_extract(payload,'$.fetch.repo') repo, json_extract(payload,'$.fetch.size_bytes') size"
                         " FROM operation WHERE kind='weights_fetch' AND status='succeeded'"
                         " AND json_extract(payload,'$.fetch.path') LIKE '%.gguf' ORDER BY created_at_ms DESC"):
        if (r["node_id"], r["path"]) in seen or not any(n == r["node_id"] and r["path"].startswith(d + "/")
                                                        for n, d in hub):
            continue
        seen.add((r["node_id"], r["path"]))
        gguf.append({"node_id": r["node_id"], "node_name": names.get(r["node_id"], r["node_id"]), "path": r["path"],
                     "repo": r["repo"], "size_bytes": r["size"] or 0})
    return {"roots": allowed_roots(con), "cache_dir": cache_dir(con), "scans": scans, "entries": entries,
            "operations": ops, "gguf_files": gguf, "comfy": comfy_view(con, entries, names)}


# ── ComfyUI ──────────────────────────────────────────────────────────────
COMFY_EXT = (".safetensors", ".sft", ".ckpt", ".pt", ".pt2", ".pth", ".bin", ".gguf", ".onnx")   # = агент IsComfyModel
CATEGORY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.()+,=-]{0,199}$")


def _rel(entry_path: str, base: str, category: str) -> str:
    """Имя модели так, как его видит ComfyUI: путь внутри папки категории (подпапки через /)."""
    return posixpath.relpath(entry_path, posixpath.join(base, category))


def comfy_view(con: sqlite3.Connection, entries: list[dict], names: dict) -> dict:
    """Модели ComfyUI: где каждый файл используется workflows его узла; чего workflows не хватает на узле."""
    base = comfy_dir(con)
    have: dict[str, dict[str, set[str]]] = {}          # узел → категория → имена
    for e in entries:
        if e["kind"] == "comfy" and base:
            have.setdefault(e["node_id"], {}).setdefault(e.get("category") or "", set()).add(
                _rel(e["path"], base, e.get("category") or ""))
    wf_by_node: dict[str, list[dict]] = {}
    for r in con.execute("SELECT node_id, comfy_workflows FROM weights_scan WHERE comfy_workflows IS NOT NULL"):
        wf_by_node[r["node_id"]] = _j(r["comfy_workflows"], [])
    for e in entries:                                    # used_in: workflows узла, где встречается этот файл
        if e["kind"] == "comfy" and base:
            rel = _rel(e["path"], base, e.get("category") or "")
            e["used_in"] = sorted({w["name"] for w in wf_by_node.get(e["node_id"], [])
                                   if rel in w.get("uses", []) or posixpath.basename(rel) in w.get("uses", [])})
    workflows = []
    for node_id, wfs in sorted(wf_by_node.items()):
        mine = have.get(node_id, {})
        every = {n for c in mine.values() for n in c} | {posixpath.basename(n) for c in mine.values() for n in c}
        for w in wfs:
            declared = {m["name"] for m in w.get("models", [])}
            missing = [m for m in w.get("models", []) if m["name"] not in mine.get(m.get("directory") or "", set())]
            unknown = sorted(u for u in w.get("uses", []) if u not in every and u not in declared)
            workflows.append({"node_id": node_id, "node_name": names.get(node_id, node_id), "name": w["name"],
                              "uses": w.get("uses", []), "missing": missing, "unknown": unknown})
    return {"models_dir": base, "workflows": workflows}


class ComfySettings(BaseModel):
    models_dir: str = Field(max_length=512)


@router.put("/comfy")
def set_comfy(body: ComfySettings, request: Request, _: Principal = require("admin")) -> dict:
    """Каталог моделей ComfyUI на узлах (одинаковый путь на всех; пусто — выключить) и сразу опись узлов."""
    con = db(request)
    d = body.models_dir.strip()
    if d:
        n = posixpath.normpath(d)
        if not d.startswith("/") or n != d.rstrip("/") or n.count("/") < 2 or "\n" in d:
            raise ApiError("bad_request", "models_dir — абсолютный нормализованный путь не выше 2-го уровня "
                           "(например /home/user/comfiUI/ComfyUI/models)", {"models_dir": d[:200]})
        d = n
    with tx(con):
        con.execute("INSERT INTO settings (key, value) VALUES ('comfyui_models_dir', ?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (d,))
    running = {json.loads(r["payload"]).get("node_id") for r in con.execute(
        "SELECT payload FROM operation WHERE kind='weights_scan' AND status IN ('queued','running')")}
    ops = [submit_and_flush(request.app.state.dispatcher, "weights_scan", n["id"], {})
           for n in _online(con) if n["id"] not in running]
    return {"models_dir": d, "operation_ids": ops}


def _comfy_fetch_path(con: sqlite3.Connection, body: FetchRequest) -> str:
    base = comfy_dir(con)
    if not base:
        raise ApiError("unprocessable", "каталог моделей ComfyUI не задан — укажите его на странице «Веса»")
    cat = body.comfy.category if body.comfy else ""
    if not CATEGORY_RE.match(cat or ""):
        raise ApiError("bad_request", "comfy.category — папка ComfyUI (checkpoints, loras, vae…)", {"category": cat})
    if body.source_kind == "hf":
        src = posixpath.basename((body.hf or {}).get("file") or "")
    else:
        src = posixpath.basename(urllib.parse.unquote(urllib.parse.urlparse((body.url or {}).get("url") or "").path))
    name = (body.comfy.filename if body.comfy and body.comfy.filename else src).strip()
    if not NAME_RE.match(name) or not name.lower().endswith(COMFY_EXT):
        raise ApiError("bad_request", "имя файла модели — с расширением " + ", ".join(COMFY_EXT) +
                       " (для ссылок без имени файла, например Civitai, укажите comfy.filename)", {"filename": name})
    return posixpath.join(base, cat, name)


def _validate_comfy_source(con: sqlite3.Connection, body: FetchRequest) -> None:
    if body.source_kind == "hf":
        hf = body.hf or {}
        if not REPO_RE.match(hf.get("repo") or ""):
            raise ApiError("bad_request", "hf.repo — owner/name", {"repo": hf.get("repo")})
        hf["revision"] = hf.get("revision") or "main"
        if not REV_RE.match(hf["revision"]) or ".." in hf["revision"]:
            raise ApiError("bad_request", "hf.revision — ветка, тег или commit", {"revision": hf["revision"]})
        f = hf.get("file") or ""
        if not FILE_RE.match(f) or ".." in f.split("/"):
            raise ApiError("bad_request", "hf.file — путь файла в репозитории", {"file": f})
        hf["mode"] = "file"
        token_id_by_name(con, hf.get("token_name"), endpoint())
        body.hf = hf
        return
    check_source_url(con, body.url or {})


class ScanRequest(BaseModel):
    node_id: str | None = None


@router.post("/scan", status_code=202)
def scan(request: Request, body: ScanRequest | None = None, _: Principal = require("operator")) -> dict:
    con = db(request)
    nodes = [n["id"] for n in _online(con) if not body or not body.node_id or n["id"] == body.node_id]
    if not nodes:
        raise ApiError("conflict", "нет узлов онлайн" + (f" ({body.node_id})" if body and body.node_id else ""))
    running = {json.loads(r["payload"]).get("node_id") for r in con.execute(
        "SELECT payload FROM operation WHERE kind='weights_scan' AND status IN ('queued','running')")}
    ops = [submit_and_flush(request.app.state.dispatcher, "weights_scan", n, {}) for n in nodes if n not in running]
    return {"operation_ids": ops}


class ComfyTarget(BaseModel):
    category: str = Field(max_length=64)
    filename: str | None = Field(default=None, max_length=200)


class FetchRequest(BaseModel):
    node_id: str | None = None
    source_kind: Literal["hf", "url"]
    hf: dict[str, Any] | None = None
    url: dict[str, Any] | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    comfy: ComfyTarget | None = None            # модель ComfyUI: в <comfyui_models_dir>/<category>/<файл>


@router.post("/fetch", status_code=202)
def fetch(body: FetchRequest, request: Request, _: Principal = require("operator")) -> dict:
    """Скачать заранее в кэш узла (тот же путь, что у модели с таким источником) — при запуске модели не ждать."""
    con = db(request)
    if body.comfy:
        _validate_comfy_source(con, body)
        path = _comfy_fetch_path(con, body)
        w = body.model_dump(exclude_none=True, exclude={"node_id", "comfy"})
    else:
        w = body.model_dump(exclude_none=True, exclude={"node_id", "comfy"})
        if w["source_kind"] == "hf":
            w.setdefault("hf", {})
        _validate_weights(con, w, "vllm", allowed_roots(con))
    hf, url = w.get("hf") or {}, w.get("url") or {}
    if not body.comfy:
        row = {"source_kind": w["source_kind"], "repo_id": hf.get("repo"), "revision": hf.get("revision"),
               "hf_mode": hf.get("mode"), "filename": hf.get("file"), "url": url.get("url")}
        path = weights_path(con, row)
    online = [n["id"] for n in _online(con)]
    node = body.node_id or (online[0] if online else None)
    if node not in online:
        raise ApiError("conflict", "узел не онлайн", {"node_id": node})
    if con.execute("SELECT 1 FROM operation WHERE kind='weights_fetch' AND status IN ('queued','running')"
                   " AND json_extract(payload,'$.fetch.path')=?", (path,)).fetchone():
        raise ApiError("conflict", "эти веса уже скачиваются", {"path": path})
    f = {"source_kind": w["source_kind"], "path": path, "repo": hf.get("repo", ""), "revision": hf.get("revision", ""),
         "mode": hf.get("mode", ""), "file": hf.get("file", ""), "token_name": hf.get("token_name") or url.get("token_name"),
         "url": url.get("url", ""), "sha256": url.get("sha256", ""), "size_bytes": w.get("size_bytes") or 0}
    return get_op(con, submit_and_flush(request.app.state.dispatcher, "weights_fetch", node, {"fetch": f}))


@router.delete("", status_code=202)
def delete(request: Request, node_id: str = Query(max_length=64), path: str = Query(max_length=1024),
           _: Principal = require("admin")) -> dict:
    """Удалить запись библиотеки с диска узла. Только то, что есть в последней описи узла и не используется
    ни одной моделью (любой статус, включая веса, драфт speculative, шаблон и mounts) — иначе 409."""
    con = db(request)
    e = con.execute("SELECT kind FROM weights_entry WHERE node_id=? AND path=?", (node_id, path)).fetchone()
    if not e:
        raise ApiError("not_found", "такой записи нет в описи узла — обновите библиотеку")
    # файлы ComfyUI: workflows — не блокировка (UI спрашивает подтверждение со списком), модели их не используют
    used = [] if e["kind"] == "comfy" else used_by(path, model_refs(con))
    if used:
        raise ApiError("conflict", "веса используются моделями — сначала удалите модели или смените им веса",
                       {"models": sorted({u["name"] for u in used})})
    if node_id not in [n["id"] for n in _online(con)]:
        raise ApiError("conflict", "узел не онлайн", {"node_id": node_id})
    return get_op(con, submit_and_flush(request.app.state.dispatcher, "weights_delete", node_id, {"path": path}))
