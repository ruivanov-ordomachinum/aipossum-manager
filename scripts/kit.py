#!/usr/bin/env python3
"""Offline (air gap) kit for AIPossum Manager: the installation package and ready models on an external disk.

On a machine with a working system and internet:
    python3 scripts/kit.py export --out /media/user/SSD/dgx-kit --models model-a,model-b
        puts there descriptions of models and engines (manifest.json), weights, drafts, mounts and JIT caches (files/),
        and the installation package with engine images (release.sh --engine …; --no-release leaves it out).
On a clean machine without internet:
    tar -xf <kit>/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh
    python3 <kit>/kit.py import --kit <kit> --start [--client-key client]
        puts weights at the same paths (the home folder is adjusted for another user), registers engines from the loaded
        images (no pull), creates models, publishes them in the gateway and starts them; the gateway key goes to a 0600 file.
Standard library only. The administrator password is read from a file and never shown; keys are not printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = str(Path.home())
CREATE_KEYS = ("name", "display_name", "task", "engine", "quant", "context_length", "n_gpu_layers", "n_parallel",
               "batch_size", "format", "kv_cache_bytes", "kv_cache_dtype", "chat_template", "speculative", "sampling",
               "extra_args", "mounts", "env", "relocation_policy", "protected", "aliases")
VLLM_CACHES = ("~/.cache/flashinfer", "~/.cache/vllm-jit")   # тёплый JIT: без них первый старт vLLM ~20 мин сборки
OFFLINE_ENV = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
SHARD = re.compile(r"^(.*)-\d{5}-of-\d{5}\.gguf$")


class CP:
    def __init__(self, base: str, root: str, pw_file: str | None = None):
        """root — каталог установки: токен выдаёт сам CP (dgx-cp admin-token), пароль admin мог смениться.
        pw_file — войти паролем (CP на другом узле или версия до 0.4.0)."""
        self.base = base.rstrip("/") + "/api/v1"
        d = Path(root).expanduser().resolve()
        if pw_file is None:
            r = subprocess.run([str(d / ".venv/bin/dgx-cp"), "admin-token"], capture_output=True, text=True, check=False,
                               env={**os.environ, "DGX_DATA_DIR": str(d / "data")}) if (d / ".venv/bin/dgx-cp").exists() else None
            if r is not None and r.returncode == 0:
                self.tok = r.stdout.strip()
                return
            pw_file = str(d / "admin.pw")
        pw = Path(pw_file).expanduser().read_text().strip()
        self.tok = self.call("POST", "/auth/login", {"username": "admin", "password": pw}, auth=False)["access_token"]

    def call(self, method: str, path: str, body=None, auth: bool = True, ok404: bool = False):
        h = {"Content-Type": "application/json"}
        if auth:
            h["Authorization"] = f"Bearer {self.tok}"
        req = urllib.request.Request(self.base + path, json.dumps(body).encode() if body is not None else None, h,
                                     method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            detail = e.read().decode(errors="replace")[:500]
            sys.exit(f"FAIL: {method} {path} → {e.code} {detail}")


def say(msg: str) -> None:
    print(msg, flush=True)


def size_of(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink())


def gguf_set(p: Path) -> list[Path]:
    """Файл .gguf → он сам или все шарды того же набора (не весь каталог: рядом могут лежать другие модели)."""
    m = SHARD.match(p.name)
    if not m:
        return [p]
    return sorted(x for x in p.parent.iterdir() if x.name.startswith(m.group(1) + "-") and SHARD.match(x.name))


def model_paths(m: dict, missing: list[str] | None = None) -> list[Path]:
    """Всё, что модель читает с диска узла: веса, драфт, монтирования, абсолютные пути в аргументах, шаблон."""
    out: list[str] = []
    w = m.get("weights") or {}
    out.append(w.get("local_path") or w.get("cache_path") or "")
    d = (m.get("speculative") or {}).get("draft") or {}
    out.append(d.get("local_path") or d.get("cache_path") or "")
    if (m.get("speculative") or {}).get("model"):
        out.append(m["speculative"]["model"])
    out += [x["source"] for x in m.get("mounts") or []]
    out += [a for a in m.get("extra_args") or [] if a.startswith("/")]
    out.append(m.get("chat_template") or "")
    paths: list[Path] = []
    for s in filter(None, out):
        p = Path(s)
        if not p.exists():
            if missing is not None and str(p).startswith("/"):
                missing.append(str(p))
            continue
        paths += gguf_set(p) if p.suffix == ".gguf" else [p]
    return paths


def portable(m: dict) -> dict:
    """model_out → тело POST /models: веса hf/url → local по пути в кэше (офлайн ничего не скачивается)."""
    b = {k: m[k] for k in CREATE_KEYS if m.get(k) not in (None, [], {})}
    w = m.get("weights") or {}
    b["weights"] = {"source_kind": "local", "local_path": w.get("local_path") or w.get("cache_path")}
    if w.get("size_bytes") is not None:
        b["weights"]["size_bytes"] = w["size_bytes"]
    spec = dict(m.get("speculative") or {})
    if spec.get("draft"):
        d = spec["draft"]
        nd = {"source_kind": "local", "local_path": d.get("local_path") or d.get("cache_path")}
        if d.get("size_bytes") is not None:
            nd["size_bytes"] = d["size_bytes"]
        spec["draft"] = nd
    if spec:
        b["speculative"] = spec
    return b


def export(a) -> None:
    out = Path(a.out).expanduser().resolve()
    try:
        (out / "files").mkdir(parents=True, exist_ok=True)
    except PermissionError:
        sys.exit(f"FAIL: no permission to write to {out}. The disk is mounted by root: for ext4 run sudo chown $USER {out.parent}; "
                 "chown does not work on exFAT/NTFS, remount with uid=$(id -u),gid=$(id -g) "
                 "(better format it as ext4: exFAT keeps no symlinks or permissions)")
    if a.manifest_only:
        a.no_release = True
    cp = CP(a.cp, a.dir, a.pw_file)
    every = {m["name"]: m for m in cp.call("GET", "/models")}
    names = [n.strip() for n in a.models.split(",") if n.strip()]
    missing = [n for n in names if n not in every]
    if missing:
        sys.exit(f"FAIL: no such models {missing}; available: {sorted(every)}")
    envs = {f"{e['engine']}:{e['version']}": e for e in cp.call("GET", "/engines")}
    published = cp.call("GET", "/gateway/models")
    models, paths, used_envs, missing = [], [], {}, []
    for n in names:
        m = every[n]
        models.append(portable(m))
        paths += model_paths(m, missing)
        e = envs.get(m["engine"])
        if not e:
            sys.exit(f"FAIL: engine {m['engine']} of model {n} not found")
        used_envs[m["engine"]] = {k: e.get(k) for k in ("engine", "version", "image", "build_ref")}
    if any(k.startswith("vllm:") for k in used_envs) and not a.no_caches:
        paths += [Path(os.path.expanduser(c)) for c in VLLM_CACHES if Path(os.path.expanduser(c)).exists()]
    paths = sorted(set(paths), key=str)
    for x in sorted(set(missing)):
        say(f"   {'not on this machine (checked when importing)' if a.manifest_only else 'WARN: NOT on this machine, will be missing from the kit'}: {x}")
    total = sum(size_of(p) for p in paths)
    free = shutil.disk_usage(out).free
    say(f"== files: {len(paths)} paths, {total / 2**30:.1f} GiB"
        + (", not copied (--manifest-only: the importing machine already has them at the same paths)" if a.manifest_only
           else f" (free on {out}: {free / 2**30:.0f} GiB)"))
    for p in paths:
        say(f"   {p}  ({size_of(p) / 2**30:.2f} GiB)")
    if total > free and not a.manifest_only:
        sys.exit("FAIL: not enough space on the kit disk")
    caches = {Path(os.path.expanduser(c)) for c in VLLM_CACHES}
    sizes = {p: size_of(p) for p in paths}
    for p in [] if a.manifest_only else paths:   # rsync -R: в files/ сохраняется абсолютный путь; повторный запуск докачивает только изменения
        r = subprocess.run(["rsync", "-aR", "--info=progress2", str(p), str(out / "files")])
        if r.returncode in (23, 24) and p in caches:
            # кэш JIT пишут контейнеры от root (файлы 0600): без них кэш просто неполный — дособерётся при старте
            sizes[p] = size_of(out / "files" / str(p).lstrip("/"))
            say(f"   WARN: {p} was not copied completely (files owned by root from containers). To copy all of it run "
                f"sudo chown -R $USER {p} and export again")
        elif r.returncode:
            sys.exit(f"FAIL: rsync {p} → exit code {r.returncode}"
                     + (f"; no permission for some files: sudo chown -R $USER {p}" if r.returncode == 23 else ""))
    pubs = [{"name": g["name"], "model": next(m["name"] for m in every.values() if m["id"] == g["model_id"])}
            for g in published if any(every[n]["id"] == g["model_id"] for n in names)]
    manifest = {"created": time.strftime("%FT%TZ", time.gmtime()), "home": HOME, "models": models,
                "environments": list(used_envs.values()), "gateway": pubs,
                "files": [{"path": str(p), "bytes": sizes[p]} for p in paths]
                + ([{"path": x, "bytes": None} for x in sorted(set(missing))] if a.manifest_only else [])}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    shutil.copy2(__file__, out / "kit.py")
    say(f"== manifest.json: {len(models)} models, engines {sorted(used_envs)}, gateway {[g['name'] for g in pubs]}")
    if a.no_release:
        return
    src = Path(a.src).expanduser()
    args = ["bash", str(src / "scripts/release.sh")]
    for e in used_envs.values():
        args += ["--engine", e["image"]]
    say("== installation package: " + " ".join(args[2:]))
    subprocess.run(args, cwd=src, check=True)
    tars = sorted((src / "dist").glob("dgx-spark-manager-*.tar"), key=lambda p: p.stat().st_mtime)
    for old in out.glob("dgx-spark-manager-*.tar"):
        old.unlink()
    subprocess.run(["rsync", "-a", "--info=progress2", str(tars[-1]), str(out) + "/"], check=True)
    say(f"OK: kit {out}: package {tars[-1].name}, manifest, model files. Check it: kit.py verify --kit {out}")


def remap(s: str, old: str) -> str:
    return HOME + s[len(old):] if old != HOME and (s == old or s.startswith(old + "/")) else s


def remap_all(obj, old: str):
    if isinstance(obj, str):
        return remap(obj, old)
    if isinstance(obj, list):
        return [remap_all(x, old) for x in obj]
    if isinstance(obj, dict):
        return {k: remap_all(v, old) for k, v in obj.items()}
    return obj


def verify(a) -> bool:
    kit = Path(a.kit).expanduser().resolve()
    man = json.loads((kit / "manifest.json").read_text())
    bad = local = 0
    for f in man["files"]:
        if where(kit, man, f) == "kit":
            continue
        if where(kit, man, f) == "node":
            local += 1
            continue
        bad += 1
        got = kit / "files" / f["path"].lstrip("/")
        say(f"   MISMATCH {f['path']}: in the kit {size_of(got) if got.exists() else 'missing'}, "
            f"and {remap(f['path'], man['home'])} on this machine does not have that size either, expected {f['bytes']}")
    tars = list(kit.glob("dgx-spark-manager-*.tar"))
    say(f"{'OK' if not bad else 'FAIL'}: {len(man['files']) - bad}/{len(man['files'])} paths are intact"
        f"{f' ({local} already on this machine)' if local else ''}; installation package: {tars[0].name if tars else 'none'}")
    return not bad


def where(kit: Path, man: dict, f: dict) -> str | None:
    """Где лежит путь из манифеста нужного размера: в комплекте ("kit"), уже на узле ("node") или нигде."""
    got = kit / "files" / f["path"].lstrip("/")
    dst = Path(remap(f["path"], man["home"]))
    if f["bytes"] is None:   # --manifest-only: на узле экспорта пути не было, размер неизвестен — достаточно, что он есть
        return "node" if dst.exists() else None
    if got.exists() and size_of(got) == f["bytes"]:
        return "kit"
    return "node" if dst.exists() and size_of(dst) == f["bytes"] else None


def fix_settings(db: Path, old: str) -> None:
    """Пути по умолчанию в settings (mount_allowed_roots, JIT-кэши vLLM) записаны для /home/rend — под этого пользователя."""
    if old == HOME or not db.exists():
        return
    con = sqlite3.connect(db)
    with con:
        n = con.execute("UPDATE settings SET value=replace(value, ?, ?) WHERE instr(value, ?) > 0",
                        (old + "/", HOME + "/", old + "/")).rowcount
    say(f"   settings: {old} → {HOME} ({n} entries)")


def import_roots(db: Path, old: str) -> list[Path]:
    """Каталоги, куда импорт вправе писать: те же, откуда менеджер разрешает брать модели (mount_allowed_roots), и
    JIT-кэши. Манифест лежит на съёмном диске — без этого он мог бы назвать ~/.ssh или автозапуск."""
    roots = [HOME + "/models", HOME + "/vllm-patches", *(os.path.expanduser(c) for c in VLLM_CACHES)]
    if db.exists():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            r = con.execute("SELECT value FROM settings WHERE key='mount_allowed_roots'").fetchone()
        finally:
            con.close()
        roots += [remap(x.strip().rstrip("/"), old) for x in (r[0] if r else "").split(",") if x.strip().startswith("/")]
    return [Path(r).resolve() for r in roots]


def check_target(dst: Path, roots: list[Path]) -> None:
    real = dst.resolve()          # и симлинки: сам путь может лежать в ~/models, а вести в другое место
    if ".." in dst.parts or not dst.is_absolute() or not any(real == r or r in real.parents for r in roots):
        sys.exit(f"FAIL: the manifest wants to write {dst}"
                 + (f" (really {real})" if real != dst else "") + ", outside the model folders. If you trust this kit, "
                 "add the folder to the manager's mount_allowed_roots setting. Allowed: " + ", ".join(map(str, roots)))


def wait(fn, what: str, timeout: int) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = fn()
        if r is True:
            return
        if isinstance(r, str):
            sys.exit(f"FAIL: {what}: {r}")
        time.sleep(5)
    sys.exit(f"FAIL: {what}: not finished within {timeout} s")


def do_import(a) -> None:
    kit = Path(a.kit).expanduser().resolve()
    man = json.loads((kit / "manifest.json").read_text())
    old = man["home"]
    if not re.fullmatch(r"(/[A-Za-z0-9_][\w.-]*)+", old):
        sys.exit(f"FAIL: the manifest has a wrong home folder: {old!r}")
    if not verify(a):
        sys.exit("FAIL: the kit is damaged or was not copied completely")
    db = Path(a.dir).expanduser() / "data/registry.sqlite"
    roots = import_roots(db, old)
    for f in man["files"]:
        if where(kit, man, f) == "kit":
            check_target(Path(remap(f["path"], old)), roots)
    say("== model files → this machine" + (f" (home folder {old} → {HOME})" if old != HOME else ""))
    for f in man["files"]:
        src, dst = kit / "files" / f["path"].lstrip("/"), Path(remap(f["path"], old))
        if where(kit, man, f) != "kit":
            say(f"   {dst} is already here")
            continue
        check_target(dst, roots)          # ещё раз: предыдущий путь комплекта мог принести симлинк
        dst.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["rsync", "-a", "--info=progress2", str(src) + ("/" if src.is_dir() else ""), str(dst)])
        if r.returncode in (23, 24) and dst in {Path(os.path.expanduser(c)) for c in VLLM_CACHES}:
            # на узле уже был кэш от контейнеров (root): модели стартуют и так, кэш дособерётся
            say(f"   WARN: {dst}: part of the cache was not written (folders owned by root from earlier containers); "
                f"for all of it run sudo chown -R $USER {dst} and import again")
        elif r.returncode:
            sys.exit(f"FAIL: rsync → {dst}: exit code {r.returncode}"
                     + (f"; no permission: sudo chown -R $USER {dst}" if r.returncode == 23 else ""))
    fix_settings(db, old)
    cp = CP(a.cp, a.dir, a.pw_file)
    nodes = [n for n in cp.call("GET", "/nodes") if n["status"] == "online"]
    if not nodes:
        sys.exit("FAIL: no nodes online, did install.sh finish? journalctl --user -u dgx-agent")
    node_ids = [n["id"] for n in nodes]
    say("== engines (images are already loaded by install.sh, no pull)")
    for e in man["environments"]:
        path = f"/engines/{e['engine']}/{e['version']}"
        cur = cp.call("GET", path, ok404=True)
        if cur and set(node_ids) <= set(cur.get("nodes") or []):
            say(f"   {e['engine']}:{e['version']} is already installed")
            continue
        cp.call("POST", path + "/install", {"node_ids": node_ids, "image": e["image"], "source": "build",
                                            **({"build_ref": e["build_ref"]} if e.get("build_ref") else {})})

        def ready(path=path):
            r = cp.call("GET", path)
            if r.get("failed"):
                return json.dumps(r["failed"], ensure_ascii=False)
            return set(node_ids) <= set(r.get("nodes") or [])
        wait(ready, f"engine {e['engine']}:{e['version']}", 900)
        say(f"   {e['engine']}:{e['version']} ✓ ({e['image']})")
    say("== models")
    have = {m["name"]: m for m in cp.call("GET", "/models")}
    for b in man["models"]:
        b = remap_all(b, old)
        if b["engine"].startswith("vllm:"):
            b["env"] = {**OFFLINE_ENV, **(b.get("env") or {})}
        if b["name"] in have:
            say(f"   {b['name']} already exists, left alone")
            continue
        have[b["name"]] = cp.call("POST", "/models", b)
        say(f"   {b['name']} created")
    for g in man["gateway"]:
        cp.call("POST", "/gateway/models", {"model_id": have[g["model"]]["id"], "name": g["name"]})
        say(f"   gateway: {g['name']} → {g['model']}")
    if a.client_key:
        keyfile = Path(a.dir).expanduser() / f"{a.client_key}.key"
        if keyfile.exists():
            say(f"   gateway key: {keyfile} already exists")
        else:
            r = cp.call("POST", "/gateway/keys", {"name": a.client_key, "scopes": []})
            fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(r["key"] + "\n")
            say(f"   gateway key '{a.client_key}' written to {keyfile} (0600), paste it into the settings of your client application")
    if not a.start:
        say("OK: models created; start them in the dashboard or with kit.py import … --start")
        return
    say("== starting (one by one: each needs free memory)")
    for b in man["models"]:
        mid = have[b["name"]]["id"]
        if cp.call("GET", f"/models/{mid}")["status"] != "serving":
            cp.call("POST", f"/models/{mid}/start", {})

        seen: set[str] = set()

        def serving(mid=mid, seen=seen):
            m = cp.call("GET", f"/models/{mid}")
            seen.add(m["status"])
            if m["status"] == "error" or (m["status"] in ("stopped", "idle") and seen & {"queued", "loading"}):
                return m.get("error") or m["status"]
            return m["status"] == "serving"
        wait(serving, f"starting {b['name']}", 2400)
        say(f"   {b['name']} serving")
    say("OK: the kit is deployed")


def main() -> None:
    if os.geteuid() == 0:
        sys.exit("FAIL: run without sudo as the user who owns the installation: its admin.pw and ~/ paths are needed")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--out", required=True)
    e.add_argument("--models", required=True, help="model names separated by commas")
    e.add_argument("--cp", default="http://127.0.0.1:8080")
    e.add_argument("--dir", default="~/dgx" if (Path.home() / "dgx/cp.env").exists() else "~/dgx-stage1", help="installation folder")
    e.add_argument("--pw-file", default=None, help="sign in with the password from a file instead of dgx-cp admin-token")
    e.add_argument("--src", default=str(Path(__file__).resolve().parent.parent), help="sources for release.sh")
    e.add_argument("--no-release", action="store_true")
    e.add_argument("--no-caches", action="store_true", help="without the vLLM JIT caches")
    e.add_argument("--manifest-only", action="store_true",
                   help="only the descriptions (a cluster node that already has the weights becomes standalone); no package")
    v = sub.add_parser("verify")
    v.add_argument("--kit", default=str(Path(__file__).resolve().parent))
    i = sub.add_parser("import")
    i.add_argument("--kit", default=str(Path(__file__).resolve().parent))
    i.add_argument("--dir", default="~/dgx", help="installation folder (install.sh --dir)")
    i.add_argument("--cp", default="http://127.0.0.1:8080")
    i.add_argument("--pw-file", default=None, help="sign in with the password from a file instead of dgx-cp admin-token")
    i.add_argument("--start", action="store_true")
    i.add_argument("--client-key", default=None, metavar="NAME", help="create gateway key NAME → <dir>/NAME.key")
    a = ap.parse_args()
    if a.cmd == "export":
        export(a)
    elif a.cmd == "verify":
        sys.exit(0 if verify(a) else 1)
    else:
        do_import(a)


if __name__ == "__main__":
    main()
