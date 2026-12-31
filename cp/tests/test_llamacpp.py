"""llama.cpp (Этап 5): валидация GGUF, снапшот для агента, каталог окружений."""

from dgx_cp.models import get_model, model_spec

from .test_models import GiB

SWIFT = {
    "name": "swift", "task": "chat_completions", "engine": "llama.cpp:gb10",
    "weights": {"source_kind": "local", "size_bytes": 34 * GiB,
                "local_path": "/home/rend/models/gguf/swift/Swift-IQ3_XXS-00001-of-00002.gguf"},
    "context_length": 32768, "kv_cache_bytes": 4 * GiB, "n_parallel": 4, "n_gpu_layers": 999,
    "extra_args": ["--flash-attn", "on"],
}


def test_catalog_has_llamacpp(admin):
    keys = {e["env_id"]: e for e in admin.get("/api/v1/engines").json()}
    assert "llama.cpp:gb10" in str(keys) and "llama.cpp:cuda13" in str(keys)
    assert "llama.cpp:0.0.0" not in str(keys)


def test_create_and_spec(admin, app):
    r = admin.post("/api/v1/models", json=SWIFT)
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["budget_bytes"] == 34 * GiB + 4 * GiB + 1 * GiB          # overhead llama.cpp 1 GiB
    spec = model_spec(app.state.db, get_model(app.state.db, m["id"]), 18001)
    assert spec.n_gpu_layers == 999 and spec.env_key == "llama.cpp:gb10" and spec.image == "dgx-kit/llamacpp:gb10"
    assert [(x.source, x.read_only) for x in spec.mounts] == [("/home/rend/models/gguf/swift", True)]  # каталог шардов


def test_llamacpp_validation(admin):
    dir_only = {**SWIFT["weights"], "local_path": "/home/rend/models/gguf/swift"}
    bad = admin.post("/api/v1/models", json={**SWIFT, "weights": dir_only})
    assert bad.status_code == 400 and ".gguf" in bad.json()["error"]["message"]
    r = admin.post("/api/v1/models", json={**SWIFT, "speculative": {"model": "/home/rend/models/d.gguf"}})
    assert r.status_code == 400                                       # llama.cpp: method = --spec-type
    r = admin.post("/api/v1/models", json={**SWIFT, "extra_args": ["-ngl", "10"]})
    assert r.status_code == 400 and r.json()["error"]["details"]["arg"] == "-ngl"
    m = admin.post("/api/v1/models", json=SWIFT).json()                # PATCH без engine — проверка по движку модели
    r = admin.patch(f"/api/v1/models/{m['id']}", json={"weights": {"source_kind": "local", "local_path": "/home/rend/models/x"}})
    assert r.status_code == 400


def test_draft_file_from_extra_args_is_mounted(admin, app):
    """-md /другой/каталог/draft.gguf: каталог драфта монтируется ro, иначе в контейнере файла нет; вне корней — нет."""
    draft = "/home/rend/models/hub/naz--DFlash2-GGUF@main/DFlash2-Q4_0.gguf"
    m = admin.post("/api/v1/models", json={**SWIFT, "name": "sw-d", "extra_args": [
        "-md", draft, "--spec-type", "draft-dflash", "--mmproj=/home/rend/models/gguf/swift/mmproj.gguf",
        "--lora", "/etc/x.gguf"]}).json()
    spec = model_spec(app.state.db, get_model(app.state.db, m["id"]), 18001)
    assert sorted(x.source for x in spec.mounts) == ["/home/rend/models/gguf/swift",
                                                     "/home/rend/models/hub/naz--DFlash2-GGUF@main"]
    assert all(x.read_only and x.source == x.target for x in spec.mounts)


def test_llamacpp_speculative_draft(admin, app):
    """DFlash2/MTP из формы: CP добавляет -md/--spec-type/n-max/p-min, драфт с HF — файл, агент скачает на узел модели."""
    bad = [{"method": "dflash"}, {"method": "draft-dflash"},                       # нет такого типа; нет драфта
           {"method": "ngram-mod", "draft": {"source_kind": "local", "local_path": "/home/rend/models/d.gguf"}},
           {"method": "draft-dflash", "draft": {"source_kind": "hf", "hf": {"repo": "a/b"}}},   # без файла
           {"method": "draft-dflash", "draft": {"source_kind": "local", "local_path": "/etc/d.gguf"}},
           {"method": "draft-dflash", "n_max": 0, "draft": {"source_kind": "local", "local_path": "/home/rend/models/d.gguf"}}]
    for sp in bad:
        assert admin.post("/api/v1/models", json={**SWIFT, "name": "x", "speculative": sp}).status_code == 400, sp
    sp = {"method": "draft-dflash", "n_max": 5, "p_min": 0.75, "junk": 1,
          "draft": {"source_kind": "hf", "size_bytes": 350635520,
                    "hf": {"repo": "naz/Qwen3.8-Flash-Next-DFlash2-GGUF", "file": "DFlash2-Q4_0.gguf"}}}
    r = admin.post("/api/v1/models", json={**SWIFT, "name": "sw-spec", "speculative": sp})
    assert r.status_code == 201, r.text
    m = r.json()
    assert "junk" not in m["speculative"] and m["budget_bytes"] == 34 * GiB + 350635520 + 4 * GiB + 1 * GiB
    cache = m["speculative"]["draft"]["cache_path"]
    assert cache.endswith("/naz--Qwen3.8-Flash-Next-DFlash2-GGUF@main/DFlash2-Q4_0.gguf")
    s = model_spec(app.state.db, get_model(app.state.db, m["id"]), 18001)
    assert s.extra_args[:8] == ["-md", cache, "--spec-type", "draft-dflash", "--spec-draft-n-max", "5",
                                "--spec-draft-p-min", "0.75"] and s.speculative_json == ""
    dw = s.draft_weights
    assert (dw.source_kind, dw.hf_mode, dw.hf_file, dw.local_path) == ("hf", "file", "DFlash2-Q4_0.gguf", cache)
    import posixpath
    assert posixpath.dirname(cache) in {x.source for x in s.mounts}
    mtp = admin.post("/api/v1/models", json={**SWIFT, "name": "sw-mtp", "speculative": {"method": "draft-mtp"}}).json()
    s = model_spec(app.state.db, get_model(app.state.db, mtp["id"]), 18002)
    assert s.extra_args[:2] == ["--spec-type", "draft-mtp"] and not s.draft_weights.source_kind
