#!/usr/bin/env python3
"""Новый vLLM одной командой: найти версию → pull → слой безопасности → проверка GPU → окружение в CP.

Запуск на узле с CP, из каталога стенда (там admin.pw):
    cd ~/dgx-stage1 && python3 scripts/spark/vllm-update.py                # последний релиз vllm-project/vllm
    python3 scripts/spark/vllm-update.py --tag nightly                     # ночная сборка (для самых новых моделей)
    python3 scripts/spark/vllm-update.py --tag v0.31.0 --node spark-2      # конкретная версия, другой узел
    python3 scripts/spark/vllm-update.py --dry-run                         # только показать, что будет сделано

Шаги:
  1. тег: latest → GitHub releases/latest; nightly → vllm/vllm-openai:nightly; иначе как указан (vX.Y.Z);
  2. docker pull vllm/vllm-openai:<тег> (--no-pull: образ уже загружен, например через docker load на airgap);
  3. docker build docker/vllm-gb10-sec с BASE=<образ> → dgx-kit/vllm:<версия>-gb10.1
     (apt/pip обновления безопасности, vllm/torch не меняются; --no-sec — взять официальный образ как есть);
  4. проверка в контейнере: torch видит GPU (sm_121), vllm импортируется;
  5. POST /engines/vllm/<версия>-gb10.1/install (источник build) на выбранные узлы и ожидание операции.
Дальше: создать модель на новом окружении (Модели → Новая, «Окружение»); для airgap-узлов —
kit.py export с моделью на этом окружении; vulncheck.sh для отчёта по образу.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate2_ornith import login
from gate6_chaos import api

REPO = Path(__file__).resolve().parents[2]
SEC = REPO / "docker" / "vllm-gb10-sec"
GIT = REPO / "docker" / "vllm-git"
UPSTREAM = "vllm/vllm-openai"


def run(*args, check=True, capture=False):
    print("$", " ".join(args), flush=True)
    r = subprocess.run(args, text=True, capture_output=capture, check=False)
    if check and r.returncode:
        raise SystemExit(f"FAIL: {' '.join(args[:3])}… → код {r.returncode}\n{(r.stderr or '')[-2000:]}")
    return r


def latest_release() -> str:
    req = urllib.request.Request("https://api.github.com/repos/vllm-project/vllm/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "dgx-vllm-update"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["tag_name"]


def image_exists(img: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", img], capture_output=True, check=False).returncode == 0


def image_vllm_version(img: str) -> str:
    r = run("docker", "run", "--rm", "--entrypoint", "python3", img, "-c",
            "import vllm; print(vllm.__version__)", capture=True)
    return r.stdout.strip().splitlines()[-1]


def gpu_check(img: str) -> None:
    code = ("import torch, vllm; assert torch.cuda.is_available(), 'CUDA недоступна';"
            "print('vllm', vllm.__version__, 'torch', torch.__version__, 'cuda', torch.version.cuda,"
            " 'sm', torch.cuda.get_device_capability(0), torch.cuda.get_device_name(0))")
    r = run("docker", "run", "--rm", "--gpus", "all", "--entrypoint", "python3", img, "-c", code,
            capture=True, check=False)
    if r.returncode:
        raise SystemExit(f"FAIL: проверка GPU в {img}\n{(r.stderr or r.stdout)[-2000:]}")
    print("  ", r.stdout.strip().splitlines()[-1])


def env_version(tag: str, upstream_version: str) -> str:
    """Имя версии окружения: v0.31.0 → 0.31.0; nightly → nightly-<дата>-<коммит> (по vllm.__version__)."""
    m = re.fullmatch(r"v?(\d+\.\d+(?:\.\d+)?(?:rc\d+)?)", tag)
    if m:
        return m.group(1)
    g = re.search(r"\+g([0-9a-f]{7,})", upstream_version)
    return f"{re.sub(r'[^a-z0-9.]+', '-', tag.lower())}-{time.strftime('%Y%m%d')}" + (f"-{g.group(1)[:7]}" if g else "")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tag", default="latest", help="latest (релиз GitHub) | nightly | vX.Y.Z (по умолчанию latest)")
    p.add_argument("--git", metavar="REF", help="vLLM из коммита/ветки/PR (pull/69762/head) поверх --tag (тогда nightly)")
    p.add_argument("--node", action="append", help="имя или id узла (можно дважды); по умолчанию — первый онлайн")
    p.add_argument("--no-pull", action="store_true", help="образ уже есть локально (airgap: docker load)")
    p.add_argument("--no-sec", action="store_true", help="без слоя безопасности — официальный образ как есть")
    p.add_argument("--rebuild", action="store_true", help="пересобрать слой, даже если образ уже есть")
    p.add_argument("--channel", choices=["stable", "beta", "nightly", "dev"])
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()

    tag = a.tag
    if a.git and tag == "latest":
        tag = "nightly"                                  # ветка свежее релиза — база ближе к ней
    if tag == "latest":
        tag = latest_release()
        print(f"последний релиз vLLM: {tag}")
    base = f"{UPSTREAM}:{tag}"
    channel = a.channel or ("nightly" if "nightly" in tag else "stable")

    tok = login()
    nodes = [n for n in api("GET", "/nodes", tok) or [] if n.get("status") == "online"]
    if a.node:
        pick = [n for n in nodes if n["id"] in a.node or n.get("name") in a.node]
        if len(pick) != len(set(a.node)):
            raise SystemExit(f"FAIL: узлы {a.node} не найдены среди онлайн: {[n.get('name') for n in nodes]}")
    else:
        pick = nodes[:1]
    if not pick:
        raise SystemExit("FAIL: нет онлайн-узлов")
    print("узлы:", ", ".join(f"{n.get('name')} ({n['id'][:8]})" for n in pick))

    if a.dry_run:
        print(f"[dry-run] pull {base}; build слоя {SEC.relative_to(REPO)}; проверка GPU; install на узлы; канал {channel}")
        return

    if not a.no_sec and not (SEC / "Dockerfile").is_file():
        raise SystemExit(f"FAIL: нет {SEC}/Dockerfile (пакет до этой версии без docker/) — обновите установку"
                         " или скопируйте каталог docker/ из исходников; --no-sec — без слоя безопасности")
    if not a.no_pull:
        run("docker", "pull", base)
    elif not image_exists(base):
        raise SystemExit(f"FAIL: {base} нет локально (--no-pull) — docker load сначала")
    if a.git:
        if not (GIT / "Dockerfile").is_file():
            raise SystemExit(f"FAIL: нет {GIT}/Dockerfile — обновите установку")
        short = a.git[:7] if re.fullmatch(r"[0-9a-f]{7,40}", a.git) else \
            re.sub(r"[^a-z0-9.]+", "-", a.git.lower()).strip("-")[:24]
        gimg = f"dgx-kit/vllm-git:{short}"
        if a.rebuild or not image_exists(gimg):
            run("docker", "build", "--pull=false", "--build-arg", f"BASE={base}", "--build-arg", f"REF={a.git}",
                "-t", gimg, str(GIT))
        base = gimg
    upstream_ver = image_vllm_version(base)
    ver = f"git-{short}" if a.git else env_version(tag, upstream_ver)
    print(f"vllm в образе: {upstream_ver} → окружение vllm:{ver}{'' if a.no_sec else '-gb10.1'}")

    if a.no_sec:
        img, version = base, ver
    else:
        img, version = f"dgx-kit/vllm:{ver}-gb10.1", f"{ver}-gb10.1"
        if a.rebuild or not image_exists(img):
            run("docker", "build", "--pull=false", "--build-arg", f"BASE={base}", "-t", img, str(SEC))
        else:
            print(f"{img} уже собран (--rebuild для пересборки)")
    gpu_check(img)

    existing = {e["env_id"]: e for e in api("GET", "/engines", tok) or []}
    if f"vllm:{version}" in existing:
        print(f"окружение vllm:{version} уже есть ({existing[f'vllm:{version}'].get('status')}) — переустановка на узлы")
    body = {"node_ids": [n["id"] for n in pick], "image": img, "source": "build", "channel": channel,
            "build_ref": (f"vllm@{a.git} на {UPSTREAM}:{tag}; " if a.git else "") +
                         (f"{base} + docker/vllm-gb10-sec" if not a.no_sec else base)}
    if api("POST", f"/engines/vllm/{version}/install", tok, body) is None:
        raise SystemExit("FAIL: CP недоступен при установке окружения")
    want, t0, env = set(body["node_ids"]), time.time(), {}
    while time.time() - t0 < 60 * 60:                   # второй узел получает образ копией с первого
        env = api("GET", f"/engines/vllm/{version}", tok) or env
        done = set(env.get("nodes") or []) | {f["node_id"] for f in env.get("failed") or []}
        if want <= done:
            break
        time.sleep(5)
    if env.get("failed") or not want <= set(env.get("nodes") or []):
        raise SystemExit(f"FAIL: установка vllm:{version}: {json.dumps(env.get('failed') or env.get('status'), ensure_ascii=False)[:1500]}")
    print(f"PASS: окружение vllm:{version} установлено на {len(want)} узл. (образ {img}, {time.time() - t0:.0f} с,"
          f" sm {env.get('gpu_capability')})")
    print("Дальше: Модели → новая модель с окружением vllm:" + version +
          "; airgap — kit.py export с этой моделью; отчёт по образу — bash scripts/spark/vulncheck.sh")


if __name__ == "__main__":
    main()
