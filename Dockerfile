# Stage 1: Build the React + Vite frontend SPA
FROM node:22-slim AS web-builder

WORKDIR /build/web

COPY web/package.json web/package-lock.json ./
RUN npm ci

COPY web/ ./
RUN npm run build


# Stage 2: Python 3.13 runtime with Hub, local Worker, ffmpeg, and espeak-ng
FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOMEROS_HOST=0.0.0.0 \
    HOMEROS_PORT=8000 \
    HOMEROS_DATA_DIR=/app/data \
    HOMEROS_WEB_DIST_DIR=/app/web/dist \
    HOMEROS_LOCAL_WORKER_ENABLED=false \
    HOMEROS_LOCAL_WORKER_ENGINE=kokoro-onnx \
    HOMEROS_WORKER_MODEL_PATH=/app/models/kokoro-v1.0.onnx \
    HOMEROS_WORKER_VOICES_BIN_PATH=/app/models/voices-v1.0.bin \
    HOMEROS_WORKER_VOICES_DIR=/app/models/voices

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    espeak-ng \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY hub/pyproject.toml /app/hub/pyproject.toml
COPY hub/src /app/hub/src
COPY hub/alembic.ini /app/hub/alembic.ini
COPY hub/migrations /app/hub/migrations

COPY worker/pyproject.toml /app/worker/pyproject.toml
COPY worker/src /app/worker/src

RUN pip install --no-cache-dir /app/hub /app/worker

COPY --from=web-builder /build/web/dist /app/web/dist

RUN mkdir -p /app/data /app/models

EXPOSE 8000

CMD ["sh", "-c", "mkdir -p \"$HOMEROS_DATA_DIR\" && (cd /app/hub && alembic upgrade head) && exec uvicorn homeros_hub.main:app --host \"${HOMEROS_HOST:-0.0.0.0}\" --port \"${HOMEROS_PORT:-8000}\""]
