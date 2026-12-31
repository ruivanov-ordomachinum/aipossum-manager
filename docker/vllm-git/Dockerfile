# vLLM из конкретного коммита / ветки / PR поверх готового образа (для моделей, поддержка которых ещё не в релизе,
# например GigaChat4: PR vllm-project/vllm#69762). Ядра (CUDA) не собираются: VLLM_USE_PRECOMPILED=1 берёт
# скомпилированную часть с wheels.vllm.ai для merge-base коммита, ставится только Python-код ветки.
# Сборка обычно через scripts/spark/vllm-update.py --git REF; вручную:
#   docker build --build-arg BASE=vllm/vllm-openai:nightly --build-arg REF=c0c9083 -t dgx-kit/vllm-git:c0c9083 docker/vllm-git
ARG BASE=vllm/vllm-openai:nightly
FROM ${BASE}
ARG REF
ARG REPO=https://github.com/vllm-project/vllm.git
ENV DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_BREAK_SYSTEM_PACKAGES=1
RUN set -eux; test -n "$REF"; \
    command -v git >/dev/null || { apt-get update; apt-get install -y --no-install-recommends git; rm -rf /var/lib/apt/lists/*; }; \
    git init -q /opt/vllm-src; cd /opt/vllm-src; git remote add origin "$REPO"; \
    git fetch -q --depth 1 origin "$REF" || git fetch -q --filter=blob:none origin; \
    git checkout -q FETCH_HEAD 2>/dev/null || git checkout -q "$REF"; git log -1 --format='vllm src %H %s'
# torch и его CUDA-стек — как в базовом образе (ядра precompiled собраны под него)
RUN set -eux; cd /opt/vllm-src; \
    python3 -m pip freeze | grep -iE '^(torch|torchvision|torchaudio|triton)==' > /tmp/keep.txt; \
    VLLM_USE_PRECOMPILED=1 python3 -m pip install --no-cache-dir -c /tmp/keep.txt .; \
    cd /; python3 -c "import vllm, torch; print('vllm', vllm.__version__, 'torch', torch.__version__)"; \
    rm -rf /opt/vllm-src /tmp/keep.txt
