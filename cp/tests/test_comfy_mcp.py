"""MCP-сервер ComfyUI для агентов (/mcp на порту прокси): ключи, шаблоны из истории, пакетные запуски, результаты."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import socket
import threading
import time
import uuid

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from dgx_cp.comfy_proxy import create_comfy_app

from .test_comfy_proxy import _model

PROMPT = {
    "3": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 20, "model": ["4", 0]}},
    "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sd.safetensors"}},
    "6": {"class_type": "CLIPTextEncode", "_meta": {"title": "Positive"}, "inputs": {"text": "a cat", "clip": ["4", 1]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "x"}},
}


def wf(wid, *types, models=(), text="a cat", seed=1):
    """Граф интерфейса: узлы с типами, у первого — модели шаблона, у второго — виджеты."""
    nodes = [{"id": i, "type": t, "properties": {}} for i, t in enumerate(types)]
    nodes[0]["properties"] = {"models": [{"name": m} for m in models]}
    nodes[-1]["widgets_values"] = [text, seed]
    return {"id": wid, "nodes": nodes}


TXT = wf("wf-1", "Loader", "KSampler", "SaveImage", "CLIPTextEncode")
NEVER = wf("wf-2", "Loader", "WanSoundImageToVideo", "SaveVideo", "LoadAudio")
PNG = b"\x89PNG\r\n\x1a\nfake"


class Fake:
    def __init__(self):
        self.user = {"workflows/txt2img.json": TXT,
                     "workflows/never run.json": NEVER}
        self.history = {"p1": self._item("p1", PROMPT, {"extra_pnginfo": {"workflow": TXT}})}
        self.queued: list[dict] = []
        self.uploads: list[str] = []

    @staticmethod
    def _item(pid, prompt, extra):
        return {"prompt": [0, pid, prompt, extra, ["9"]],
                "outputs": {"9": {"images": [{"filename": f"{pid}.png", "subfolder": "", "type": "output"}]}},
                "status": {"status_str": "success", "completed": True, "messages": []}}

    def app(self):
        async def userdata(r: Request):
            d = r.query_params.get("dir", "") + "/"
            files = [k[len(d):] for k in self.user if k.startswith(d)]
            return JSONResponse(files) if files else Response(status_code=404)

        async def userfile(r: Request):
            path = r.path_params["f"]
            if r.method == "POST":
                self.user[path] = json.loads(await r.body())
                return JSONResponse(path)
            return JSONResponse(self.user[path]) if path in self.user else Response(status_code=404)

        async def history(r: Request):
            return JSONResponse(self.history)

        async def history_one(r: Request):
            pid = r.path_params["pid"]
            return JSONResponse({pid: self.history[pid]} if pid in self.history else {})

        async def prompt(r: Request):
            b = await r.json()
            if b["prompt"]["6"]["inputs"]["text"] == "bad":
                return JSONResponse({"error": {"message": "bad prompt"}, "node_errors": {"6": "x"}}, status_code=400)
            pid = b.get("prompt_id") or str(uuid.uuid4())
            self.queued.append(b["prompt"])
            self.history[pid] = self._item(pid, b["prompt"], b.get("extra_data") or {})
            return JSONResponse({"prompt_id": pid, "number": len(self.queued), "node_errors": {}})

        async def queue(r: Request):
            return JSONResponse({"queue_running": [], "queue_pending": []})

        async def view(r: Request):
            return Response(PNG, media_type="image/png")

        async def upload(r: Request):
            body = await r.body()                                  # без python-multipart: имя из заголовка части
            name = body.split(b'filename="', 1)[1].split(b'"', 1)[0].decode()
            assert PNG in body and r.headers["content-type"].startswith("multipart/form-data; boundary=")
            self.uploads.append(name)
            return JSONResponse({"name": name, "subfolder": "", "type": "input"})

        async def stats(r: Request):
            return JSONResponse({"system": {"comfyui_version": "0.50.0"}, "devices": [{"vram_free": 50 * 2**30}]})

        return Starlette(routes=[
            Route("/api/userdata", userdata), Route("/api/userdata/{f:path}", userfile, methods=["GET", "POST"]),
            Route("/api/history", history), Route("/api/history/{pid}", history_one),
            Route("/api/prompt", prompt, methods=["POST"]), Route("/api/queue", queue), Route("/api/view", view),
            Route("/api/upload/image", upload, methods=["POST"]), Route("/api/system_stats", stats)])


@pytest.fixture
def fake():
    f = Fake()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(f.app(), lifespan="off", log_config=None, access_log=False))
    th = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    th.start()
    while not server.started:
        time.sleep(0.02)
    f.port = sock.getsockname()[1]
    yield f
    server.should_exit = True
    th.join(timeout=5)


@pytest.fixture
def mcp(app, admin, fake):
    _model(app, fake.port)
    key = admin.post("/api/v1/access-keys", json={"name": "mcp agent"}).json()["key"]
    with TestClient(create_comfy_app(app)) as c:
        c.headers["authorization"] = f"Bearer {key}"
        n = iter(range(1, 10_000))

        def rpc(method, params=None):
            r = c.post("/mcp", json={"jsonrpc": "2.0", "id": next(n), "method": method, "params": params or {}})
            assert r.status_code == 200, r.text
            return r.json()

        def tool(tool_name, **args):
            res = rpc("tools/call", {"name": tool_name, "arguments": args})["result"]
            return res, (json.loads(res["content"][0]["text"]) if not res["isError"] else res["content"][0]["text"])

        c.rpc, c.tool = rpc, tool
        yield c


def test_auth_and_protocol(admin, mcp):
    bare = TestClient(mcp.app)
    assert bare.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    bare.cookies.set("dgx_session", admin.cookies["dgx_session"])                # вход в дашборд — не ключ
    assert bare.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    assert mcp.get("/mcp").status_code == 405
    init = mcp.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})["result"]
    assert init["protocolVersion"] == "2025-03-26" and "tools" in init["capabilities"]
    assert mcp.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    names = {t["name"] for t in mcp.rpc("tools/list")["result"]["tools"]}
    assert {"list_workflows", "describe_workflow", "run_workflow", "get_results", "upload_image"} <= names
    batch = mcp.post("/mcp", json=[{"jsonrpc": "2.0", "id": 7, "method": "ping"},
                                   {"jsonrpc": "2.0", "method": "notifications/initialized"}]).json()
    assert batch == [{"jsonrpc": "2.0", "id": 7, "result": {}}]
    assert mcp.rpc("nope")["error"]["code"] == -32601


def test_workflows_runs_results(mcp, fake):
    _, wfs = mcp.tool("list_workflows")
    assert {w["name"]: w["runnable"] for w in wfs["workflows"]} == {"txt2img": True, "never run": False}
    _, d = mcp.tool("describe_workflow", name="txt2img")
    keys = {i["key"]: i for i in d["inputs"]}
    assert keys["6.text"]["title_key"] == "Positive.text" and keys["3.seed"]["value"] == 1
    assert "3.model" not in keys                                                   # связи узлов не параметры
    assert "dgx-templates/txt2img.json" in fake.user                               # шаблон закреплён
    res, err = mcp.tool("describe_workflow", name="never run")
    assert res["isError"] and "Run" in err

    _, run = mcp.tool("run_workflow", name="txt2img", batch=[{"Positive.text": "dog"}, {"6.text": "bird"}], count=2)
    assert run["queued"] == 4 and len(fake.queued) == 4
    assert [p["6"]["inputs"]["text"] for p in fake.queued] == ["dog", "dog", "bird", "bird"]
    assert len({p["3"]["inputs"]["seed"] for p in fake.queued}) == 4               # пачка — разные сиды
    assert fake.queued[0]["3"]["inputs"]["model"] == ["4", 0]
    _, one = mcp.tool("run_workflow", name="txt2img", params={"KSampler.steps": 8})
    assert fake.queued[-1]["3"]["inputs"] == {"seed": 1, "steps": 8, "model": ["4", 0]}  # один запуск — сид шаблона

    for bad, msg in (({"3.model": "x"}, "another node"), ({"Nope.text": 1}, "not in the workflow"),
                     ({"6.nope": 1}, "has no input"), ({"6.text": "bad"}, "rejected")):
        res, err = mcp.tool("run_workflow", name="txt2img", params=bad)
        assert res["isError"] and msg in err, err

    res = mcp.rpc("tools/call", {"name": "get_results",
                                 "arguments": {"prompt_ids": run["prompt_ids"][:2], "inline_images": 1}})["result"]
    out = json.loads(res["content"][0]["text"])
    assert [r["status"] for r in out["results"]] == ["success", "success"]
    url = out["results"][0]["files"][0]["url"]
    assert url.startswith("https://testserver/comfy/api/view?filename=") and "_q" not in out["results"][0]["files"][0]
    assert res["content"][1] == {"type": "image", "data": base64.b64encode(PNG).decode(), "mimeType": "image/png"}
    assert len(res["content"]) == 2
    _, unknown = mcp.tool("get_results", prompt_ids=["zzz"])
    assert unknown["results"][0]["status"] == "unknown"


def test_upload_pin_queue_instance(app, mcp, fake):
    _, up = mcp.tool("upload_image", filename="ref.png", data_base64=base64.b64encode(PNG).decode())
    assert up["image"] == "ref.png" and fake.uploads == ["ref.png"]
    res, err = mcp.tool("upload_image", filename="../x.png", data_base64="AA==")
    assert res["isError"]
    _, pin = mcp.tool("pin_run", name="cats/v2", prompt_id="p1")
    assert pin["pinned"] == "cats/v2" and fake.user["dgx-templates/cats/v2.json"]["prompt"] == PROMPT
    _, wfs = mcp.tool("list_workflows")
    assert {"name": "cats/v2", "runnable": True, "pinned": True, "nodes": 4} in wfs["workflows"]
    _, q = mcp.tool("queue_status")
    assert q["vram_free_gib"] == 50.0 and q["comfyui"] == "0.50.0"
    res, err = mcp.tool("queue_status", instance="other")
    assert res["isError"] and "not found" in err
    _model(app, fake.port, name="comfy2")                                           # два запущенных — нужен instance
    res, err = mcp.tool("queue_status")
    assert res["isError"] and "instance" in err
    assert not mcp.tool("queue_status", instance="comfy2")[0]["isError"]


def test_reasons_recent_and_unsaved(mcp, fake):
    """Случай 2026-12-30: запускали другой, несохранённый граф и граф с ошибкой — причина видна агенту."""
    def run(pid, graph, status="success", messages=()):
        it = fake._item(pid, PROMPT, {"extra_pnginfo": {"workflow": graph}})
        it["status"] = {"status_str": status, "completed": status == "success", "messages": list(messages)}
        fake.history[pid] = it

    login = ["execution_error", {"node_id": "5", "node_type": "OpenAIGPTImageNodeV2", "timestamp": 1_798_650_000_000,
                                 "exception_message": "Unauthorized: Please login first to use this node."}]
    run("u1", wf("wf-2", "Loader", "WanImageToVideo", "SaveVideo"))        # тот же id, что у «never run»: другой шаблон
    run("u2", wf("wf-api", "OpenAIGPTImageNodeV2"), "error", [login])
    _, wfs = mcp.tool("list_workflows")
    never = next(w for w in wfs["workflows"] if w["name"] == "never run")
    assert never["reason"] == "not_run" and "other graphs were run (3)" in never["reason_text"]
    assert [(r["prompt_id"], r["status"]) for r in wfs["unsaved_runs"]] == [("u2", "error"), ("u1", "success")]
    _, rec = mcp.tool("recent_runs", limit=10)
    assert [(r["prompt_id"], r["workflow"], r["saved"]) for r in rec["runs"]] == [
        ("u2", None, False), ("u1", None, False), ("p1", "txt2img", True)]
    assert "comfy.org" in rec["runs"][0]["error"] and rec["runs"][0]["finished_at"].startswith("2026-12-")

    res, err = mcp.tool("pin_run", name="api", prompt_id="u2")
    assert res["isError"] and "only a successful run" in err
    assert mcp.tool("pin_run", name="z-image", prompt_id="u1")[1]["pinned"] == "z-image"
    _, one = mcp.tool("run_workflow", name="z-image")
    row = mcp.tool("recent_runs", limit=100)[1]["runs"][0]
    assert (row["prompt_id"], row["workflow"], row["source"]) == (one["prompt_ids"][0], "z-image", "agent")

    run("n1", NEVER | {"id": "WF-2"}, "error", [["execution_interrupted", {"node_id": "3"}]])  # неуспех — не runnable
    never = next(w for w in mcp.tool("list_workflows")[1]["workflows"] if w["name"] == "never run")
    assert not never["runnable"] and never["reason"] == "run_failed" and "interrupted" in never["reason_text"]
    assert "n1" in mcp.tool("describe_workflow", name="never run")[1]


def test_template_follows_new_ui_run(mcp, fake):
    """Правка и новый Run в интерфейсе обновляют автоматический шаблон; закреплённый вручную не меняется."""
    mcp.tool("describe_workflow", name="txt2img")
    mcp.tool("pin_run", name="fixed", prompt_id="p1")
    new = json.loads(json.dumps(PROMPT))
    new["6"]["inputs"]["text"] = "a fox"
    fake.history["p2"] = fake._item("p2", new, {"extra_pnginfo": {"workflow": TXT}})

    def text(name):
        return next(i["value"] for i in mcp.tool("describe_workflow", name=name)[1]["inputs"] if i["key"] == "6.text")

    assert text("txt2img") == "a fox" and text("fixed") == "a cat"
    fake.history.clear()                                                           # перезапуск ComfyUI
    assert text("txt2img") == "a fox"


def test_match_by_graph_not_only_id(mcp, fake):
    """Шаблоны ComfyUI делят id; «Сохранить как» меняет id того же графа; очистка истории не теряет шаблон."""
    def run(pid, graph, text):
        p = json.loads(json.dumps(PROMPT))
        p["6"]["inputs"]["text"] = text
        fake.history[pid] = fake._item(pid, p, {"extra_pnginfo": {"workflow": graph}})

    a = wf("tpl", "Loader", "KSampler", "SaveImage", "CLIPTextEncode", models=["z.safetensors"])
    b = wf("tpl", "Loader", "KSampler", "SaveImage", "CLIPTextEncode", models=["z_int8.safetensors"])
    fake.user |= {"workflows/z.json": a, "workflows/z int8.json": b}
    run("r1", {**a, "nodes": [*a["nodes"], {"id": 9, "type": "LoraLoader"}]}, "edited")   # правка без сохранения

    def state():
        return {w["name"]: w["runnable"] for w in mcp.tool("list_workflows")[1]["workflows"]}

    assert state() == {"txt2img": True, "never run": False, "z": True, "z int8": False}
    # запустили шаблон, потом сохранили под именем: новый id и новый сид, граф тот же
    run("r2", wf("tpl-3", "Loader", "VAEDecode", "CLIPTextEncode", text="fox", seed=2**40), "fox")
    fake.user["workflows/fox.json"] = wf("new-id", "Loader", "VAEDecode", "CLIPTextEncode", text="fox", seed=2**41)
    fake.user["workflows/dog.json"] = wf("other", "Loader", "VAEDecode", "CLIPTextEncode", text="dog", seed=2**41)
    st = state()
    assert st["fox"] and not st["dog"]
    fake.history.clear()
    assert state() == st                                                            # list_workflows уже закрепил


def test_agents_get_english_texts():
    """Инструменты читают модели и клиенты на любых языках: всё, что уходит агенту, — на английском."""
    import ast
    import inspect

    from dgx_cp import comfy_mcp

    tree = ast.parse(inspect.getsource(comfy_mcp))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and n.body and isinstance(n.body[0], ast.Expr)}
    left = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs and re.search("[а-яё]", n.value, re.I)]
    assert left == []
