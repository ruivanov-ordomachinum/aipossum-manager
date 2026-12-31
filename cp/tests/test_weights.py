"""Библиотека весов: опись от агента, кто использует, скачать заранее, удалить неиспользуемое."""

import json

from dgx_cp.pb import agent_pb2 as pb

from .test_agent_channel import _wait
from .test_models import ORNITH, GiB, Node

HUB = "/home/rend/models/hub"


def _inv(*entries):
    return pb.WeightsInventory(scanned_at_ms=1, entries=[pb.WeightsEntry(**e) for e in entries])


def test_library_flow(admin, app):
    n = Node(admin, app)
    try:
        r = admin.post("/api/v1/weights/scan", json={})
        assert r.status_code == 202 and len(r.json()["operation_ids"]) == 1
        c = n.command()
        assert c.op == pb.Command.WEIGHTS_SCAN and c.weights.roots[0] == "/home/rend/models"
        assert c.weights.cache_dir == HUB
        n.agent.send(weights_inventory=_inv(
            {"path": "/home/rend/models/vllm/ornith-abl-dflash", "kind": "dir", "size_bytes": 21 * GiB, "complete": True},
            {"path": "/home/rend/models/vllm/ornith-dflash2", "kind": "dir", "size_bytes": GiB, "complete": True},
            {"path": f"{HUB}/Qwen--Qwen3-0.6B@main", "kind": "hf", "size_bytes": GiB, "complete": True,
             "repo": "Qwen/Qwen3-0.6B", "revision": "main"},
            {"path": "/home/rend/models/gguf/old.gguf", "kind": "gguf", "size_bytes": 5 * GiB, "complete": True}))
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: len(admin.get("/api/v1/weights").json()["entries"]) == 4)

        m = admin.post("/api/v1/models", json=ORNITH).json()
        lib = {e["path"]: e for e in admin.get("/api/v1/weights").json()["entries"]}
        assert [u["role"] for u in lib["/home/rend/models/vllm/ornith-abl-dflash"]["used_by"]] == ["веса", "шаблон"]
        assert [u["role"] for u in lib["/home/rend/models/vllm/ornith-dflash2"]["used_by"]] == ["драфт"]
        assert lib[f"{HUB}/Qwen--Qwen3-0.6B@main"]["used_by"] == [] and lib[f"{HUB}/Qwen--Qwen3-0.6B@main"]["repo"]

        # используется → 409; нет в описи → 404; viewer/operator не удаляют (admin)
        r = admin.delete("/api/v1/weights", params={"node_id": n.node_id, "path": "/home/rend/models/vllm/ornith-dflash2"})
        assert r.status_code == 409 and r.json()["error"]["details"]["models"] == [m["name"]]
        r = admin.delete("/api/v1/weights", params={"node_id": n.node_id, "path": "/home/rend/models/x"})
        assert r.status_code == 404
        r = admin.delete("/api/v1/weights", params={"node_id": n.node_id, "path": "/home/rend/models/gguf/old.gguf"})
        assert r.status_code == 202, r.text
        c = n.command()
        assert c.op == pb.Command.WEIGHTS_DELETE and c.weights.path == "/home/rend/models/gguf/old.gguf"
        n.agent.send(weights_inventory=_inv(
            {"path": "/home/rend/models/vllm/ornith-abl-dflash", "kind": "dir", "size_bytes": 21 * GiB, "complete": True}))
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: len(admin.get("/api/v1/weights").json()["entries"]) == 1)

        # скачать заранее: тот же путь кэша, что у модели с таким источником; токен — только в команде
        admin.post("/api/v1/hf/tokens", json={"name": "prod", "token": "hf_secret_123"})
        r = admin.post("/api/v1/weights/fetch", json={"source_kind": "hf", "hf": {"repo": "z-lab/Draft", "token_name": "prod"},
                                                      "size_bytes": GiB})
        assert r.status_code == 202, r.text
        assert "hf_secret" not in r.text
        c = n.command()
        assert c.op == pb.Command.WEIGHTS_FETCH and c.weights.fetch.local_path == f"{HUB}/z-lab--Draft@main"
        assert c.weights.fetch.hf_token == "hf_secret_123" and c.weights.fetch.hf_mode == "snapshot"
        r = admin.post("/api/v1/weights/fetch", json={"source_kind": "hf", "hf": {"repo": "z-lab/Draft"}})
        assert r.status_code == 409                                          # уже качается
        assert admin.post("/api/v1/weights/fetch", json={"source_kind": "hf", "hf": {"repo": "../x"}}).status_code == 400
        ops = admin.get("/api/v1/weights").json()["operations"]
        assert ops[0]["kind"] == "weights_fetch" and "hf_secret" not in str(ops)
    finally:
        n.close()


def test_library_lists_downloaded_gguf_files(admin, app):
    con = app.state.db
    con.execute("INSERT INTO node (id, name, status, paired_at_ms, tags) VALUES ('n2','spark-2','online',1,'[]')")
    d = f"{HUB}/org--Coder-GGUF@main"
    con.execute("INSERT INTO weights_entry (node_id, path, kind, size_bytes, scanned_at_ms) VALUES ('n2',?,'hf',1,1)", (d,))
    for i, (p, st) in enumerate([(f"{d}/IQ2_XXS/m-00001-of-00006.gguf", "succeeded"), (f"{d}/x.gguf", "failed"),
                                 (f"{HUB}/gone--X@main/a.gguf", "succeeded")]):
        con.execute("INSERT INTO operation (id, kind, status, payload, created_at_ms) VALUES (?,?,?,?,?)",
                    (f"o{i}", "weights_fetch", st, json.dumps({"node_id": "n2", "fetch": {
                        "path": p, "repo": "org/Coder-GGUF", "size_bytes": 72}}), i))
    g = admin.get("/api/v1/weights").json()["gguf_files"]
    assert [(x["path"], x["node_name"]) for x in g] == [(f"{d}/IQ2_XXS/m-00001-of-00006.gguf", "spark-2")]


def test_library_lists_gguf_inside_snapshot(admin, app):
    """Снимок всего репозитория: пути GGUF берутся из сканирования каталога hub (загрузка была не одним файлом)."""
    con = app.state.db
    con.execute("INSERT INTO node (id, name, status, paired_at_ms, tags) VALUES ('n2','spark-2','online',1,'[]')")
    d = f"{HUB}/org--Coder-GGUF@main"
    files = [f"{d}/IQ2_XXS/m-00001-of-00006.gguf", f"{d}/Q4/m.gguf"]
    con.execute("INSERT INTO weights_entry (node_id, path, kind, size_bytes, complete, repo, scanned_at_ms, gguf_files)"
                " VALUES ('n2',?,'hf',1,1,'org/Coder-GGUF',1,?)", (d, json.dumps(files)))
    con.execute("INSERT INTO operation (id, kind, status, payload, created_at_ms) VALUES ('o1','weights_fetch',"
                "'succeeded',?,1)", (json.dumps({"node_id": "n2", "fetch": {"path": d, "repo": "org/Coder-GGUF"}}),))
    g = admin.get("/api/v1/weights").json()["gguf_files"]
    assert [(x["path"], x["repo"], x["node_name"]) for x in g] == [(p, "org/Coder-GGUF", "spark-2") for p in files]


COMFY = "/home/rend/comfiUI/ComfyUI/models"


def test_comfy_models(admin, app):
    n = Node(admin, app)
    try:
        # каталог: только admin, абсолютный нормализованный; сразу опись узлов с comfy_dir
        assert admin.put("/api/v1/weights/comfy", json={"models_dir": "relative/x"}).status_code == 400
        assert admin.put("/api/v1/weights/comfy", json={"models_dir": "/"}).status_code == 400
        r = admin.put("/api/v1/weights/comfy", json={"models_dir": COMFY + "/"})
        assert r.status_code == 200 and r.json()["models_dir"] == COMFY and len(r.json()["operation_ids"]) == 1
        c = n.command()
        assert c.op == pb.Command.WEIGHTS_SCAN and c.weights.comfy_dir == COMFY
        wan = "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors"
        inv = _inv({"path": f"{COMFY}/diffusion_models/{wan}", "kind": "comfy", "category": "diffusion_models",
                    "size_bytes": 14 * GiB, "complete": True, "format": "safetensors"},
                   {"path": f"{COMFY}/loras/wan/lightx2v.safetensors", "kind": "comfy", "category": "loras",
                    "size_bytes": GiB, "complete": True})
        inv.comfy_workflows.append(pb.ComfyWorkflow(
            name="default/workflows/wan.json", uses=[wan, "wan/lightx2v.safetensors", "wan_2.1_vae.safetensors", "x.pt"],
            models=[pb.ComfyModelRef(name=wan, directory="diffusion_models", url="https://huggingface.co/a/b/resolve/main/x"),
                    pb.ComfyModelRef(name="wan_2.1_vae.safetensors", directory="vae",
                                     url="https://huggingface.co/Comfy-Org/Wan/resolve/main/split_files/vae/wan_2.1_vae.safetensors")]))
        n.agent.send(weights_inventory=inv)
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        assert _wait(lambda: len(admin.get("/api/v1/weights").json()["entries"]) == 2)
        lib = admin.get("/api/v1/weights").json()
        ents = {e["path"]: e for e in lib["entries"]}
        assert ents[f"{COMFY}/diffusion_models/{wan}"]["category"] == "diffusion_models"
        assert ents[f"{COMFY}/loras/wan/lightx2v.safetensors"]["used_in"] == ["default/workflows/wan.json"]
        wf = lib["comfy"]["workflows"][0]
        assert lib["comfy"]["models_dir"] == COMFY and wf["node_name"]
        assert [m["name"] for m in wf["missing"]] == ["wan_2.1_vae.safetensors"] and wf["unknown"] == ["x.pt"]

        # скачать: hf file → ровно <dir>/<категория>/<имя>; mode=file принудительно
        r = admin.post("/api/v1/weights/fetch", json={"source_kind": "hf", "comfy": {"category": "vae"},
                       "hf": {"repo": "Comfy-Org/Wan", "file": "split_files/vae/wan_2.1_vae.safetensors"}})
        assert r.status_code == 202, r.text
        c = n.command()
        assert c.weights.fetch.local_path == f"{COMFY}/vae/wan_2.1_vae.safetensors" and c.weights.fetch.hf_mode == "file"
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        # url (Civitai) без имени файла в пути → нужен filename; ключ в адресе запрещён; токен — по имени
        civ = "https://civitai.com/api/download/models/12345"
        assert admin.post("/api/v1/weights/fetch", json={"source_kind": "url", "comfy": {"category": "loras"},
                          "url": {"url": civ}}).status_code == 400
        assert admin.post("/api/v1/weights/fetch", json={
            "source_kind": "url", "comfy": {"category": "loras", "filename": "a.safetensors"},
            "url": {"url": civ + "?token=abc"}}).status_code == 400
        # токен уходит только своим хостам и только по https (без hosts — только Hugging Face)
        t = admin.post("/api/v1/hf/tokens", json={"name": "civitai", "token": "civ_secret_1"}).json()
        assert t["hosts"] == ["huggingface.co"]

        def with_token(url, name="civitai", **kw):
            return admin.post("/api/v1/weights/fetch", json={"source_kind": "url", **kw,
                                                             "url": {"url": url, "token_name": name}})
        cat = {"comfy": {"category": "loras", "filename": "x.safetensors"}}
        assert with_token(civ, **cat).status_code == 400
        for bad in (["https://civitai.com"], ["civitai.com/api"], ["*.com"], ["a b"]):
            assert admin.patch("/api/v1/hf/tokens/civitai", json={"hosts": bad}).status_code == 400, bad
        r = admin.patch("/api/v1/hf/tokens/civitai", json={"hosts": ["Civitai.com"]})
        assert r.status_code == 200 and r.json()["hosts"] == ["civitai.com"] and "civ_secret" not in r.text
        for url in ("https://evil.example/x.safetensors", civ.replace("https", "http"), "https://civitai.com.evil.example/x",
                    "https://civitai.com:8443/x"):
            for kw in (cat, {}):                       # и для ComfyUI, и для обычных весов
                r = with_token(url, **kw)
                assert r.status_code == 400 and "civ_secret" not in r.text, (url, kw)
        assert admin.post("/api/v1/weights/fetch", json={"source_kind": "hf", "comfy": {"category": "vae"},
                          "hf": {"repo": "a/b", "file": "x.safetensors", "token_name": "civitai"}}).status_code == 400
        assert admin.post("/api/v1/weights/fetch", json={"source_kind": "url", "url": {
            "url": civ + "?token=abc"}}).status_code == 400
        r = admin.post("/api/v1/weights/fetch", json={
            "source_kind": "url", "comfy": {"category": "loras", "filename": "style.safetensors"},
            "url": {"url": civ, "token_name": "civitai"}})
        assert r.status_code == 202, r.text
        assert "civ_secret" not in r.text
        c = n.command()
        assert c.weights.fetch.local_path == f"{COMFY}/loras/style.safetensors" and c.weights.fetch.hf_token == "civ_secret_1"
        n.ack(c.id, pb.CommandAck.ACK_DONE)
        for bad in ({"category": "../x"}, {"category": "vae", "filename": "../../.ssh/authorized_keys"},
                    {"category": "vae", "filename": "notes.txt"}):
            r = admin.post("/api/v1/weights/fetch", json={"source_kind": "hf", "comfy": bad,
                           "hf": {"repo": "a/b", "file": "x.safetensors"}})
            assert r.status_code == 400, (bad, r.text)

        # удалить: файл, упомянутый workflow, — можно (подтверждает UI); команда с comfy_dir
        r = admin.delete("/api/v1/weights", params={"node_id": n.node_id, "path": f"{COMFY}/loras/wan/lightx2v.safetensors"})
        assert r.status_code == 202, r.text
        c = n.command()
        assert c.op == pb.Command.WEIGHTS_DELETE and c.weights.comfy_dir == COMFY
    finally:
        n.close()


def test_comfy_fetch_needs_dir(admin, app):
    n = Node(admin, app)
    try:
        r = admin.post("/api/v1/weights/fetch", json={"source_kind": "hf", "comfy": {"category": "vae"},
                       "hf": {"repo": "a/b", "file": "x.safetensors"}})
        assert r.status_code == 422
    finally:
        n.close()
