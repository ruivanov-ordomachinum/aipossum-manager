# llama.cpp (llama-server) для DGX Spark / GB10 (sm_121, CUDA 13, arm64). Сборка — scripts/spark/build-llamacpp.sh.
# Статическая сборка без curl (ggml-rpc-server — для будущего режима «модель на два узла») (веса скачивает агент), ENTRYPOINT llama-server — как ждёт окружение llama.cpp:* (CP).
ARG CUDA_VERSION=13.0.0
FROM nvidia/cuda:${CUDA_VERSION}-devel-ubuntu24.04 AS build
ARG LLAMA_REF=b11870
ARG JOBS=3
RUN apt-get update && apt-get install -y --no-install-recommends git cmake build-essential ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone --depth 1 --branch "${LLAMA_REF}" https://github.com/ggml-org/llama.cpp.git .
# libcuda.so.1 на этапе сборки — заглушка из toolkit (реальная приходит с драйвером через CDI)
RUN cmake -B build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=121 -DGGML_NATIVE=OFF -DGGML_RPC=ON \
      -DBUILD_SHARED_LIBS=OFF -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
      -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS="-Wl,-rpath-link,/usr/local/cuda/lib64/stubs" \
      -DCMAKE_LIBRARY_PATH=/usr/local/cuda/lib64/stubs \
    && cmake --build build -j "${JOBS}" --target llama-server ggml-rpc-server \
    && git rev-parse --short HEAD > build/COMMIT

FROM nvidia/cuda:${CUDA_VERSION}-runtime-ubuntu24.04
ARG LLAMA_REF=b11870
# OS_UPGRADE=0 — без apt upgrade (как образы до 2026-11-22; для A/B сравнения скорости)
ARG OS_UPGRADE=1
# + обновления безопасности ОС (openssl, apt, gnupg…), CUDA-пакеты базового образа не трогаем
RUN dpkg-query -W -f '${Package}\n' | grep -E '^(cuda|libcu|libnccl|libcudnn|libnvjitlink|libnpp)' | xargs -r apt-mark hold >/dev/null \
    && apt-get update && { [ "$OS_UPGRADE" = 0 ] || apt-get -y upgrade; } && apt-get install -y --no-install-recommends libgomp1 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/bin/llama-server /src/build/bin/ggml-rpc-server /app/
COPY --from=build /src/build/COMMIT /app/COMMIT
LABEL org.opencontainers.image.title="dgx-kit llama.cpp gb10" org.opencontainers.image.version="${LLAMA_REF}"
ENV LLAMA_ARG_HOST=0.0.0.0
WORKDIR /app
ENTRYPOINT ["/app/llama-server"]
