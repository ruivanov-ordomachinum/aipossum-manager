"""/models — CRUD, fit, start/stop, журнал переходов (B12/B13, ADR-001 §6)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import logjson, websearch
from ..auth import Principal, require
from ..commands import submit_and_flush
from ..db import now_ms, tx
from ..errors import ApiError
from ..gateway import env_value
from ..hf import endpoint, token_id_by_name
from ..history import MODEL_INTS, latency, model_queries, range_buckets
from ..metrics import query_model
from ..models import (
    ACTIVE,
    budget_bytes,
    candidate_nodes,
    compat_problems,
    copy_launch_config,
    env_nodes,
    get_model,
    local_weights_on_node,
    model_out,
    new_id,
    node_fit,
    node_name,
    pending_stop,
    reasoning_kwargs,
    sync_replica,
    transition,
    validate,
)
from ..models import allocate_port as _alloc
from ..nodeaddr import engine_base
from ._common import compact
from .nodes import prometheus
from .operations import get_op, insert_op

router = APIRouter(prefix="/models", tags=["models"])
Task = Literal["chat_completions", "completions", "embeddings"]


class HF(BaseModel):
    repo: str
    file: str | None = None
    revision: str | None = None
    token_name: str | None = None
    mode: Literal["file", "snapshot"] | None = None


class Weights(BaseModel):
    source_kind: Literal["local", "hf", "url"]
    local_path: str | None = Field(default=None, max_length=1024)
    hf: HF | None = None
    url: dict[str, Any] | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Mount(BaseModel):
    source: str = Field(max_length=1024)
    target: str = Field(max_length=1024)
    read_only: bool = True


class Sampling(BaseModel):
    """Параметры генерации по умолчанию (клиент, приславший свой параметр, побеждает)."""
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    top_k: int | None = Field(default=None, ge=-1, le=1000)
    min_p: float | None = Field(default=None, ge=0, le=1)
    repetition_penalty: float | None = Field(default=None, gt=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    reasoning: Literal["off", "on", "none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None


class _Common(BaseModel):
    display_name: str | None = Field(default=None, max_length=256)
    quant: str | None = Field(default=None, max_length=64)
    context_length: int | None = Field(default=None, ge=1)
    n_gpu_layers: int | None = Field(default=None, ge=0)
    n_parallel: int | None = Field(default=None, ge=1)
    batch_size: int | None = Field(default=None, ge=1)
    format: Literal["safetensors", "gguf"] | None = None
    kv_cache_bytes: int | None = Field(default=None, ge=0)
    kv_cache_dtype: str | None = Field(default=None, max_length=32)
    chat_template: str | None = Field(default=None, max_length=1024)
    speculative: dict[str, Any] | None = None
    sampling: Sampling | None = None
    extra_args: list[str] | None = Field(default=None, max_length=64)
    mounts: list[Mount] | None = Field(default=None, max_length=16)
    env: dict[str, str] | None = None
    placement_node_id: str | None = None
    relocation_policy: Literal["migrate", "stop"] | None = None
    protected: bool | None = None
    aliases: list[str] | None = Field(default=None, max_length=16)


class ModelCreate(_Common):
    name: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    weights: Weights
    task: Task
    engine: str = Field(max_length=64)
    auto_start: bool = False


class ModelUpdate(_Common):
    weights: Weights | None = None
    engine: str | None = Field(default=None, max_length=64)


class StartRequest(BaseModel):
    node_id: str | None = None


def _check_env(env: dict[str, str] | None) -> None:
    import re
    for k in env or {}:
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", k):
            raise ApiError("bad_request", "имя переменной env: [A-Z_][A-Z0-9_]*", {"name": k})


_COLS = {"display_name": "display_name", "quant": "quantization", "context_length": "max_model_len",
         "n_gpu_layers": "n_gpu_layers", "n_parallel": "n_parallel", "batch_size": "batch_size", "format": "format",
         "kv_cache_bytes": "kv_cache_bytes", "kv_cache_dtype": "kv_cache_dtype", "chat_template": "chat_template",
         "placement_node_id": "placement_node_id", "relocation_policy": "relocation_policy", "engine": "env_key",
         "protected": "protected"}
_JSON = {"speculative": "speculative", "sampling": "sampling", "extra_args": "extra_args", "mounts": "mounts", "env": "env",
         "aliases": "aliases"}


def _row_values(f: dict) -> dict:
    vals = {_COLS[k]: v for k, v in f.items() if k in _COLS}
    vals.update({_JSON[k]: json.dumps(v, ensure_ascii=False) for k, v in f.items() if k in _JSON})
    return vals


def _write_weights(con: sqlite3.Connection, model_id: str, w: dict) -> None:
    hf, url = w.get("hf") or {}, w.get("url") or {}
    con.execute("DELETE FROM model_weights WHERE model_id=?", (model_id,))
    con.execute(
        "INSERT INTO model_weights (model_id, source_kind, path, url, repo_id, filename, revision, hf_mode, sha256,"
        " size_bytes, hf_anonymous) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (model_id, w["source_kind"], w.get("local_path") if w["source_kind"] == "local" else None, url.get("url"),
         hf.get("repo"), hf.get("file"), hf.get("revision"), hf.get("mode"), w.get("sha256") or url.get("sha256"),
         w.get("size_bytes") or url.get("expected_size_bytes"), int(not hf.get("token_name")) if hf else None))
    con.execute("UPDATE model SET hf_token_ref=? WHERE id=?", (token_id_by_name(con, hf.get("token_name"), endpoint()), model_id))


@router.get("")
def list_models(request: Request, _: Principal = require("viewer")) -> list[dict]:
    con = request.app.state.db
    return [model_out(con, r) for r in con.execute("SELECT * FROM model ORDER BY name").fetchall()]


@router.post("", status_code=201)
def create_model(body: ModelCreate, request: Request, _: Principal = require("operator")) -> dict:
    con = request.app.state.db
    f = body.model_dump(exclude_none=True, exclude={"auto_start"})
    _check_env(body.env)
    validate(con, f)
    mid, now = new_id(), now_ms()
    vals = _row_values(f)
    cols = ["id", "name", "task", "status", "created_at_ms", "updated_at_ms", *vals]
    try:
        with tx(con):
            con.execute(f"INSERT INTO model ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",  # noqa: S608
                        (mid, body.name, body.task, "validated", now, now, *vals.values()))
            _write_weights(con, mid, f["weights"])
            con.execute("INSERT INTO model_status_event (ts_ms, model_id, from_status, to_status, reason)"
                        " VALUES (?,?,?,?,?)", (now, mid, "draft", "validated", "создана, проверки пройдены"))
    except sqlite3.IntegrityError as e:
        raise ApiError("conflict", "модель с таким именем уже существует", {"name": body.name}) from e
    if body.auto_start:
        start_model(request.app.state, get_model(con, mid), None)
    return model_out(con, get_model(con, mid))


@router.get("/{model_id}")
def get_one(model_id: str, request: Request, _: Principal = require("viewer")) -> dict:
    con = request.app.state.db
    return model_out(con, get_model(con, model_id))


@router.get("/{model_id}/metrics")
def get_metrics(model_id: str, request: Request, _: Principal = require("viewer")) -> dict:
    """ModelMetrics из recording rules dgx_model_* (Prometheus). Не serving → 409 (RT-10a)."""
    con = request.app.state.db
    m = get_model(con, model_id)
    if m["status"] != "serving":
        raise ApiError("conflict", "модель не обслуживает запросы", {"status": m["status"]})
    url = request.app.state.settings.prometheus_url
    if not url:
        raise ApiError("unavailable", "Prometheus не настроен (DGX_PROMETHEUS_URL)")
    try:
        vals = query_model(url, m["id"])
    except (OSError, ValueError, KeyError) as e:
        raise ApiError("unavailable", "Prometheus недоступен", {"error": str(e)[:200]}) from e
    out = {"model_id": m["id"], "ts_ms": now_ms(), "status": m["status"], **vals}
    last = con.execute("SELECT ts_ms FROM model_status_event WHERE model_id=? AND to_status='serving'"
                       " ORDER BY ts_ms DESC LIMIT 1", (m["id"],)).fetchone()
    if last:
        out["uptime_ms"] = now_ms() - last["ts_ms"]
    return out


@router.patch("/{model_id}")
def update_model(model_id: str, body: ModelUpdate, request: Request, _: Principal = require("operator")) -> dict:
    con = request.app.state.db
    m = get_model(con, model_id)
    f = body.model_dump(exclude_unset=True)
    if m["replica_of"] and set(f) - {"display_name"}:
        parent = get_model(con, m["replica_of"])
        raise ApiError("conflict", f"реплика повторяет параметры модели {parent['name']} — меняйте их там,"
                       " реплика возьмёт их при следующем запуске", {"replica_of": parent["id"]})
    # не влияют на запуск — меняются и у работающей модели (aliases — только имена в шлюзе)
    live = set(f) <= {"protected", "display_name", "aliases"}
    if m["status"] in ACTIVE and not live:
        raise ApiError("conflict", "модель запущена — сначала остановите", {"status": m["status"]})
    _check_env(body.env)
    checked = {k: v for k, v in f.items() if v is not None}
    validate(con, checked, m["env_key"])
    if "weights" in checked:                  # validate нормализует веса (ComfyUI: путь — каталог моделей)
        f["weights"] = checked["weights"]
    if f.get("aliases"):
        from .gateway import taken_names
        clash = set(f["aliases"]) & taken_names(con, m["id"])
        if clash:
            raise ApiError("conflict", "псевдоним уже занят в шлюзе другой моделью", {"names": sorted(clash)})
    vals = _row_values(f)
    with tx(con):
        if vals:
            con.execute(f"UPDATE model SET {', '.join(f'{c}=?' for c in vals)}, updated_at_ms=? WHERE id=?",  # noqa: S608
                        (*vals.values(), now_ms(), m["id"]))
        if f.get("weights"):
            _write_weights(con, m["id"], f["weights"])
        if m["status"] in ("draft", "error", "stopped") and not live:
            transition(con, m["id"], "validated", "параметры изменены", error_message=None)
    return model_out(con, get_model(con, m["id"]))


@router.delete("/{model_id}", status_code=202)
def delete_model(model_id: str, request: Request, _: Principal = require("operator")) -> dict:
    con = request.app.state.db
    m = get_model(con, model_id)
    if m["status"] in ACTIVE:
        raise ApiError("conflict", "модель запущена — сначала остановите", {"status": m["status"]})
    reps = [r[0] for r in con.execute("SELECT name FROM model WHERE replica_of=? ORDER BY name", (m["id"],))]
    if reps:
        raise ApiError("conflict", "у модели есть реплики — сначала удалите их", {"replicas": reps})
    pub = [r["name"] for r in con.execute("SELECT name FROM gateway_model WHERE model_id=? AND published=1", (m["id"],))]
    if pub:
        raise ApiError("conflict", "модель опубликована в шлюзе — сначала снимите публикацию", {"gateway": pub})
    with tx(con):
        # журнал запросов и снятые публикации уходят вместе с моделью, у алертов остаётся событие без ссылки
        # (иначе FOREIGN KEY: модель с историей запросов не удалялась — 500, 2026-11-13)
        for t in ("model_weights", "model_node", "model_status_event", "model_request", "gateway_model"):
            con.execute(f"DELETE FROM {t} WHERE model_id=?", (m["id"],))  # noqa: S608
        con.execute("UPDATE alert_event SET model_id=NULL WHERE model_id=?", (m["id"],))
        con.execute("DELETE FROM model WHERE id=?", (m["id"],))
        oid = insert_op(con, "stop", {"model_id": m["id"], "delete": True}, status="succeeded")
    return get_op(con, oid)


@router.get("/{model_id}/transitions")
def transitions(model_id: str, request: Request, limit: int = Query(50, ge=1, le=1000),
                _: Principal = require("viewer")) -> list[dict]:
    con = request.app.state.db
    m = get_model(con, model_id)
    rows = con.execute("SELECT * FROM model_status_event WHERE model_id=? ORDER BY ts_ms DESC, rowid DESC LIMIT ?",
                       (m["id"], limit)).fetchall()
    return [dict(r) for r in rows]


@router.get("/{model_id}/latency")
def model_latency(model_id: str, request: Request, window_s: int = Query(900, ge=60, le=7 * 86400),
                  _: Principal = require("viewer")) -> dict:
    """Гистограммы задержек vLLM за окно (TTFT, TPOT, очередь, полное время) с p50/p95 и числом запросов."""
    con = request.app.state.db
    m = get_model(con, model_id)
    return latency(prometheus(request), m["id"], window_s)


@router.get("/{model_id}/history")
def model_history(model_id: str, request: Request, from_ms: int = Query(alias="from"),
                  to_ms: int | None = Query(None, alias="to"), step_seconds: int = Query(60, ge=10),
                  _: Principal = require("viewer")) -> list[dict]:
    """История runtime-метрик модели (dgx_model_*) для графиков карточки."""
    m = get_model(request.app.state.db, model_id)
    url = request.app.state.settings.prometheus_url
    if not url:
        raise ApiError("unavailable", "Prometheus не настроен (DGX_PROMETHEUS_URL)")
    return range_buckets(url, model_queries(m["id"]), from_ms, to_ms or now_ms(), step_seconds, MODEL_INTS)


@router.get("/{model_id}/requests")
def requests_log(model_id: str, request: Request, from_ms: int | None = Query(None, alias="from"),
                 to_ms: int | None = Query(None, alias="to"), status: Literal["ok", "abort"] | None = None,
                 limit: int = Query(50, ge=1, le=500), _: Principal = require("viewer")) -> list[dict]:
    """Журнал запросов через шлюз (B15), новые первыми; from по умолчанию — 7 дней (весь журнал)."""
    con = request.app.state.db
    m = get_model(con, model_id)
    to_ms = to_ms or now_ms()
    from_ms = from_ms if from_ms is not None else to_ms - 7 * 24 * 3600 * 1000
    if from_ms > to_ms:
        raise ApiError("bad_request", "from позже to")
    sql = ("SELECT ts_ms, request_id, model_id, tokens_in, tokens_out, ttft_ms, latency_ms, status, team, client_ip,"
           " error, COALESCE(key_alias, substr(key_hash, 1, 12)) key FROM model_request"
           " WHERE model_id=? AND ts_ms BETWEEN ? AND ?")
    args: list = [m["id"], from_ms, to_ms]
    if status:
        sql += " AND status=?"
        args.append(status)
    rows = con.execute(sql + " ORDER BY ts_ms DESC LIMIT ?", (*args, limit))
    return [compact(dict(r)) for r in rows]


def _unmanaged(st, node_id: str) -> int:
    t = st.hub.telemetry.get(node_id)
    return t.mem_used_unmanaged if t else 0


def _fit(st, m: sqlite3.Row, node_id: str | None) -> dict:
    con = st.db
    w = con.execute("SELECT size_bytes FROM model_weights WHERE model_id=?", (m["id"],)).fetchone()
    est = budget_bytes(con, m, w["size_bytes"] if w else None)
    nodes = [node_fit(con, n, est, _unmanaged(st, n["id"]), m["id"]) for n in candidate_nodes(con, m, node_id)]
    if not nodes:
        raise ApiError("unprocessable", "нет сопряжённых узлов")
    best = min(nodes, key=lambda x: x["fit_ratio"])
    return {"model_id": m["id"], "estimated_bytes": est, **{k: best[k] for k in (
        "available_bytes", "capacity_bytes", "headroom_pct", "reserve_bytes", "fit_ratio", "verdict")},
        "nodes": [{k: n[k] for k in ("node_id", "available_bytes", "fit_ratio", "verdict")} for n in nodes],
        "_node": best["node_id"]}


@router.get("/{model_id}/logs")
def logs(model_id: str, request: Request, tail: int = Query(500, ge=10, le=5000),
         _: Principal = require("operator")) -> dict:
    """Хвост лога контейнера модели с узла и фактическая команда запуска (агент: docker logs / inspect).
    Узел — текущий модели, иначе узел последнего запуска (контейнер упавшей модели остаётся там до нового старта)."""
    st = request.app.state
    con = st.db
    m = get_model(con, model_id)
    node = m["node_id"]
    if not node:
        r = con.execute("SELECT json_extract(payload,'$.node_id') FROM operation WHERE kind='start'"
                        " AND json_extract(payload,'$.model_id')=? ORDER BY created_at_ms DESC LIMIT 1", (m["id"],)).fetchone()
        node = r[0] if r else None
    if not node:
        raise ApiError("not_found", "модель ещё не запускалась — логов нет")
    if not con.execute("SELECT 1 FROM node WHERE id=? AND status='online' AND revoked=0", (node,)).fetchone():
        raise ApiError("conflict", "узел модели не онлайн", {"node_id": node})
    oid = submit_and_flush(st.dispatcher, "logs", node, {"model_id": m["id"], "tail": tail})
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        r = con.execute("SELECT status, result, error FROM operation WHERE id=?", (oid,)).fetchone()
        if r["result"]:
            return {"node_id": node, "ts_ms": now_ms(), **json.loads(r["result"])}
        if r["status"] == "failed":
            raise ApiError("unprocessable", r["error"] or "агент не отдал лог")
        time.sleep(0.2)
    raise ApiError("unavailable", "агент не ответил за 10 с")


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(max_length=200_000)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=200)
    max_tokens: int = Field(1024, ge=1, le=32768)
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, gt=0, le=1)
    top_k: int | None = Field(None, ge=-1, le=1000)
    # Уходит в chat_template_kwargs — понимает ли модель, решает её шаблон: шаблоны Qwen3-типа знают enable_thinking
    # (вкл/выкл), шаблоны с уровнями — reasoning_effort (ornith-gate: none…max). Шлём оба — лишнее шаблон игнорирует.
    reasoning: Literal["off", "on", "none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    via: Literal["engine", "gateway"] = "engine"
    web_search: bool = False


MAX_TOOL_ROUNDS = 6
FINAL_ROUND_NUDGE = ("Лимит поиска исчерпан. Ответь сейчас по уже найденным результатам, без новых вызовов"
                     " инструментов. / Search limit reached: answer now from the results above, no more tool calls.")


def _sse(obj: dict) -> bytes:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode()


@router.post("/{model_id}/chat")
def chat(model_id: str, body: ChatRequest, request: Request, p: Principal = require("operator")) -> StreamingResponse:
    """Тестовый чат в UI, ответ — поток SSE как есть (OpenAI chat.completions, stream).
    via=engine: прямо в движок модели (адрес её узла, nodeaddr.engine_base), ключ не нужен.
    via=gateway: через шлюз по имени публикации, как ходят клиенты; master key CP берёт из gateway.env в память
    и в браузер не отдаёт. Запрос через шлюз попадает в журнал запросов."""
    con = request.app.state.db
    m = get_model(con, model_id)
    if (m["env_key"] or "").startswith("comfyui:"):
        raise ApiError("unprocessable", "ComfyUI — не чат-модель: откройте его кнопкой «Открыть ComfyUI»")
    if m["status"] != "serving" or not m["port"]:
        raise ApiError("conflict", "модель не запущена — чат доступен в статусе «работает»", {"status": m["status"]})
    url, name, headers = f"{engine_base(con, m)}/v1/chat/completions", m["name"], {}
    if body.via == "gateway":
        gw = request.app.state.gateway
        if gw is None:
            raise ApiError("conflict", "шлюз не настроен в этом CP")
        pub = con.execute("SELECT name FROM gateway_model WHERE model_id=? AND published=1 ORDER BY name LIMIT 1",
                          (m["id"],)).fetchone()
        if not pub:
            raise ApiError("conflict", "модель не опубликована в шлюзе — опубликуйте её или выберите «напрямую»")
        try:
            key = env_value(gw.cfg.env_file, "LITELLM_MASTER_KEY")
        except OSError:
            key = ""
        if not key:
            raise ApiError("conflict", "нет LITELLM_MASTER_KEY в gateway.env")
        url, name = f"http://127.0.0.1:{gw.cfg.port}/v1/chat/completions", pub["name"]
        headers = {"Authorization": f"Bearer {key}"}
    payload = {"model": name, "messages": [x.model_dump() for x in body.messages], "max_tokens": body.max_tokens,
               "stream": True, "stream_options": {"include_usage": True},
               **{k: v for k in ("temperature", "top_p") if (v := getattr(body, k)) is not None}}
    extra: dict[str, Any] = {}                 # не из OpenAI API: vLLM берёт из тела, LiteLLM — из extra_body
    if body.top_k is not None:
        extra["top_k"] = body.top_k
    if kw := reasoning_kwargs(body.reasoning):
        extra["chat_template_kwargs"] = kw
    if extra:
        payload.update({"extra_body": extra} if body.via == "gateway" else extra)
    if body.web_search:
        payload.update(tools=[websearch.TOOL], tool_choice="auto")
        # многие модели без явной подсказки отвечают «у меня нет доступа к интернету», даже видя инструмент
        payload["messages"] = websearch.with_hint(payload["messages"])
        websearch.log.info("chat with web_search: user=%s model=%s via=%s", p.username, m["name"], body.via)
    who = "шлюз" if body.via == "gateway" else "движок"

    trace, calls = logjson.trace_id.get() or uuid.uuid4().hex, iter(range(1, 100))

    def open_stream(pl: dict):
        # через шлюз: x-litellm-call-id = trace_id CP (+ номер шага при web_search) — тот же id в журнале запросов
        # шлюза (model_request.request_id), в журнале LiteLLM и в логах CP
        n = next(calls)
        call = {"x-litellm-call-id": trace if n == 1 else f"{trace}-{n}"} if body.via == "gateway" else {}
        req = urllib.request.Request(url, method="POST", data=json.dumps(pl).encode(),  # noqa: S310
                                     headers={"Content-Type": "application/json", **headers, **call})
        try:
            return urllib.request.urlopen(req, timeout=600)  # noqa: S310 — localhost
        except urllib.error.HTTPError as e:
            raise ApiError("unprocessable", f"{who} ответил {e.code}: {e.read()[:2000].decode(errors='replace')}") from e
        except OSError as e:
            raise ApiError("unavailable", f"{who} недоступен: {e}") from e

    resp = open_stream(payload)               # ошибка первого запроса — обычный ответ API (4xx/5xx)

    def relay() -> Iterator[bytes]:
        with resp:
            while chunk := resp.readline():
                yield chunk

    def relay_with_tools() -> Iterator[bytes]:
        """Поток движка как есть; если модель вызвала web_search — CP ищет, показывает поиск событием dgx_tool
        и продолжает диалог с результатами (не больше MAX_TOOL_ROUNDS раундов; в последнем — без инструментов)."""
        r, msgs = resp, list(payload["messages"])
        for rnd in range(MAX_TOOL_ROUNDS):
            calls: dict[int, dict] = {}
            text = ""
            with r:
                while line := r.readline():
                    s_ = line.strip()
                    if s_ == b"data: [DONE]":
                        continue
                    if s_.startswith(b"data:"):
                        try:
                            ch = json.loads(s_[5:])
                        except ValueError:
                            ch = {}
                        for c in ch.get("choices") or []:
                            d = c.get("delta") or {}
                            text += d.get("content") or ""
                            for tc in d.get("tool_calls") or []:
                                acc = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                                acc["id"] = tc.get("id") or acc["id"]
                                fn = tc.get("function") or {}
                                acc["name"] += fn.get("name") or ""
                                acc["arguments"] += fn.get("arguments") or ""
                    yield line
            if not calls:
                break
            msgs.append({"role": "assistant", "content": text or None, "tool_calls": [
                {"id": c["id"] or f"call_{i}", "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"]}} for i, c in sorted(calls.items())]})
            for i, c in sorted(calls.items()):
                res, err, query = None, None, ""
                try:
                    args = json.loads(c["arguments"] or "{}")
                    if not isinstance(args, dict):
                        raise ValueError(args)
                    if c["name"] != "web_search":
                        raise websearch.SearchError(f"неизвестный инструмент {c['name']}")
                    query = str(args.get("query", ""))
                    res = websearch.search(con, query, p.username)
                except ValueError:
                    err = "аргументы инструмента — не JSON"
                except websearch.SearchError as e:
                    err = str(e)
                yield _sse({"dgx_tool": {"name": "web_search", "query": query, "results": res, "error": err}})
                msgs.append({"role": "tool", "tool_call_id": c["id"] or f"call_{i}",
                             "content": websearch.tool_message(res, err)})
            nxt = {**payload, "messages": msgs}
            if rnd == MAX_TOOL_ROUNDS - 2:
                # последний раунд — только ответ. Не tool_choice=none: llama.cpp тогда не разбирает вызовы, а модель
                # (DeepSeek V4.1, DSML) всё равно их пишет — в чате сырой <｜DSML｜ calls>. Убираем инструменты и прямо
                # просим ответить по найденному.
                nxt = {k: v for k, v in nxt.items() if k not in ("tools", "tool_choice")}
                nxt["messages"] = [*msgs, {"role": "user", "content": FINAL_ROUND_NUDGE}]
            try:
                r = open_stream(nxt)
            except ApiError as e:
                yield _sse({"error": {"message": e.message}})
                break
        yield b"data: [DONE]\n\n"

    return StreamingResponse(relay_with_tools() if body.web_search else relay(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store"})


@router.get("/{model_id}/fit")
def fit(model_id: str, request: Request, _: Principal = require("viewer")) -> dict:
    r = _fit(request.app.state, get_model(request.app.state.db, model_id), None)
    r.pop("_node")
    return r


_start_lock = threading.Lock()


def start_model(st, m: sqlite3.Row, node_id: str | None, reason: str = "запуск") -> dict:
    """Размещение и старт (API и перенос). st — app.state. По одному: между проверкой статуса, памяти и порта и записью
    «queued» другой старт занял бы тот же порт или ту же память."""
    with _start_lock:
        return _start_model(st, get_model(st.db, m["id"]), node_id, reason)


def _start_model(st, m: sqlite3.Row, node_id: str | None, reason: str) -> dict:
    con = st.db
    if m["status"] in ACTIVE:
        raise ApiError("conflict", "модель уже запущена или запускается", {"status": m["status"]})
    if m["status"] == "draft":
        raise ApiError("unprocessable", "модель не прошла проверку (draft)")
    m = sync_replica(con, m)
    w = con.execute("SELECT size_bytes FROM model_weights WHERE model_id=?", (m["id"],)).fetchone()
    if not w or not w["size_bytes"]:
        # без размера весов бюджет — только KV и накладные: проверка памяти пропустит модель, которая не влезет
        raise ApiError("unprocessable", "не указан размер весов — без него проверка памяти бессмысленна;"
                       " задайте «Размер весов» в параметрах модели")
    online = {n["id"] for n in con.execute("SELECT id FROM node WHERE status='online' AND revoked=0")}
    f = _fit(st, m, node_id)
    nodes = [n for n in f["nodes"] if n["node_id"] in online]
    env = con.execute("SELECT compat FROM environment WHERE key=?", (m["env_key"],)).fetchone()
    compat = json.loads(env["compat"]) if env and env["compat"] else None
    bad = {n["node_id"]: p for n in nodes if (p := compat_problems(
        compat, con.execute("SELECT * FROM node WHERE id=?", (n["node_id"],)).fetchone()))}
    if nodes and len(bad) == len(nodes):
        raise ApiError("unprocessable", f"образ {m['env_key']} несовместим с GPU/драйвером узла", {"compat": bad})
    nodes = [n for n in nodes if n["node_id"] not in bad]
    thermal = getattr(st, "thermal", None)
    hot = {n["node_id"]: why for n in nodes if thermal and (why := thermal.blocked(n["node_id"]))}
    nodes = [n for n in nodes if n["node_id"] not in hot]
    if not nodes:
        raise ApiError("conflict", "нет онлайн-узла для размещения", {"nodes": f["nodes"], "thermal": hot} if hot
                       else {"nodes": f["nodes"]})
    # копии одной модели (основная и реплики) не ставим на один узел: при переносе это не даёт ни пропускной
    # способности, ни отказоустойчивости
    root = m["replica_of"] or m["id"]
    twins = {r[0] for r in con.execute(f"SELECT node_id FROM model WHERE (id=? OR replica_of=?) AND id!=?"  # noqa: S608
                                       f" AND status IN {ACTIVE} AND node_id IS NOT NULL", (root, root, m["id"]))}
    if twins and not (rest := [n for n in nodes if n["node_id"] not in twins]):
        raise ApiError("conflict", "на подходящих узлах уже работает копия этой модели", {"nodes": sorted(twins)})
    nodes = rest if twins else nodes
    # окружение: если оно где-то установлено — только на эти узлы (иначе агент упадёт «образ не найден на узле»)
    have = env_nodes(con, m["env_key"])
    if have and not (ok := [n for n in nodes if n["node_id"] in have]):
        names = ", ".join(node_name(con, x) for x in sorted(have)) or "—"
        where = f"на {node_name(con, nodes[0]['node_id'])}" if len(nodes) == 1 else "ни на одном онлайн-узле"
        raise ApiError("unprocessable", f"окружение {m['env_key']} не установлено {where} (установлено: {names})"
                       " — установите его на странице «Движки» или выберите другой узел",
                       {"env_nodes": sorted(have), "nodes": [n["node_id"] for n in nodes]})
    nodes = ok if have else nodes
    # локальные веса: из подходящих по памяти — сначала узлы, где они есть (по сканированию библиотеки весов)
    lacks = {n["node_id"] for n in nodes if local_weights_on_node(con, m["id"], n["node_id"]) is False}
    best = min(nodes, key=lambda x: (x["verdict"] == "nofit", x["node_id"] in lacks, x["fit_ratio"]))
    if best["verdict"] == "nofit":
        raise ApiError("unprocessable", "модель не помещается в память узла", {"fit": {k: v for k, v in f.items()
                                                                                   if k != "_node"}})
    target = best["node_id"]
    # возврат на тот же узел при переносе: живой старый контейнер слушает прежний порт, агент его подхватит
    back = m["status"] == "needs_relocation" and m["node_id"] == target and m["port"]
    port = m["port"] if back else _alloc(con, target)
    with tx(con):
        transition(con, m["id"], "queued", f"{reason} на узле {target}", node_id=target, port=port, error_message=None)
        oid = st.dispatcher.submit("start", target, {"model_id": m["id"], "port": port})
    st.dispatcher.flush(target, oid)
    return get_op(con, oid)


@router.post("/{model_id}/start", status_code=202)
def start(model_id: str, request: Request, body: StartRequest | None = None,
          _: Principal = require("operator")) -> dict:
    return start_model(request.app.state, get_model(request.app.state.db, model_id), body.node_id if body else None)


class ReplicaCreate(BaseModel):
    node_id: str
    start: bool = False


@router.post("/{model_id}/replicas", status_code=201)
def create_replica(model_id: str, body: ReplicaCreate, request: Request, _: Principal = require("operator")) -> dict:
    """Реплика модели на другом узле: те же параметры запуска и веса (по тому же пути на узле), свой порт и статус.
    В шлюзе — под именами основной модели, LiteLLM делит запросы между копиями. Узел реплики закреплён;
    при потере узла реплика останавливается (relocation_policy=stop) — запросы идут на оставшиеся копии."""
    st = request.app.state
    con = st.db
    p = get_model(con, model_id)
    if p["replica_of"]:
        raise ApiError("unprocessable", "это реплика — добавляйте реплики к основной модели",
                       {"replica_of": p["replica_of"]})
    node = con.execute("SELECT id, name FROM node WHERE id=? AND revoked=0 AND paired_at_ms IS NOT NULL",
                       (body.node_id,)).fetchone()
    if not node:
        raise ApiError("unprocessable", "узел не найден", {"node_id": body.node_id})
    reps = con.execute("SELECT * FROM model WHERE replica_of=?", (p["id"],)).fetchall()
    used = {x for r in [p, *reps] for x in (r["placement_node_id"], r["node_id"]) if x}
    if node["id"] in used:
        raise ApiError("conflict", "на этом узле уже есть копия модели", {"node_id": node["id"]})
    names = {r[0] for r in con.execute("SELECT name FROM model")}
    k = 2
    while f"{p['name'][:60]}-r{k}" in names:
        k += 1
    name, rid, now = f"{p['name'][:60]}-r{k}", new_id(), now_ms()
    with tx(con):
        con.execute("INSERT INTO model (id, name, status, task, display_name, placement_node_id, relocation_policy,"
                    " replica_of, created_at_ms, updated_at_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (rid, name, "validated", p["task"], p["display_name"], node["id"], "stop", p["id"], now, now))
        copy_launch_config(con, p["id"], rid)
        con.execute("INSERT INTO model_status_event (ts_ms, model_id, from_status, to_status, reason)"
                    " VALUES (?,?,?,?,?)", (now, rid, "draft", "validated", f"реплика {p['name']} на {node['name']}"))
    if body.start:
        start_model(st, get_model(con, rid), None)
    return model_out(con, get_model(con, rid))


@router.post("/{model_id}/stop", status_code=202)
def stop(model_id: str, request: Request, _: Principal = require("operator")) -> dict:
    con = request.app.state.db
    m = get_model(con, model_id)
    if m["status"] in ACTIVE and not m["node_id"]:
        # «активна» без узла — рассинхрон реестра (контейнера на узлах нет или его погасит сверка): просто снимаем
        with tx(con):
            con.execute("UPDATE operation SET status='cancelled', finished_at_ms=? WHERE kind='start'"
                        " AND status IN ('queued','running') AND json_extract(payload,'$.model_id')=?", (now_ms(), m["id"]))
            transition(con, m["id"], "stopped", "остановлена (статус без узла — сброшен)", port=None)
            oid = insert_op(con, "stop", {"model_id": m["id"], "node_id": None}, status="succeeded")
        return get_op(con, oid)
    if m["status"] not in ACTIVE:
        raise ApiError("conflict", "модель не запущена", {"status": m["status"]})
    with tx(con):   # уже останавливается: вторая команда столкнулась бы с первой в docker rm; из перезапуска убираем старт
        if op := pending_stop(con, m["id"]):
            con.execute("UPDATE operation SET payload=json_remove(payload,'$.then','$.reason') WHERE id=?"
                        " AND json_extract(payload,'$.then') IS NOT NULL", (op["id"],))
    if op:
        return get_op(con, op["id"])
    return get_op(con, request_stop(con, request.app.state.dispatcher, m["id"], m["node_id"]))


RESTART_REASON = {"restart": "перезапуск", "reload": "перезагрузка с текущей конфигурацией"}


def restart_model(st, m: sqlite3.Row, action: Literal["restart", "reload"]) -> dict:
    """restart/reload (RT-21): stop → (ACK done) → start на том же узле и порту; статус queued, а не stopped, —
    шлюз модель не теряет. Спецификация собирается из реестра заново, поэтому изменения PATCH вступают в силу:
    reload отличается только причиной в журнале. Перегретый узел — 409 до остановки."""
    if m["status"] != "serving" or not m["node_id"]:
        raise ApiError("conflict", "перезапустить можно только работающую модель", {"status": m["status"]})
    thermal = getattr(st, "thermal", None)
    if thermal and (why := thermal.blocked(m["node_id"])):
        raise ApiError("conflict", "узел перегрет — модель после остановки не поднимется", {"thermal": why})
    busy = st.db.execute("SELECT 1 FROM operation WHERE status IN ('queued','running') AND kind IN ('start','stop')"
                         " AND json_extract(payload,'$.model_id')=?", (m["id"],)).fetchone()
    if busy:
        raise ApiError("conflict", "по модели уже выполняется операция")
    m = sync_replica(st.db, m)
    oid = submit_and_flush(st.dispatcher, "stop", m["node_id"], {"model_id": m["id"], "then": "start", "port": m["port"],
                                                                 "action": action, "reason": RESTART_REASON[action]})
    return get_op(st.db, oid)


@router.post("/{model_id}/restart", status_code=202)
def restart(model_id: str, request: Request, _: Principal = require("operator")) -> dict:
    return restart_model(request.app.state, get_model(request.app.state.db, model_id), "restart")


@router.post("/{model_id}/reload", status_code=202)
def reload(model_id: str, request: Request, _: Principal = require("operator")) -> dict:
    return restart_model(request.app.state, get_model(request.app.state.db, model_id), "reload")


def request_stop(con: sqlite3.Connection, dispatcher, model_id: str, node_id: str, reason: str | None = None) -> str:
    """Стоп модели на узле → id операции. reason попадает в журнал переходов (термо-политика)."""
    with tx(con):   # незавершённый start отменяем — агент получит stop следом
        con.execute("UPDATE operation SET status='cancelled', finished_at_ms=? WHERE kind='start'"
                    " AND status IN ('queued','running') AND json_extract(payload,'$.model_id')=?", (now_ms(), model_id))
    return submit_and_flush(dispatcher, "stop", node_id, {"model_id": model_id, **({"reason": reason} if reason else {})})


class BatchRequest(BaseModel):
    action: Literal["start", "stop", "restart", "reload"]
    model_ids: list[str] = Field(min_length=1, max_length=100)


@router.post("/batch", status_code=202)
def batch(body: BatchRequest, request: Request, _: Principal = require("operator")) -> dict:
    """Пакет (RT-21): одна операция kind=batch; в result — по модели id её операции или ошибка (409/422 и т.п.).
    Неизвестная модель — 400 до любых действий. failed — только если не удалось ни одной."""
    st, con = request.app.state, request.app.state.db
    ids = list(dict.fromkeys(body.model_ids))
    rows = {i: con.execute("SELECT * FROM model WHERE id=? OR name=?", (i, i)).fetchone() for i in ids}
    if missing := [i for i, r in rows.items() if r is None]:
        raise ApiError("bad_request", "неизвестные модели", {"model_ids": missing})
    items = []
    for i in ids:
        m = get_model(con, rows[i]["id"])          # свежий статус: предыдущий шаг пакета мог его поменять
        try:
            if body.action == "start":
                op = start_model(st, m, None)
            elif body.action == "stop":
                if m["status"] not in ACTIVE or not m["node_id"]:
                    raise ApiError("conflict", "модель не запущена", {"status": m["status"]})
                op = get_op(con, request_stop(con, st.dispatcher, m["id"], m["node_id"]))
            else:
                op = restart_model(st, m, body.action)
            items.append({"model_id": m["id"], "operation_id": op["id"]})
        except ApiError as e:
            items.append({"model_id": m["id"], "error": e.code, "message": e.message})
    ok = sum("operation_id" in x for x in items)
    with tx(con):
        oid = insert_op(con, "batch", {"action": body.action, "model_ids": [x["model_id"] for x in items]},
                        status="succeeded" if ok else "failed", result={"items": items, "submitted": ok})
        if not ok:
            con.execute("UPDATE operation SET error=? WHERE id=?", ("ни одна модель не принята", oid))
    return get_op(con, oid)
