# Homeros Project

**Homeros Project** is a self-hosted, open-source document-to-audiobook platform that converts `.epub`, `.pdf`, `.md`, and `.txt` documents into narrated audiobooks using a **Hub-and-Worker architecture**.

It runs out of the box on a single machine with a zero-config local Worker, and scales horizontally across remote CPU, GPU, or lightweight ARM/Linux Workers over HTTP.

## Why Homeros? (Product & Architecture Decisions)

Converting long-form books, technical papers, and scripts into audiobooks on self-hosted hardware exposes four recurring failure modes: LLM-based TTS engines hallucinate or skip sentences, monolithic scripts lose hours of progress on a crash or thermal throttle, heterogeneous home machines sit idle while one node grinds through a book, and choosing a lossy output format upfront forces a full re-synthesis later. Homeros addresses each directly:

- **Hub-and-Worker Engine-Agnostic Contract:** Separating the stateful Hub (SQLite WAL, parsing, scheduling, transcoding) from stateless HTTP Workers behind an `EngineAdapter` interface lets a single machine run out of the box via a local Worker subprocess while allowing GPU workstations, CPU servers, or lightweight ARM nodes to join the pool without sharing a database or message broker.
- **Deterministic Kokoro-82M Default (Zero Hallucination):** Dense technical and literary texts require verbatim narration. Defaulting to `kokoro-onnx` (Kokoro-82M) trades expressive generative improvisation for strict textual fidelity, fast CPU/GPU ONNX inference, and predictable per-chunk latency.
- **Chunk-Level Distributed Dispatch with `voice_hash` Guards:** Persisting work at the sentence-chunk level with timed leases means interrupted jobs resume without redoing finished chunks and failed Workers automatically hand work back to the queue. In distributed mode, the Hub verifies each Worker's SHA-256 `voice_hash` before dispatching so mixed nodes never stitch mismatched voices into the same chapter.
- **Lossless FLAC Masters + On-Demand Export:** Each chapter is assembled once into a 24 kHz mono `.flac` master and ephemeral chunk WAVs are deleted immediately. Users can export and re-download `.mp3`, chapter-marked `.m4b`, or `.wav` at any time via cached `ffmpeg` transcoding without ever re-running TTS inference.

## Key Capabilities

- **Deterministic, Zero-Hallucination TTS (`Kokoro-82M`):** Synthesizes text strictly as written via `kokoro-onnx`, avoiding the text drift and hallucinations common to generative LLM-based speech models.
- **Multi-Format Document Ingestion:** Parses `.epub`, `.pdf`, `.md`, and `.txt` into structured chapters and sentence-bounded chunks, including an **Academic / Multi-column PDF** mode (margin cropping + two-column reading order) and automatic detection of scanned/image-only PDFs.
- **Hub-and-Worker Orchestration:** Supports both **Dedicated** (single Worker) and **Distributed** (multi-Worker chunk fan-out) execution with SHA-256 `voice_hash` consistency guards, lease-based failover, and crash-resilient restart recovery.
- **Lossless Masters & On-Demand Export:** Assembles each chapter into a lossless 24 kHz mono `.flac` master and transcodes on demand (with caching) to `.mp3`, `.m4b` (with chapter markers), or `.wav`.
- **Live Progress UI:** React + TypeScript SPA served directly by the Hub in production, featuring real-time Server-Sent Events (SSE) progress tracking, Worker management, and a filterable Library.

## Architecture

```text
+---------------------------------------------------------------+
|  Homeros Hub (FastAPI + SQLite WAL + React SPA)               |
|  - Document ingestion & sentence chunking                     |
|  - Hybrid chunk dispatcher (Dedicated / Distributed + leases) |
|  - Chapter FLAC assembler & on-demand ffmpeg transcoder       |
|  - REST + SSE API (/api/v1/*) & built web/dist static serving |
+----------------------+-------------------------+--------------+
                       | HTTP (stateless)        | HTTP (stateless)
                       v                         v
        +----------------------------+   +----------------------------+
        | Local Worker (optional)    |   | Remote Worker (CPU/GPU/ARM)|
        | GET  /health               |   | GET  /health               |
        | POST /v1/synthesize -> WAV |   | POST /v1/synthesize -> WAV |
        | EngineAdapter: kokoro-onnx |   | EngineAdapter: kokoro-onnx |
        +----------------------------+   +----------------------------+
```

- **Hub (`hub/`):** Stateful orchestrator backed by SQLite in WAL mode (zero external database or broker dependencies).
- **Worker (`worker/`):** Stateless HTTP service behind an engine-agnostic `EngineAdapter` protocol. Workers advertise their engine, hardware type, and voice catalog (with SHA-256 `voice_hash` fingerprints) on `GET /health` and synthesize one chunk at a time on `POST /v1/synthesize`.
- **Web (`web/`):** React 18 + Vite + TypeScript + Tailwind CSS frontend with three views: **Library**, **Active Queue**, and **Workers**.

## Quickstart

### 1. Download Kokoro-82M Model Weights

Create a `models/` directory in the repository root and place the Kokoro-82M ONNX model and voice bundle inside it:

```bash
mkdir -p models/voices
curl -L -o models/kokoro-v1.0.onnx \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
curl -L -o models/voices-v1.0.bin \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
```

### 2. Run with Docker Compose (Recommended)

```bash
cp .env.example .env
docker compose up --build
```

The Hub starts on `http://localhost:8000` with `HOMEROS_LOCAL_WORKER_ENABLED=true`, runs database migrations automatically on boot, serves the built frontend SPA, and persists data in `./data` while reading weights from `./models`.

### 3. Local Development Setup

**Prerequisites:** Python 3.11+ (3.13 recommended), Node.js 20+, `ffmpeg`, and `espeak-ng`.

```bash
# Install Hub and Worker in editable mode
uv venv .venv --python 3.13
uv pip install --python .venv/bin/python -e "./hub[dev]" -e "./worker[dev]"

# Run database migrations
(cd hub && ../.venv/bin/alembic upgrade head)

# Start the Hub with the local Worker enabled
HOMEROS_LOCAL_WORKER_ENABLED=true \
HOMEROS_WORKER_MODEL_PATH=./models/kokoro-v1.0.onnx \
HOMEROS_WORKER_VOICES_BIN_PATH=./models/voices-v1.0.bin \
HOMEROS_WORKER_VOICES_DIR=./models/voices \
.venv/bin/uvicorn homeros_hub.main:app --host 127.0.0.1 --port 8000
```

For frontend hot-reload during development:

```bash
cd web
npm ci
npm run dev
```

Or build the static SPA so the Hub serves everything on port `8000`:

```bash
cd web && npm ci && npm run build
```

## Connecting Remote Workers

Any machine capable of running Python + ONNX Runtime (GPU workstations, CPU servers, or lightweight ARM/Linux nodes) can join the Hub as a stateless Worker:

```bash
# Using Docker (CPU)
docker build -t homeros-worker ./worker
docker run -d -p 8880:8880 \
  -v "$(pwd)/models:/app/models:ro" \
  homeros-worker

# Using Docker with NVIDIA GPU (onnxruntime-gpu)
docker build --build-arg ONNXRUNTIME_PACKAGE=onnxruntime-gpu -t homeros-worker-gpu ./worker
docker run -d --gpus all -p 8880:8880 \
  -v "$(pwd)/models:/app/models:ro" \
  homeros-worker-gpu
```

For lightweight ARM or thermally constrained devices, you can cap thread counts and add a cooldown pause between chunks:

```bash
OMP_NUM_THREADS=2 \
ONNXRUNTIME_NUM_THREADS=2 \
HOMEROS_WORKER_THERMAL_DELAY_SECONDS=0.5 \
HOMEROS_WORKER_ENGINE=kokoro-onnx \
HOMEROS_WORKER_MODEL_PATH=./models/kokoro-v1.0.onnx \
HOMEROS_WORKER_VOICES_BIN_PATH=./models/voices-v1.0.bin \
HOMEROS_WORKER_VOICES_DIR=./models/voices \
uvicorn homeros_worker.main:app --host 0.0.0.0 --port 8880
```

Once a remote Worker is running, open the **Workers** tab in the Hub UI and register its URL (e.g. `http://192.168.1.50:8880`).

### Adding Custom Voicepacks

Drop pre-built `.bin` or `.pt` voicepack files into the Worker's `HOMEROS_WORKER_VOICES_DIR` (default `./models/voices`). The Worker discovers them automatically, computes a deterministic SHA-256 `voice_hash`, sanitizes raw float32 tensors if needed, and advertises them on `/health`. In **Distributed** mode, the Hub only dispatches chunks to Workers whose `voice_hash` matches the selected voice exactly.

## Roadmap

- In-browser audiobook player with chapter navigation and playback progress persistence.
- Additional TTS `EngineAdapter` backends beyond `kokoro-onnx`.
- Optional OCR preprocessing pipeline for scanned PDFs.

## Contributing & Verification

Run the full lint, typecheck, build, and test suite before opening a pull request:

```bash
./scripts/check.sh
```

This runs `ruff check`, `ruff format --check`, `pytest hub/tests worker/tests`, and `npm run build` + `npm test` in `web/`.

## License

MIT — see [LICENSE](LICENSE).
