# Тот же vLLM, что в базовом образе, + обновления безопасности (2026-11-22, trivy на .152):
#   ОС — apt upgrade без CUDA/NCCL/cuDNN (их версии держим: от них зависят ядра vLLM и патчи ornith);
#   Python — пакеты с HIGH/CRITICAL, не связанные с ядром vLLM. Сам vllm и torch не меняются.
# Сборка на Spark:  docker build -t dgx-kit/vllm:0.29-gb10.1 docker/vllm-gb10-sec
#   (другая база: --build-arg BASE=…). Затем окружение vllm:0.29-gb10.1 (источник build) и прогон бенчмарка
#   ornith-gate на нём до переключения Flowboard.
ARG BASE=dgx-kit/vllm:0.29-gb10
FROM ${BASE}
# пакеты образа стоят системно (dist-packages, как поставил базовый образ) — PEP 668 обходим так же
ENV DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_BREAK_SYSTEM_PACKAGES=1
RUN set -eux; \
    dpkg-query -W -f '${Package}\n' | grep -E '^(cuda|libcuda|libcu|libnccl|libcudnn|libcublas|libcusparse|libcufft|libcurand|libcusolver|libnvjitlink|libnpp|nsight|libnvinfer|tensorrt)' \
      | xargs -r apt-mark hold >/dev/null; \
    apt-get update; apt-get -y upgrade; apt-get clean; rm -rf /var/lib/apt/lists/*
# версии vllm/torch фиксируются constraints-файлом: обновление соседей не должно их подтянуть
# без -U: пакет ставится, только если установленная версия ниже минимальной (security-only; 2026-12-28 -U поднимал
# lmcache и прочих соседей без нужды). Новые минимумы — по итогам vulncheck.sh. pip — ради свежего
# pip/_vendor/vendor.txt: trivy читает его как установленные certifi/urllib3/msgpack/setuptools.
RUN set -eux; \
    python3 -m pip freeze | grep -iE '^(vllm|torch|torchvision|torchaudio|triton|flashinfer[-_a-z]*|xformers|transformers|tokenizers)==' > /tmp/keep.txt; \
    python3 -m pip install --break-system-packages --no-cache-dir -c /tmp/keep.txt \
      'pip>=26.3.1' 'setuptools>=78.1.1' 'PyJWT>=2.14' 'certifi>=2026.10.18' 'urllib3>=2.8' 'aiohttp>=3.14.4' \
      'msgpack>=1.2.3' 'dnspython>=2.9' 'pyasn1>=0.6.5' 'filelock>=4.2.1' 'uv>=0.13.4' 'pillow>=13' \
      $(python3 -m pip show lmcache >/dev/null 2>&1 && echo 'lmcache>=0.5.6'); \
    python3 -m pip check || true; \
    python3 -c "import vllm, torch; print('vllm', vllm.__version__, 'torch', torch.__version__)"; \
    rm -f /tmp/keep.txt; \
    echo '== копии пакетов вне основного site-packages (trivy видит и их; 2026-12-28 certifi 2026.6.17 остался в 0.29-gb10.1):'; \
    find / -xdev -type d \( -name 'certifi-*.dist-info' -o -name 'msgpack-*.dist-info' -o -name 'urllib3-*.dist-info' \
      -o -name 'setuptools-*.dist-info' -o -name 'certifi-*.egg-info' \) 2>/dev/null | sort || true
