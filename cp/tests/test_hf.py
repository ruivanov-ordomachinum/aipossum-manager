"""Веса из Hugging Face / URL: токены (шифрование), состав репозитория, путь кэша, снапшот для агента."""

import json
import math
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from dgx_cp.hf import Cipher, select_files
from dgx_cp.models import get_model, model_spec

from .test_llamacpp import SWIFT
from .test_models import ORNITH, GiB

SIB = [
    {"rfilename": ".gitattributes", "size": 1},
    {"rfilename": "config.json", "size": 700},
    {"rfilename": "model-00001-of-00002.safetensors", "size": 5, "lfs": {"size": 5 * GiB, "sha256": "a" * 64}},
    {"rfilename": "model-00002-of-00002.safetensors", "size": 5, "lfs": {"size": 3 * GiB, "sha256": "b" * 64}},
    {"rfilename": "pytorch_model.bin", "size": 5, "lfs": {"size": 8 * GiB, "sha256": "c" * 64}},
    {"rfilename": "original/consolidated.pth", "size": 5, "lfs": {"size": 8 * GiB, "sha256": "d" * 64}},
    {"rfilename": "q4/m-Q4_K_M-00001-of-00002.gguf", "size": 5, "lfs": {"size": 2 * GiB, "sha256": "e" * 64}},
    {"rfilename": "q4/m-Q4_K_M-00002-of-00002.gguf", "size": 5, "lfs": {"size": 1 * GiB, "sha256": "f" * 64}},
    {"rfilename": "m-Q8_0.gguf", "size": 5, "lfs": {"size": 4 * GiB, "sha256": "0" * 64}},
]


@pytest.fixture
def fake_hf(monkeypatch):
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("Authorization")))
            if "/api/models/org/private" in self.path and self.headers.get("Authorization") != "Bearer hf_secret_123":
                self.send_response(401)
                self.end_headers()
                return
            if self.path.endswith("/resolve/c0ffee/config.json"):
                body = json.dumps({"architectures": ["Qwen3ForCausalLM"], "model_type": "qwen3",
                                   "vocab_size": 151936, "hidden_size": 4096, "secret": "x"}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            if "/api/models/org/" not in self.path:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps({"sha": "c0ffee", "siblings": SIB, "gated": False}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HF_ENDPOINT", f"http://127.0.0.1:{srv.server_port}")
    yield seen
    srv.shutdown()


def test_select_files():
    snap = [s["rfilename"] for s in select_files(SIB, "snapshot", None)]
    assert "config.json" in snap and "model-00002-of-00002.safetensors" in snap
    assert "pytorch_model.bin" not in snap and "original/consolidated.pth" not in snap and ".gitattributes" not in snap
    shards = [s["rfilename"] for s in select_files(SIB, "file", "q4/m-Q4_K_M-00001-of-00002.gguf")]
    assert shards == ["q4/m-Q4_K_M-00001-of-00002.gguf", "q4/m-Q4_K_M-00002-of-00002.gguf"]
    assert [s["rfilename"] for s in select_files(SIB, "file", "m-Q8_0.gguf")] == ["m-Q8_0.gguf"]


def test_cipher_binds_name():
    c = Cipher(b"k" * 32)
    blob = c.seal("main", "hf_abc")
    assert "hf_abc" not in blob and c.open("main", blob) == "hf_abc"
    with pytest.raises(Exception):  # noqa: B017 — InvalidTag: шифртекст привязан к имени
        c.open("other", blob)


def test_tokens_crud_and_secrecy(admin, app):
    r = admin.post("/api/v1/hf/tokens", json={"name": "prod", "token": "hf_secret_123"})
    assert r.status_code == 201, r.text
    assert "token" not in r.json() and admin.post("/api/v1/hf/tokens", json={"name": "prod", "token": "hf_x1234567"}
                                                  ).status_code == 409
    assert [t["name"] for t in admin.get("/api/v1/hf/tokens").json()] == ["prod"]
    row = app.state.db.execute("SELECT secret_cipher FROM hf_token WHERE name='prod'").fetchone()
    assert "hf_secret_123" not in row[0]
    m = admin.post("/api/v1/models", json={**ORNITH, "weights": {"source_kind": "hf", "hf": {
        "repo": "org/private", "token_name": "prod"}, "size_bytes": 8 * GiB}}).json()
    assert m["weights"]["hf"]["token_name"] == "prod"
    assert admin.delete(f"/api/v1/hf/tokens/{r.json()['id']}").status_code == 409     # используется моделью
    admin.delete(f"/api/v1/models/{m['id']}")
    assert admin.delete("/api/v1/hf/tokens/prod").status_code == 204


def test_resolve(admin, fake_hf):
    r = admin.get("/api/v1/hf/resolve", params={"repo": "org/public"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["commit"] == "c0ffee" and b["size_bytes"] == 8 * GiB + 700 and b["has_safetensors"]
    assert len(b["gguf"]) == 3 and fake_hf[-1][1] is None                       # анонимно
    assert b["config"] == {"architectures": ["Qwen3ForCausalLM"], "model_type": "qwen3", "vocab_size": 151936,
                           "hidden_size": 4096}
    r = admin.get("/api/v1/hf/resolve", params={"repo": "org/private"})
    assert r.status_code == 422 and "токен" in r.json()["error"]["message"]
    admin.post("/api/v1/hf/tokens", json={"name": "prod", "token": "hf_secret_123"})
    r = admin.get("/api/v1/hf/resolve", params={"repo": "org/private", "token_name": "prod", "mode": "file",
                                                 "file": "m-Q8_0.gguf"})
    assert r.status_code == 200 and r.json()["size_bytes"] == 4 * GiB
    assert admin.get("/api/v1/hf/resolve", params={"repo": "nope/x"}).status_code == 422
    assert admin.get("/api/v1/hf/resolve", params={"repo": "../etc"}).status_code == 400


def test_hf_snapshot_spec(admin, app):
    admin.post("/api/v1/hf/tokens", json={"name": "prod", "token": "hf_secret_123"})
    r = admin.post("/api/v1/models", json={**ORNITH, "name": "qwen", "weights": {
        "source_kind": "hf", "hf": {"repo": "Qwen/Qwen3-8B", "revision": "c0ffee", "token_name": "prod"},
        "size_bytes": 16 * GiB}})
    assert r.status_code == 201, r.text
    w = r.json()["weights"]
    assert w["hf"]["mode"] == "snapshot" and w["cache_path"] == "/home/rend/models/hub/Qwen--Qwen3-8B@c0ffee"
    spec = model_spec(app.state.db, get_model(app.state.db, "qwen"), 18001, app.state.cipher)
    assert spec.weights.local_path == w["cache_path"] and spec.weights.hf_token == "hf_secret_123"
    assert spec.weights.hf_repo == "Qwen/Qwen3-8B" and spec.weights.hf_mode == "snapshot"
    assert (w["cache_path"], True) in [(x.source, x.read_only) for x in spec.mounts]
    assert model_spec(app.state.db, get_model(app.state.db, "qwen"), 18001).weights.hf_token == ""
    # шаблон чата из каталога другой модели монтируется отдельным файлом (ro)
    assert ("/home/rend/models/vllm/ornith-abl-dflash/chat_template-sharp.jinja", True) in \
        [(x.source, x.read_only) for x in spec.mounts]
    bad = admin.post("/api/v1/models", json={**ORNITH, "name": "q2", "chat_template": "/etc/t.jinja"})
    assert bad.status_code == 400 and "chat_template" in bad.json()["error"]["message"]


def test_hf_gguf_and_url(admin, app):
    r = admin.post("/api/v1/models", json={**SWIFT, "weights": {"source_kind": "hf", "hf": {
        "repo": "org/public", "file": "q4/m-Q4_K_M-00001-of-00002.gguf"}, "size_bytes": 3 * GiB}})
    assert r.status_code == 201, r.text
    assert r.json()["weights"]["hf"]["mode"] == "file"
    spec = model_spec(app.state.db, get_model(app.state.db, "swift"), 18002)
    assert spec.weights.local_path == "/home/rend/models/hub/org--public@main/q4/m-Q4_K_M-00001-of-00002.gguf"
    assert [x.source for x in spec.mounts] == ["/home/rend/models/hub/org--public@main/q4"]
    bad = admin.post("/api/v1/models", json={**SWIFT, "name": "s2", "weights": {"source_kind": "hf", "hf": {
        "repo": "org/public", "mode": "snapshot"}}})
    assert bad.status_code == 400
    r = admin.post("/api/v1/models", json={**SWIFT, "name": "s3", "weights": {"source_kind": "url", "url": {
        "url": "https://example.com/files/m.gguf", "sha256": "a" * 64}, "size_bytes": GiB}})
    assert r.status_code == 201, r.text
    p = r.json()["weights"]["cache_path"]
    assert p.startswith("/home/rend/models/hub/url/") and p.endswith("/m.gguf")
    spec = model_spec(app.state.db, get_model(app.state.db, "s3"), 18003)
    assert spec.weights.url.endswith("/m.gguf") and spec.weights.sha256 == "a" * 64


def test_cache_dir_must_be_allowed(admin, app):
    app.state.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('weights_cache_dir', '/srv/w')")
    r = admin.post("/api/v1/models", json={**ORNITH, "weights": {"source_kind": "hf", "hf": {"repo": "a/b"}}})
    assert r.status_code == 422 and "weights_cache_dir" in r.json()["error"]["message"]


def test_speculative_draft_from_hf(admin, app):
    admin.post("/api/v1/hf/tokens", json={"name": "prod", "token": "hf_secret_123"})
    spec = {"num_speculative_tokens": 4, "draft": {"source_kind": "hf", "size_bytes": GiB, "hf": {
        "repo": "z-lab/Ornith-DFlash", "token_name": "prod", "file": "x"}, "junk": 1}}
    r = admin.post("/api/v1/models", json={**ORNITH, "speculative": spec})
    assert r.status_code == 201, r.text
    m = r.json()
    d = m["speculative"]["draft"]
    assert d["hf"] == {"repo": "z-lab/Ornith-DFlash", "token_name": "prod", "revision": "main", "mode": "snapshot"}
    assert d["cache_path"] == "/home/rend/models/hub/z-lab--Ornith-DFlash@main" and "junk" not in d
    assert m["budget_bytes"] == 21 * GiB + GiB + ORNITH["kv_cache_bytes"] + \
        int(app.state.db.execute("SELECT value FROM settings WHERE key='engine_overhead_bytes_vllm'").fetchone()[0])
    s = model_spec(app.state.db, get_model(app.state.db, m["id"]), 18001, app.state.cipher)
    assert json.loads(s.speculative_json) == {"num_speculative_tokens": 4, "model": d["cache_path"]}
    assert s.draft_weights.hf_repo == "z-lab/Ornith-DFlash" and s.draft_weights.hf_token == "hf_secret_123"
    assert s.draft_weights.local_path == d["cache_path"] and s.draft_weights.hf_mode == "snapshot"
    assert (d["cache_path"], True) in [(x.source, x.read_only) for x in s.mounts]
    # токен драфта нельзя удалить, пока модель им пользуется
    assert admin.delete("/api/v1/hf/tokens/prod").status_code == 409
    # локальный драфт и MTP
    r = admin.patch(f"/api/v1/models/{m['id']}", json={"speculative": {"draft": {
        "source_kind": "local", "local_path": "/home/rend/models/vllm/ornith-dflash2"}}})
    assert r.status_code == 200, r.text
    s = model_spec(app.state.db, get_model(app.state.db, m["id"]), 18001)
    assert json.loads(s.speculative_json) == {"model": "/home/rend/models/vllm/ornith-dflash2"}
    assert s.draft_weights.source_kind == "local"
    r = admin.patch(f"/api/v1/models/{m['id']}", json={"speculative": {"method": "mtp", "num_speculative_tokens": 2}})
    assert r.status_code == 200, r.text
    s = model_spec(app.state.db, get_model(app.state.db, m["id"]), 18001)
    assert json.loads(s.speculative_json) == {"method": "mtp", "num_speculative_tokens": 2} and not s.HasField("draft_weights")


@pytest.mark.parametrize("spec", [
    {"method": "mtp", "draft": {"source_kind": "local", "local_path": "/home/rend/models/d"}},
    {"draft": {"source_kind": "local", "local_path": "/etc/d"}},
    {"draft": {"source_kind": "url", "url": {"url": "https://x/y"}}},
    {"draft": {"source_kind": "local", "local_path": "/home/rend/models/d"}, "model": "/home/rend/models/d"},
    {"method": "eagle3"},
    {"method": "Bad Method", "model": "/home/rend/models/d"},
    {"num_speculative_tokens": 0, "method": "ngram"},
])
def test_speculative_validation(admin, spec):
    r = admin.post("/api/v1/models", json={**ORNITH, "speculative": spec})
    assert r.status_code == 400, r.text


def test_vllm_jit_defaults(admin, app):
    r = admin.post("/api/v1/models", json={**ORNITH, "name": "jit", "mounts": [
        {"source": "/home/rend/models/fi", "target": "/root/.cache/flashinfer", "read_only": False}],
        "env": {"MAX_JOBS": "4"}})
    assert r.status_code == 201, r.text
    s = model_spec(app.state.db, get_model(app.state.db, "jit"), 18001)
    t = {x.target: x.source for x in s.mounts}
    assert t["/root/.cache/flashinfer"] == "/home/rend/models/fi"          # своё монтирование модели важнее
    assert t["/root/.cache/vllm"] == "/home/rend/.cache/vllm-jit"
    assert dict(s.env) == {"MAX_JOBS": "4", "NVCC_THREADS": "1"}


def test_sampling_defaults(admin, app):
    con = app.state.db
    args = ["--enforce-eager", "--override-generation-config", '{"temperature": 1}']
    r = admin.post("/api/v1/models", json={**ORNITH, "name": "samp", "extra_args": args,
                                           "sampling": {"temperature": 0.7, "top_k": 20, "max_tokens": 4096,
                                                        "reasoning": "off"}})
    assert r.status_code == 201, r.text
    assert r.json()["sampling"] == {"temperature": 0.7, "top_k": 20, "max_tokens": 4096, "reasoning": "off"}
    a = list(model_spec(con, get_model(con, "samp"), 18001).extra_args)
    assert a[0] == "--enforce-eager" and a.count("--override-generation-config") == 1   # ручной флаг заменён
    assert json.loads(a[a.index("--override-generation-config") + 1]) == {"temperature": 0.7, "top_k": 20,
                                                                          "max_new_tokens": 4096}
    assert json.loads(a[a.index("--default-chat-template-kwargs") + 1])["enable_thinking"] is False
    assert admin.patch(f"/api/v1/models/{r.json()['id']}", json={"sampling": {"top_p": 1.5}}).status_code in (400, 422)
    rr = admin.patch(f"/api/v1/models/{r.json()["id"]}", json={"sampling": None})
    assert rr.status_code == 200 and rr.json().get("sampling") is None, rr.text
    assert list(model_spec(con, get_model(con, "samp"), 18001).extra_args) == args             # без sampling — как было


def test_speculative_builtin_dspark(admin, app):
    """DSpark встроен в чекпойнт (Inkling-2-Mini): без draft/model, прочие ключи доходят до --speculative-config."""
    spec = {"method": "dspark", "num_speculative_tokens": 7, "draft_sample_method": "probabilistic"}
    r = admin.post("/api/v1/models", json={**ORNITH, "name": "inkling", "speculative": spec})
    assert r.status_code == 201, r.text
    s = model_spec(app.state.db, get_model(app.state.db, "inkling"), 18001)
    assert json.loads(s.speculative_json) == spec


def test_vllm_gpu_util_from_budget(admin, app):
    """--gpu-memory-utilization = (бюджет + 2 GiB) / память узла: проверка free ≥ util×total новых vLLM проходит
    рядом с другой моделью; значение пользователя в extra_args главнее."""
    con = app.state.db
    con.execute("INSERT INTO node (id, name, status, last_seen_ms, paired_at_ms, tags, mem_total_bytes)"
                " VALUES ('nu','nu','online',1,1,'[]',?)", (128 * GiB,))
    assert admin.post("/api/v1/models", json={**ORNITH, "name": "gu", "extra_args": []}).status_code == 201
    con.execute("UPDATE model SET node_id='nu' WHERE name='gu'")
    m = get_model(con, "gu")
    args = list(model_spec(con, m, 18001).extra_args)
    i = args.index("--gpu-memory-utilization")
    budget = admin.get(f"/api/v1/models/{m['id']}").json()["budget_bytes"]
    assert float(args[i + 1]) == math.ceil((budget + 2 * GiB) / (128 * GiB) * 100) / 100
    assert admin.post("/api/v1/models", json={**ORNITH, "name": "gu2",
                                              "extra_args": ["--gpu-memory-utilization", "0.5"]}).status_code == 201
    con.execute("UPDATE model SET node_id='nu' WHERE name='gu2'")
    assert list(model_spec(con, get_model(con, "gu2"), 18002).extra_args).count("--gpu-memory-utilization") == 1
