# Standalone Homeros Worker image for remote CPU or GPU nodes
FROM python:3.13-slim

ARG ONNXRUNTIME_PACKAGE=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOMEROS_WORKER_HOST=0.0.0.0 \
    HOMEROS_WORKER_PORT=8880 \
    HOMEROS_WORKER_ENGINE=kokoro-onnx \
    HOMEROS_WORKER_MODEL_PATH=/app/models/kokoro-v1.0.onnx \
    HOMEROS_WORKER_VOICES_BIN_PATH=/app/models/voices-v1.0.bin \
    HOMEROS_WORKER_VOICES_DIR=/app/models/voices

RUN apt-get update && apt-get install -y --no-install-recommends \
    espeak-ng \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml /app/pyproject.toml
COPY src /app/src

RUN pip install --no-cache-dir . && \
    if [ -n "$ONNXRUNTIME_PACKAGE" ]; then \
        pip uninstall -y onnxruntime && \
        pip install --no-cache-dir "$ONNXRUNTIME_PACKAGE"; \
    fi

RUN mkdir -p /app/models

EXPOSE 8880

CMD ["sh", "-c", "exec uvicorn homeros_worker.main:app --host \"${HOMEROS_WORKER_HOST:-0.0.0.0}\" --port \"${HOMEROS_WORKER_PORT:-8880}\""]
