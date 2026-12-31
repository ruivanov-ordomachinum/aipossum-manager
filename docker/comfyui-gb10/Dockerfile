# ComfyUI для GB10 (DGX Spark, arm64, sm_121) — образ окружения comfyui:<версия> (2026-12-28).
# PyTorch cu130 из официального индекса (колёса aarch64 несут свои CUDA-библиотеки; драйвер — с хоста через CDI).
# Модели, workflows, входы и выходы — с хоста (менеджер монтирует <установка>/models ro, user/input/output rw);
# в образе только код. ComfyUI-Manager (установка узлов из интернета) не ставится: узлы — только своим образом.
#   bash scripts/spark/build-comfyui.sh [тег|commit]
ARG PY=python:3.12-slim
FROM ${PY}
ARG COMFY_REF=master
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu130
# TRITON_CACHE_DIR — в смонтированном с хоста user/ (вне user/default, API userdata его не видит): ядра не
# компилируются заново после каждого перезапуска
ENV DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONUNBUFFERED=1 \
    HOME=/tmp TRITON_CACHE_DIR=/opt/ComfyUI/user/.triton-cache
RUN set -eux; apt-get update; apt-get -y upgrade; \
    # gcc + libc6-dev: Triton собирает свой модуль драйвера CUDA при первом ядре (torch 2.14 зовёт Triton даже в
    # обычном матричном умножении) — без компилятора «Failed to find C compiler» на первом же узле
    apt-get install -y --no-install-recommends git ca-certificates libgl1 libglib2.0-0 ffmpeg gcc libc6-dev; \
    apt-get clean; rm -rf /var/lib/apt/lists/*
RUN set -eux; git clone --filter=blob:none https://github.com/comfyanonymous/ComfyUI /opt/ComfyUI; \
    cd /opt/ComfyUI; git checkout "${COMFY_REF}"; git rev-parse --short HEAD > /opt/ComfyUI/.dgx-commit; \
    rm -rf .git
WORKDIR /opt/ComfyUI
RUN set -eux; pip install -U 'pip>=26.3.1' setuptools wheel; \
    pip install torch torchvision torchaudio --index-url "${TORCH_INDEX}"; \
    grep -viE '^(torch|torchvision|torchaudio)([<>=!~ ]|$)' requirements.txt > /tmp/req.txt; \
    pip install -r /tmp/req.txt; \
    python -c "import torch; print('torch', torch.__version__, 'cuda', torch.version.cuda)"; \
    mkdir -p user input output temp models; chmod 1777 user input output temp
# порт и адрес задаёт агент: --listen <адрес движков узла> --port <порт модели>
ENTRYPOINT ["python", "main.py", "--disable-auto-launch", "--output-directory", "/opt/ComfyUI/output", \
            "--input-directory", "/opt/ComfyUI/input", "--user-directory", "/opt/ComfyUI/user"]
