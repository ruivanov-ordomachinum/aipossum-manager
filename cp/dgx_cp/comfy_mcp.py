"""MCP-сервер ComfyUI для агентов: https://<хост>:8444/mcp (Streamable HTTP, JSON-ответы), ключ `Bearer dgxk_…`.

Агенту не нужно знать формат API ComfyUI. Workflow собирается в интерфейсе ComfyUI и запускается там один раз —
его API-форма (граф с конкретными значениями) остаётся в истории ComfyUI. Отсюда «шаблон»: сохранённый workflow +
API-граф его последнего запуска. Шаблон закрепляется в user/<user>/dgx-templates/<имя>.json (история ComfyUI живёт
в памяти и пропадает при перезапуске). Агент меняет литеральные входы узлов (`"6.text"`, `"KSampler.seed"`) и ставит
пачку запусков; результаты — ссылки /view через прокси (тем же ключом) или картинки прямо в ответе.

Инструменты: list_workflows, recent_runs, describe_workflow, run_workflow, get_results, upload_image, queue_status, pin_run.
"""

from __future__ import annotations

import base64
import json
import logging
import random
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .nodeaddr import engine_base

log = logging.getLogger("dgx_cp.comfy.mcp")
PROTOCOL = "2025-06-18"
TEMPLATES = "dgx-templates"
SEED_KEYS = ("seed", "noise_seed")
MAX_INLINE = 8
MAX_INLINE_BYTES = 6 * 1024 * 1024
NAME_RE = re.compile(r"^(?![/.])(?!.*\.\.)[\w .()+/-]{1,150}(?<!/)$")    # подкаталоги workflows/ — через /


class ToolError(Exception):
    pass


# ── ComfyUI (прямо в движок на узле; прокси с его allowlist — только для внешних клиентов) ───────────────────
class Comfy:
    def __init__(self, con: sqlite3.Connection, instance: str | None, public_base: str):
        rows = con.execute("SELECT * FROM model WHERE env_key LIKE 'comfyui:%' AND replica_of IS NULL ORDER BY name"
                           ).fetchall()
        serving = [r for r in rows if r["status"] == "serving" and r["port"]]
        if instance:
            m = next((r for r in rows if r["name"] == instance), None)
            if not m:
                raise ToolError(f"ComfyUI '{instance}' not found; available: {', '.join(r['name'] for r in rows) or 'none'}")
            if m not in serving:
                raise ToolError(f"ComfyUI '{instance}' is not running (status {m['status']})")
        elif len(serving) == 1:
            m = serving[0]
        elif not serving:
            raise ToolError("no ComfyUI is running: start it on the manager's Models page")
        else:
            raise ToolError(f"several ComfyUI are running, pass instance: {', '.join(r['name'] for r in serving)}")
        self.name, self.base = m["name"], engine_base(con, m)
        self.public = f"{public_base.rstrip('/')}/{self.name}"

    def call(self, method: str, path: str, body: bytes | None = None, ctype: str = "application/json",
             timeout: float = 60) -> tuple[int, bytes]:
        req = urllib.request.Request(self.base + path, data=body, method=method,  # noqa: S310 — адрес узла из реестра
                                     headers={"Content-Type": ctype} if body is not None else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except OSError as e:
            raise ToolError(f"ComfyUI '{self.name}' does not respond: {e}") from e

    def json(self, method: str, path: str, payload=None, ok=(200,)):
        st, b = self.call(method, path, json.dumps(payload).encode() if payload is not None else None)
        if st not in ok:
            raise ToolError(f"ComfyUI {method} {path}: HTTP {st} {b[:500].decode('utf-8', 'replace')}")
        return json.loads(b) if b else None

    # userdata (каталог user/<user>/ ComfyUI)
    def list_dir(self, d: str) -> list[str]:
        st, b = self.call("GET", f"/api/userdata?dir={urllib.parse.quote(d)}&recurse=true")
        return json.loads(b) if st == 200 else []

    def read_user(self, path: str):
        st, b = self.call("GET", "/api/userdata/" + urllib.parse.quote(path, safe=""))
        return json.loads(b) if st == 200 else None

    def write_user(self, path: str, data: dict) -> None:
        st, b = self.call("POST", "/api/userdata/" + urllib.parse.quote(path, safe="") + "?overwrite=true",
                          json.dumps(data, ensure_ascii=False, indent=1).encode())
        if st != 200:
            raise ToolError(f"could not save {path}: HTTP {st} {b[:300].decode('utf-8', 'replace')}")


# ── шаблоны ──────────────────────────────────────────────────────────────────────────────────────────────────
def _saved_workflows(c: Comfy) -> dict[str, dict]:
    """Сохранённые в интерфейсе workflow: имя (без .json) → граф."""
    out = {}
    for p in c.list_dir("workflows"):
        if p.endswith(".json"):
            wf = c.read_user(f"workflows/{p}")
            out[p[:-5]] = wf if isinstance(wf, dict) else {}
    return out


def _history(c: Comfy, max_items: int = 200) -> list[tuple[str, dict]]:
    h = c.json("GET", f"/api/history?max_items={max_items}") or {}
    return list(h.items())[::-1]                                   # новые первыми


def _run_graph(item: dict) -> dict:
    """Граф интерфейса, с которым запускали ({} — запуск через API, без графа)."""
    wf = (_extra(item).get("extra_pnginfo") or {}).get("workflow")
    return wf if isinstance(wf, dict) else {}


def _run_workflow_id(item: dict) -> str:
    return str(_run_graph(item).get("id") or (_extra(item).get("workflow_metadata") or {}).get("workflow_id") or "").lower()


class _Graph:
    """Отпечаток графа. Одного id мало: шаблоны ComfyUI делят id (i2v/t2v/flf2v Wan 2.2 — один и тот же, z-image и
    десяток других — тоже), а «Сохранить как» выдаёт новый id тому же графу (2026-12-30)."""

    def __init__(self, wf: dict):
        self.id = str(wf.get("id") or "").lower()
        self.nodes, self.models, self.values = set(), set(), set()
        subs = (wf.get("definitions") or {}).get("subgraphs") or []
        for scope, nodes in [("", wf.get("nodes")), *((str(g.get("id")), g.get("nodes")) for g in subs)]:
            for n in nodes or []:
                key = (scope, str(n.get("id")), str(n.get("type")))
                self.nodes.add(key)
                self.models |= {m.get("name") for m in (n.get("properties") or {}).get("models") or [] if isinstance(m, dict)}
                w = n.get("widgets_values")
                w = list(w.values()) if isinstance(w, dict) else w if isinstance(w, list) else []
                # крупные целые — сиды: интерфейс меняет их сам после каждого запуска
                self.values.add((*key, json.dumps([v for v in w if not (isinstance(v, int) and v > 65535)])))

    def score(self, run: _Graph) -> tuple | None:
        """Насколько запуск — это этот workflow; None — другой граф. Тот же id: допускаем несохранённые правки."""
        if not self.nodes or self.models != run.models:
            return None
        exact = self.values == run.values
        near = len(self.nodes & run.nodes) / len(self.nodes | run.nodes)
        same_id = bool(self.id) and self.id == run.id
        return (same_id, exact, near) if exact or (same_id and near >= 0.8) else None


class _Runs:
    """История ComfyUI, разложенная по сохранённым workflow."""

    def __init__(self, c: Comfy, max_items: int = 1000):
        self.saved, self.hist = _saved_workflows(c), _history(c, max_items)
        graphs = {n: _Graph(wf) for n, wf in self.saved.items()}
        self.of: dict[str, list[str]] = {}                          # prompt_id → имена (граф мог быть сохранён дважды)
        self.graph: dict[str, _Graph] = {}
        for pid, it in self.hist:
            g = self.graph[pid] = _Graph(_run_graph(it))
            sc = {n: x for n, w in graphs.items() if (x := w.score(g))}
            self.of[pid] = [n for n, x in sc.items() if x == max(sc.values())]
        self.ids = {n: g.id for n, g in graphs.items()}

    def find(self, name: str) -> tuple[tuple[str, dict] | None, str, str]:
        """Последний успешный запуск workflow → (запуск, "", ""), иначе (None, код причины, пояснение)."""
        mine = [(pid, it) for pid, it in self.hist if name in self.of[pid]]
        for pid, it in mine:
            if _run_info(it)["status"] == "success":
                return (pid, it), "", ""
        if mine:
            i = _run_info(mine[0][1])
            return None, "run_failed", (f"it was run but never succeeded ({len(mine)}): the last one is {mine[0][0]}, "
                                        f"{i['status']}"
                                        + (f", {i['error']}" if i.get("error") else ""))
        other = sum(1 for pid, it in self.hist if _run_graph(it) and not _extra(it).get("dgx_workflow"))
        return None, "not_run", ("ComfyUI's history has no runs of it (the history begins when ComfyUI starts, and its "
                                 "entries can be deleted)"
                                 + (f"; other graphs were run ({other}) from the interface, see recent_runs" if other else ""))

    def template(self, c: Comfy, name: str, t: dict | None) -> dict | None:
        """Шаблон с учётом новых запусков в интерфейсе; сохраняется на диск — очистка истории его не теряет."""
        if t and not t.get("auto"):                                # закреплён вручную (pin_run) — не трогаем
            return t
        run = self.find(name)[0] if name in self.saved else None
        if run and (not t or (t.get("from_prompt_id") != run[0] and _ended(run[1]) >= (t.get("run_ended_ms") or 0))):
            t = {"name": name, "workflow_id": self.ids[name], "from_prompt_id": run[0], "run_ended_ms": _ended(run[1]),
                 "saved_at_ms": int(time.time() * 1000), "auto": True, "prompt": run[1]["prompt"][2]}
            c.write_user(f"{TEMPLATES}/{name}.json", t)
        return t


def _extra(item: dict) -> dict:
    return (item.get("prompt") or [None] * 4)[3] or {}


def _ended(item: dict) -> int:
    return max((m[1].get("timestamp") or 0 for m in (item.get("status") or {}).get("messages") or []
                if isinstance(m, list) and len(m) == 2 and isinstance(m[1], dict)), default=0)


def _run_info(item: dict) -> dict:
    """Итог запуска из истории: status (success | error | interrupted), текст ошибки, время окончания."""
    st = item.get("status") or {}
    msgs = [m for m in st.get("messages") or [] if isinstance(m, list) and len(m) == 2 and isinstance(m[1], dict)]
    ts = _ended(item)
    out = {"status": "success" if st.get("status_str") == "success" else "error",
           "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts / 1000)) if ts else None}
    for ev, d in msgs:
        if ev == "execution_interrupted":
            out["status"] = "interrupted"
        elif ev == "execution_error":
            err = str(d.get("exception_message") or "").strip()[:500]
            out["error"] = f"{d.get('node_type')} (node {d.get('node_id')}): {err}"
            if "login" in err.lower():
                out["error"] += "; this node uses the paid comfy.org API and needs a comfy.org sign-in in the interface"
    return out


def _templates(c: Comfy) -> dict[str, dict]:
    out = {}
    for p in c.list_dir(TEMPLATES):
        if p.endswith(".json") and (t := c.read_user(f"{TEMPLATES}/{p}")) and isinstance(t.get("prompt"), dict):
            out[p[:-5]] = t
    return out


def _resolve(c: Comfy, name: str) -> dict:
    """Шаблон по имени: закреплённый, иначе последний успешный запуск сохранённого workflow (тогда закрепляем)."""
    if not NAME_RE.match(name or ""):
        raise ToolError("workflow name: letters, digits, space, . ( ) + - _ / (up to 150), as in list_workflows")
    t = c.read_user(f"{TEMPLATES}/{name}.json")
    t = t if t and isinstance(t.get("prompt"), dict) else None
    if t and not t.get("auto"):
        return t
    runs = _Runs(c)
    if not t and name not in runs.saved:
        raise ToolError(f"no template and no saved workflow named '{name}', see list_workflows")
    if t := runs.template(c, name, t):
        return t
    why = runs.find(name)[2]
    raise ToolError(f"workflow '{name}' cannot be run yet: {why}. Open exactly this one in the ComfyUI interface, press "
                    "Run and wait until it succeeds, or pin the run you need: recent_runs → pin_run")


def _inputs(prompt: dict) -> list[dict]:
    """Литеральные входы узлов (то, что можно менять): ссылки на другие узлы ([id, слот]) пропускаются."""
    out = []
    for nid, node in sorted(prompt.items(), key=lambda kv: (len(kv[0]), kv[0])):
        title = ((node.get("_meta") or {}).get("title")) or node.get("class_type")
        for k, v in (node.get("inputs") or {}).items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[1], int):
                continue
            out.append({"key": f"{nid}.{k}", "title_key": f"{title}.{k}", "class_type": node.get("class_type"),
                        "value": v if not isinstance(v, str) or len(v) <= 2000 else v[:2000] + "…"})
    return out


def _apply(prompt: dict, params: dict) -> dict:
    p = json.loads(json.dumps(prompt))
    for key, val in (params or {}).items():
        node_ref, _, inp = str(key).rpartition(".")
        if not node_ref or not inp:
            raise ToolError(f"parameter '{key}': expected '<node id or title>.<input>', for example '6.text'")
        ids = [node_ref] if node_ref in p else \
            [nid for nid, n in p.items() if ((n.get("_meta") or {}).get("title")) == node_ref] or \
            [nid for nid, n in p.items() if n.get("class_type") == node_ref]
        if not ids:
            raise ToolError(f"parameter '{key}': node '{node_ref}' is not in the workflow (see describe_workflow)")
        if len(ids) > 1:
            raise ToolError(f"parameter '{key}': '{node_ref}' matches several nodes ({', '.join(ids)}), use the id")
        node = p[ids[0]].setdefault("inputs", {})
        if inp not in node:
            raise ToolError(f"parameter '{key}': node {ids[0]} has no input '{inp}'; it has: {', '.join(node)}")
        if isinstance(node[inp], list) and len(node[inp]) == 2 and isinstance(node[inp][1], int):
            raise ToolError(f"parameter '{key}': this input is connected to another node; only plain values can be changed")
        node[inp] = val
    return p


def _randomize(prompt: dict, keep: set[str]) -> None:
    for nid, n in prompt.items():
        for k in SEED_KEYS:
            v = (n.get("inputs") or {}).get(k)
            if isinstance(v, int) and f"{nid}.{k}" not in keep:
                n["inputs"][k] = random.randint(0, 2**50)  # noqa: S311 — сид генерации, не секрет


def _outputs(c: Comfy, item: dict) -> list[dict]:
    files = []
    for nid, out in (item.get("outputs") or {}).items():
        for kind, vals in out.items():
            for f in vals if isinstance(vals, list) else []:
                if isinstance(f, dict) and f.get("filename"):
                    q = urllib.parse.urlencode({"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                                "type": f.get("type", "output")})
                    files.append({"node": nid, "kind": kind, "filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                  "type": f.get("type", "output"), "url": f"{c.public}/api/view?{q}", "_q": q})
    return files


# ── инструменты ──────────────────────────────────────────────────────────────────────────────────────────────
def _run_row(c: Comfy, pid: str, item: dict, runs: _Runs) -> dict:
    agent, names = _extra(item).get("dgx_workflow"), runs.of[pid]
    classes = sorted({n.get("class_type") or "?" for n in item["prompt"][2].values()})
    return {"prompt_id": pid, **_run_info(item), "workflow": agent or (names[0] if names else None),
            "source": "agent" if agent else "ui", "saved": bool(agent or names), "node_types": classes[:30],
            "files": [f["filename"] for f in _outputs(c, item)][:10]}


def t_list_workflows(c: Comfy, a: dict) -> dict:
    pinned, runs = _templates(c), _Runs(c)
    items = []
    for name in sorted(set(runs.saved) | set(pinned)):
        t = runs.template(c, name, pinned.get(name))
        w = {"name": name, "runnable": bool(t), "pinned": bool(t), "nodes": len(t["prompt"]) if t else None}
        if not t:
            _, w["reason"], w["reason_text"] = runs.find(name)
        items.append(w)
    unsaved = {}
    for pid, it in runs.hist:                                      # последний запуск каждого несохранённого графа
        g = runs.graph[pid]
        if g.nodes and not runs.of[pid]:
            unsaved.setdefault(frozenset(g.nodes | g.models), _run_row(c, pid, it, runs))
    out = {"instance": c.name, "workflows": items,
           "hint": "runnable=false: reason_text says why; this very workflow needs one successful Run in the ComfyUI interface"}
    if unsaved:
        out |= {"unsaved_runs": list(unsaved.values())[:10],
                "unsaved_hint": "these graphs were run but not saved in ComfyUI; a successful one can be pinned: "
                                "pin_run(name, prompt_id)"}
    return out


def t_recent_runs(c: Comfy, a: dict) -> dict:
    runs = _Runs(c, max(1, min(int(a.get("limit") or 20), 100)))
    return {"instance": c.name, "runs": [_run_row(c, pid, it, runs) for pid, it in runs.hist],
            "hint": "newest first; ComfyUI keeps its history since its last start"}


def t_describe_workflow(c: Comfy, a: dict) -> dict:
    t = _resolve(c, a.get("name", ""))
    return {"instance": c.name, "name": a["name"], "from_prompt_id": t.get("from_prompt_id"),
            "inputs": _inputs(t["prompt"]),
            "usage": "run_workflow(name, params={'6.text': '…', 'KSampler.steps': 30}); the key is key or title_key"}


def t_run_workflow(c: Comfy, a: dict) -> dict:
    t = _resolve(c, a.get("name", ""))
    batch = a.get("batch") or [a.get("params") or {}]
    if not isinstance(batch, list) or not all(isinstance(x, dict) for x in batch):
        raise ToolError("batch must be a list of parameter objects")
    count = int(a.get("count") or 1)
    if not 1 <= count <= 100 or len(batch) * count > 200:
        raise ToolError("count is 1…100, and one call may queue at most 200 runs")
    rnd = a.get("randomize_seed", len(batch) * count > 1)
    ids, errors = [], []
    for params in batch:
        for _ in range(count):
            p = _apply(t["prompt"], params)
            if rnd:
                _randomize(p, set(params))
            st, b = c.call("POST", "/api/prompt", json.dumps(
                {"prompt": p, "client_id": "dgx-mcp", "prompt_id": str(uuid.uuid4()),
                 "extra_data": {"dgx_workflow": a["name"]}}).encode())
            r = json.loads(b or b"{}")
            if st == 200:
                ids.append(r["prompt_id"])
            else:
                errors.append({"params": params, "error": r.get("error"), "node_errors": r.get("node_errors")})
                break
    if errors and not ids:
        raise ToolError(f"ComfyUI rejected the run: {json.dumps(errors[0], ensure_ascii=False)[:1500]}")
    return {"instance": c.name, "queued": len(ids), "prompt_ids": ids, "errors": errors or None,
            "next": "get_results(prompt_ids, wait_s=…) returns status and files"}


def t_get_results(c: Comfy, a: dict) -> list:
    ids = a.get("prompt_ids") or []
    if not ids or len(ids) > 200:
        raise ToolError("prompt_ids: 1…200 ids from run_workflow")
    deadline = time.monotonic() + min(float(a.get("wait_s") or 0), 600)
    while True:
        q = c.json("GET", "/api/queue") or {}
        running = {x[1] for x in q.get("queue_running", [])}
        pending = {x[1] for x in q.get("queue_pending", [])}
        res, busy = [], False
        for pid in ids:
            item = (c.json("GET", f"/api/history/{urllib.parse.quote(pid)}") or {}).get(pid)
            if item:
                s = item.get("status") or {}
                err = [m for m in s.get("messages", []) if m and m[0] == "execution_error"]
                res.append({"prompt_id": pid, "status": "success" if s.get("status_str") == "success" else "error",
                            "files": _outputs(c, item),
                            "error": err[0][1].get("exception_message") if err else None})
            else:
                st = "running" if pid in running else "queued" if pid in pending else "unknown"
                busy = busy or st in ("running", "queued")
                res.append({"prompt_id": pid, "status": st})
        if not busy or time.monotonic() >= deadline:
            break
        time.sleep(2)
    content: list = [{"type": "text", "text": json.dumps(
        {"instance": c.name, "results": [{**r, "files": [{k: v for k, v in f.items() if k != "_q"}
                                                         for f in r.get("files", [])]} for r in res],
         "download": "fetch url with the same key: Authorization: Bearer <key>"}, ensure_ascii=False)}]
    inline, total = min(int(a.get("inline_images") or 0), MAX_INLINE), 0
    for r in res:
        for f in r.get("files", []):
            if inline <= 0 or not f["filename"].lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            st, b = c.call("GET", f"/api/view?{f['_q']}", timeout=60)
            if st == 200 and total + len(b) <= MAX_INLINE_BYTES:
                total += len(b)
                inline -= 1
                mime = "image/png" if f["filename"].lower().endswith(".png") else \
                    "image/webp" if f["filename"].lower().endswith(".webp") else "image/jpeg"
                content.append({"type": "image", "data": base64.b64encode(b).decode(), "mimeType": mime})
    return content


def t_upload_image(c: Comfy, a: dict) -> dict:
    name, data = a.get("filename", ""), a.get("data_base64", "")
    if not re.match(r"^[\w.() -]{1,120}\.(png|jpe?g|webp)$", name, re.I):
        raise ToolError("filename must be a .png/.jpg/.webp image name without folders")
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError as e:
        raise ToolError("data_base64 is not valid base64") from e
    if len(raw) > 50 * 1024 * 1024:
        raise ToolError("the image is larger than 50 MB")
    bnd = uuid.uuid4().hex
    body = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + raw + \
        f"\r\n--{bnd}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{bnd}--\r\n".encode()
    st, b = c.call("POST", "/api/upload/image", body, f"multipart/form-data; boundary={bnd}")
    if st != 200:
        raise ToolError(f"upload failed: HTTP {st} {b[:300].decode('utf-8', 'replace')}")
    r = json.loads(b)
    ref = f"{r['subfolder']}/{r.get('name')}" if r.get("subfolder") else r.get("name")
    return {"instance": c.name, "image": ref,
            "use_as": f"value for the image input of a LoadImage node: params={{'LoadImage.image': '{ref}'}}"}


def t_queue_status(c: Comfy, a: dict) -> dict:
    q = c.json("GET", "/api/queue") or {}
    stats = c.json("GET", "/api/system_stats", ok=(200,)) or {}
    dev = (stats.get("devices") or [{}])[0]
    return {"instance": c.name, "running": [x[1] for x in q.get("queue_running", [])],
            "pending": len(q.get("queue_pending", [])),
            "vram_free_gib": round(dev.get("vram_free", 0) / 2**30, 1) if dev else None,
            "comfyui": (stats.get("system") or {}).get("comfyui_version")}


def t_pin_run(c: Comfy, a: dict) -> dict:
    name, pid = a.get("name", ""), a.get("prompt_id", "")
    if not NAME_RE.match(name):
        raise ToolError("name: letters, digits, space, . ( ) + - _ / (up to 150)")
    item = (c.json("GET", f"/api/history/{urllib.parse.quote(pid)}") or {}).get(pid)
    if not item:
        raise ToolError("ComfyUI's history has no run with this prompt_id, see recent_runs")
    if (i := _run_info(item))["status"] != "success":
        raise ToolError(f"the run did not succeed ({i['status']}{': ' + i['error'] if i.get('error') else ''}); only a "
                        "successful run can be pinned")
    c.write_user(f"{TEMPLATES}/{name}.json", {"name": name, "workflow_id": _run_workflow_id(item),
                                              "from_prompt_id": pid, "saved_at_ms": int(time.time() * 1000),
                                              "prompt": item["prompt"][2]})
    return {"instance": c.name, "pinned": name, "inputs": len(_inputs(item["prompt"][2]))}


_INST = {"instance": {"type": "string", "description": "name of the ComfyUI in the manager; not needed when only one is running"}}
TOOLS = {
    "list_workflows": (t_list_workflows, "ComfyUI workflows you can run: saved in the interface and "
                       "pinned templates. runnable=false: reason_text says why. unsaved_runs: graphs that were "
                       "run but not saved; a successful one can be pinned with pin_run.",
                       {"type": "object", "properties": {**_INST}}),
    "recent_runs": (t_recent_runs, "Latest ComfyUI runs (from the interface and from agents): status, node error, which "
                    "workflow, files. Read only.",
                    {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100},
                                                      **_INST}}),
    "describe_workflow": (t_describe_workflow, "Inputs of a workflow that can be changed (prompts, seed, steps, size, image): "
                          "keys for params and the current values.",
                          {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}, **_INST}}),
    "run_workflow": (t_run_workflow, "Queue runs of a workflow in ComfyUI. params: {'<node id or title>."
                     "<input>': value}; batch: a list of such params (one run for each); count: repeats of "
                     "each; with several runs the seeds are random (randomize_seed=false keeps the template's).",
                     {"type": "object", "required": ["name"], "properties": {
                         "name": {"type": "string"}, "params": {"type": "object"},
                         "batch": {"type": "array", "items": {"type": "object"}},
                         "count": {"type": "integer", "minimum": 1, "maximum": 100},
                         "randomize_seed": {"type": "boolean"}, **_INST}}),
    "get_results": (t_get_results, "Status of runs and their result files (url goes through the manager's proxy, same key). "
                    "wait_s: wait up to N seconds for them to finish; inline_images: return up to N images in the reply.",
                    {"type": "object", "required": ["prompt_ids"], "properties": {
                        "prompt_ids": {"type": "array", "items": {"type": "string"}},
                        "wait_s": {"type": "number", "minimum": 0, "maximum": 600},
                        "inline_images": {"type": "integer", "minimum": 0, "maximum": MAX_INLINE}, **_INST}}),
    "upload_image": (t_upload_image, "Upload an input image to ComfyUI (input/) for a LoadImage node.",
                     {"type": "object", "required": ["filename", "data_base64"], "properties": {
                         "filename": {"type": "string"}, "data_base64": {"type": "string"}, **_INST}}),
    "queue_status": (t_queue_status, "ComfyUI queue (running and waiting) and free GPU memory.",
                     {"type": "object", "properties": {**_INST}}),
    "pin_run": (t_pin_run, "Pin one past run as a named template (ComfyUI loses its history on "
                "restart, a template stays).",
                {"type": "object", "required": ["name", "prompt_id"], "properties": {
                    "name": {"type": "string"}, "prompt_id": {"type": "string"}, **_INST}}),
}


# ── JSON-RPC (MCP Streamable HTTP без SSE: каждый POST — один JSON-ответ) ───────────────────────────────────────
def handle(con: sqlite3.Connection, msg: dict, who: str, public_base: str) -> dict | None:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if mid is None:                                   # уведомления (initialized, cancelled) — без ответа
        return None
    if method == "initialize":
        return ok({"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "aipossum-comfyui", "version": "1"},
                   "instructions": "ComfyUI of AIPossum Manager: list_workflows → describe_workflow → run_workflow "
                                   "(params/batch) → get_results(wait_s). A workflow must have run successfully "
                                   "at least once in the ComfyUI interface; if it is not runnable, see recent_runs."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in TOOLS.items()]})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"no such tool: {name}"}}
        t0 = time.monotonic()
        try:
            c = Comfy(con, args.get("instance"), public_base)
            out = TOOLS[name][0](c, args)
            content = out if isinstance(out, list) else [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]
            log.info("comfy mcp %s %s ok %.1fs", who, name, time.monotonic() - t0)
            return ok({"content": content, "isError": False})
        except ToolError as e:
            log.info("comfy mcp %s %s: %s", who, name, e)
            return ok({"content": [{"type": "text", "text": str(e)}], "isError": True})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method {method} is not supported"}}
