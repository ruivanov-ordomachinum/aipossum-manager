# Обновления безопасности ОС поверх готового образа движка, без пересборки самого движка (2026-11-22).
# CUDA/NCCL/cuDNN держим — от них зависят ядра. Пример (llama.cpp):
#   docker build --build-arg BASE=dgx-kit/llamacpp:b12383-gb10 -t dgx-kit/llamacpp:b12383-gb10.1 docker/os-refresh
# Для образов vLLM — docker/vllm-gb10-sec (там ещё и Python-пакеты).
ARG BASE=dgx-kit/llamacpp:b12383-gb10
FROM ${BASE}
ENV DEBIAN_FRONTEND=noninteractive
USER root
RUN set -eux; \
    dpkg-query -W -f '${Package}\n' | grep -E '^(cuda|libcuda|libcu|libnccl|libcudnn|libcublas|libcusparse|libcufft|libcurand|libcusolver|libnvjitlink|libnpp|nsight|libnvinfer|tensorrt)' \
      | xargs -r apt-mark hold >/dev/null; \
    apt-get update; apt-get -y upgrade; apt-get clean; rm -rf /var/lib/apt/lists/*
