# Homeros Project

**Homeros Project** is a self-hosted, open-source document-to-audiobook platform that converts `.epub`, `.pdf`, `.md`, and `.txt` documents into narrated audiobooks using a **Hub-and-Worker architecture**.

By default, the Hub runs as a central coordinator/server and dispatches synthesis to remote CPU, GPU, or lightweight ARM/Linux Workers over HTTP. You can also opt in to running a local Worker subprocess on the Hub machine itself for single-machine setups.

## Why Homeros? (Product & Architecture Decisions)

Converting long-form books, technical papers, and scripts into audiobooks on self-hosted hardware exposes four recurring failure modes: LLM-based TTS engines hallucinate or skip sentences, monolithic scripts lose hours of progress on a crash or thermal throttle, heterogeneous home machines sit idle while one node grinds through a book, and choosing a lossy output format upfront forces a full re-synthesis later. Homeros addresses each directly:

- **Hub-and-Worker Engine-Agnostic Contract:** Separating the stateful Hub (SQLite WAL, parsing, scheduling, transcoding) from stateless HTTP Workers behind an `EngineAdapter` interface lets the Hub act as a lightweight coordinator while GPU workstations, CPU servers, or lightweight ARM nodes join the pool without sharing a database or message broker—and still allows enabling a local Worker subprocess on the Hub host when desired.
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
        | Local Worker (opt-in)      |   | Remote Worker (CPU/GPU/ARM)|
        | GET  /health               |   | GET  /health               |
        | POST /v1/synthesize -> WAV |   | POST /v1/synthesize -> WAV |
        | EngineAdapter: kokoro-onnx |   | EngineAdapter: kokoro-onnx |
        +----------------------------+   +----------------------------+
```

- **Hub (`hub/`):** Stateful orchestrator backed by SQLite in WAL mode (zero external database or broker dependencies).
- **Worker (`worker/`):** Stateless HTTP service behind an engine-agnostic `EngineAdapter` protocol. Workers advertise their engine, hardware type, and voice catalog (with SHA-256 `voice_hash` fingerprints) on `GET /health` and synthesize one chunk at a time on `POST /v1/synthesize`.
- **Web (`web/`):** React 18 + Vite + TypeScript + Tailwind CSS frontend with three views: **Library**, **Active Queue**, and **Workers**.

## Quickstart

> **Default Hub Behavior (`HOMEROS_LOCAL_WORKER_ENABLED=false`):**
> By default, the Hub starts with `HOMEROS_LOCAL_WORKER_ENABLED=false`—assuming it runs as a central coordinator/server while TTS inference is handled by one or more remote Workers registered in the **Workers** tab. If you want the Hub machine itself to also synthesize audio locally, flip `HOMEROS_LOCAL_WORKER_ENABLED=true` and provide the Kokoro-82M model variables as shown below.

### 1. Download Kokoro-82M Model Weights (Required on Any Machine Running a Worker)

On every machine that will run a Worker (including the Hub host if you enable local Worker mode), create a `models/` directory in the repository root and download the Kokoro-82M ONNX model and voice bundle:

```bash
mkdir -p models/voices
curl -L -o models/kokoro-v1.0.onnx \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
curl -L -o models/voices-v1.0.bin \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
```

### 2. Run with Docker Compose (Recommended)

**Hub only (default — coordinator mode):**

```bash
cp .env.example .env
docker compose up --build
```

The Hub starts on `http://localhost:8000` with `HOMEROS_LOCAL_WORKER_ENABLED=false`, runs database migrations automatically on boot, serves the built frontend SPA, and persists data in `./data`. Connect one or more remote Workers in the **Workers** tab (see [Connecting & Configuring Remote Workers](#connecting--configuring-remote-workers)).

**Hub + Local Worker on the same machine:**

To also run TTS inference on the Hub host, download the Kokoro weights into `./models/` (Step 1), then enable the local Worker in `.env`:

```dotenv
HOMEROS_LOCAL_WORKER_ENABLED=true
HOMEROS_LOCAL_WORKER_ENGINE=kokoro-onnx
HOMEROS_WORKER_ENGINE=kokoro-onnx
HOMEROS_WORKER_MODEL_PATH=/app/models/kokoro-v1.0.onnx
HOMEROS_WORKER_VOICES_BIN_PATH=/app/models/voices-v1.0.bin
HOMEROS_WORKER_VOICES_DIR=/app/models/voices
```

Then start the stack (note that `docker-compose.yml` mounts `./models:/app/models:ro` and wires the `/app/models/...` paths into the container automatically):

```bash
docker compose up --build
```

Alternatively, you can launch the optional standalone `remote-worker` container alongside the Hub with:

```bash
docker compose --profile remote-worker up --build -d
```

### 3. Local Development Setup

**Prerequisites:** Python 3.11+ (3.13 recommended), Node.js 20+, `ffmpeg`, and `espeak-ng`.

```bash
# Install Hub and Worker in editable mode
uv venv .venv --python 3.13
uv pip install --python .venv/bin/python -e "./hub[dev]" -e "./worker[dev]"

# Run database migrations
(cd hub && ../.venv/bin/alembic upgrade head)
```

**Start the Hub in coordinator-only mode (default, `HOMEROS_LOCAL_WORKER_ENABLED=false`):**

```bash
.venv/bin/uvicorn homeros_hub.main:app --host 127.0.0.1 --port 8000
```

**Start the Hub with the local Worker enabled:**

Explicitly set `HOMEROS_WORKER_ENGINE=kokoro-onnx` alongside the model paths so the Worker does not silently fall back to the `mock` engine:

```bash
HOMEROS_LOCAL_WORKER_ENABLED=true \
HOMEROS_LOCAL_WORKER_ENGINE=kokoro-onnx \
HOMEROS_WORKER_ENGINE=kokoro-onnx \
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

## Connecting & Configuring Remote Workers

Any machine on your local network capable of running Python + ONNX Runtime can join the Hub as a stateless Worker. Each Worker needs a local copy of the Kokoro-82M weights (`kokoro-v1.0.onnx` and `voices-v1.0.bin`) under `./models/`.

### CPU Workers

**Option A — Docker (CPU):**

```bash
docker build -t homeros-worker ./worker
docker run -d --name homeros-worker \
  -p 8880:8880 \
  -v "$(pwd)/models:/app/models:ro" \
  homeros-worker
```

**Option B — Native Python (CPU):**

Install system packages (`espeak-ng` and `libsndfile1` / `libsndfile`), create a Python 3.11+ virtual environment, install the Worker package, and start Uvicorn:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ./worker

HOMEROS_WORKER_ENGINE=kokoro-onnx \
HOMEROS_WORKER_MODEL_PATH=./models/kokoro-v1.0.onnx \
HOMEROS_WORKER_VOICES_BIN_PATH=./models/voices-v1.0.bin \
HOMEROS_WORKER_VOICES_DIR=./models/voices \
python -m uvicorn homeros_worker.main:app --host 0.0.0.0 --port 8880
```

For lightweight or thermally constrained CPUs, cap ONNX/OpenMP threads and add a cooldown pause between chunks:

```bash
OMP_NUM_THREADS=2 \
ONNXRUNTIME_NUM_THREADS=2 \
HOMEROS_WORKER_THERMAL_DELAY_SECONDS=0.5 \
HOMEROS_WORKER_ENGINE=kokoro-onnx \
HOMEROS_WORKER_MODEL_PATH=./models/kokoro-v1.0.onnx \
HOMEROS_WORKER_VOICES_BIN_PATH=./models/voices-v1.0.bin \
HOMEROS_WORKER_VOICES_DIR=./models/voices \
python -m uvicorn homeros_worker.main:app --host 0.0.0.0 --port 8880
```

### GPU Workers (NVIDIA / CUDA)

**Option A — Docker with NVIDIA GPU (`onnxruntime-gpu`):**

Requires the NVIDIA Container Toolkit installed on the host:

```bash
docker build --build-arg ONNXRUNTIME_PACKAGE=onnxruntime-gpu -t homeros-worker-gpu ./worker
docker run -d --name homeros-worker-gpu --gpus all \
  -p 8880:8880 \
  -v "$(pwd)/models:/app/models:ro" \
  homeros-worker-gpu
```

**Option B — Native Python with NVIDIA GPU:**

Requires compatible NVIDIA drivers along with CUDA and cuDNN libraries installed on the host. Install `./worker`, swap CPU `onnxruntime` for `onnxruntime-gpu`, and start the Worker:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ./worker
pip uninstall -y onnxruntime
pip install onnxruntime-gpu

HOMEROS_WORKER_ENGINE=kokoro-onnx \
HOMEROS_WORKER_MODEL_PATH=./models/kokoro-v1.0.onnx \
HOMEROS_WORKER_VOICES_BIN_PATH=./models/voices-v1.0.bin \
HOMEROS_WORKER_VOICES_DIR=./models/voices \
python -m uvicorn homeros_worker.main:app --host 0.0.0.0 --port 8880
```

### Verify & Register a Remote Worker

1. Confirm the Worker is reachable and advertising `kokoro-onnx` and its voices:

   ```bash
   curl http://<WORKER_IP>:8880/health
   ```

2. Open the **Workers** tab in the Hub UI and register `http://<WORKER_IP>:8880`.

### Adding Custom Voicepacks (Distributed Mode Consistency)

Drop pre-built `.bin` or `.pt` voicepack files into each Worker's `HOMEROS_WORKER_VOICES_DIR` (default `./models/voices`). The Worker discovers them automatically, computes a deterministic SHA-256 `voice_hash`, sanitizes raw float32 tensors if needed, and advertises them on `/health`.

> **Important for Distributed Mode:** Keep identical copies of any custom voicepack files across all Workers participating in a **Distributed** job. The Hub checks each Worker's SHA-256 `voice_hash` before dispatching chunks and will skip Workers whose voice file does not match exactly.

## Repurposing Older Hardware & Android / Termux Worker Guide

Homeros was intentionally designed so you can repurpose older or idle hardware—such as spare laptops, mini-PCs, single-board computers, or old Android phones—to help accelerate text-to-audiobook synthesis in **Distributed** mode. Because Workers are stateless and receive one sentence chunk at a time, even modest ARM devices can contribute steady throughput alongside a faster desktop or server.

Below is a tested, from-scratch walkthrough for turning an ARM64 Android phone into a remote Homeros CPU Worker using **Termux** over **SSH**.

### 1. Prerequisites & SSH Access

1. Install **Termux** from [F-Droid](https://f-droid.org/packages/com.termux/) or [GitHub Releases](https://github.com/termux/termux-app/releases) (**do not** use the Google Play Store build, which is outdated and unsupported).
2. In Android Settings, disable battery optimization for Termux so Android does not kill the Worker in the background.
3. *(Optional, recommended)* Enable SSH inside Termux so you can paste commands from your computer:

   ```bash
   pkg install -y openssh
   passwd
   sshd
   ```

   `sshd` listens on port `8022`. Find the phone's Wi-Fi IP (`ip -4 addr show wlan0 | grep inet`) and connect from your computer:

   ```bash
   ssh -p 8022 <PHONE_IP>
   ```

### 2. Install Native Termux Packages (ARM64)

Install Termux's prebuilt ARM64 packages for NumPy, ONNX Runtime, eSpeak, and libsndfile to avoid heavy native C++ builds on-device:

```bash
pkg update && pkg upgrade -y && pkg install -y git curl python python-numpy python-onnxruntime espeak libsndfile
```

### 3. Clone the Repository & Create a Virtual Environment

Create a virtual environment with `--system-site-packages` so it inherits Termux's prebuilt `numpy` and `onnxruntime`:

```bash
git clone <REPOSITORY_URL> homeros
cd homeros
python -m venv --system-site-packages .venv && source .venv/bin/activate
```

### 4. Install Python Dependencies via the TUR PyPI Index

Android uses Bionic libc rather than glibc, so PyPI does not publish compatible `manylinux` wheels for `pydantic-core`. Use the Termux User Repository (TUR) PyPI index to install prebuilt Android wheels without compiling Rust on the phone:

```bash
pip install --ignore-requires-python \
  --extra-index-url https://termux-user-repository.github.io/pypi/ \
  --only-binary=pydantic-core \
  fastapi uvicorn pydantic pydantic-settings soundfile phonemizer
```

### 5. Install `kokoro-onnx` and `homeros-worker` Without `espeakng-loader`

Install `kokoro-onnx` and `./worker` with `--no-deps` so pip does not try to pull `espeakng-loader` (which has no Android wheel):

```bash
pip install --ignore-requires-python --no-deps --no-build-isolation kokoro-onnx -e ./worker
```

### 6. Add Android / Bionic Compatibility Shims

Two tiny shims are needed inside the virtual environment's `site-packages`:
- `phonemizer` imports `dlinfo` (a glibc helper unavailable on Bionic).
- `kokoro-onnx` expects `espeakng_loader` to locate the eSpeak shared library and data directory; on Termux these are already provided by `pkg install espeak` under `$PREFIX`.

Create both shims:

```bash
SITE_PACKAGES=$(python -c "import site; print(site.getsitepackages()[0])")
mkdir -p "$SITE_PACKAGES/dlinfo"

cat <<'EOF' > "$SITE_PACKAGES/dlinfo/__init__.py"
class DLInfo:
    def __init__(self, library):
        self.path = getattr(library, "_name", "")
EOF

cat <<'EOF' > "$SITE_PACKAGES/espeakng_loader.py"
import os
from pathlib import Path


def _prefix() -> Path:
    return Path(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"))


def get_library_path() -> str:
    override = os.environ.get("PHONEMIZER_ESPEAK_LIBRARY")
    if override:
        return override
    lib_dir = _prefix() / "lib"
    for name in ("libespeak-ng.so", "libespeak.so"):
        candidate = lib_dir / name
        if candidate.exists():
            return str(candidate)
    return str(lib_dir / "libespeak.so")


def get_data_path() -> str:
    override = os.environ.get("ESPEAK_DATA_PATH")
    if override:
        return override
    share_dir = _prefix() / "share"
    for name in ("espeak-ng-data", "espeak-data"):
        candidate = share_dir / name
        if candidate.exists():
            return str(candidate)
    return str(share_dir / "espeak-data")


def make_library_available() -> None:
    return None
EOF
```

Verify that both shims and the Worker import cleanly:

```bash
python -c "import espeakng_loader as e, homeros_worker.main; print('LIB:', e.get_library_path()); print('DATA:', e.get_data_path()); print('WORKER OK')"
```

You should see valid paths printed for `LIB:` and `DATA:`, followed by `WORKER OK`.

### 7. Download Kokoro-82M Weights

```bash
mkdir -p models/voices
curl -L -o models/kokoro-v1.0.onnx \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
curl -L -o models/voices-v1.0.bin \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
```

### 8. Start the Worker (and Optional Startup Script)

Acquire a Termux wake lock so the CPU stays active while the screen is off, cap threads and add a thermal cooldown pause, and launch with **`python -m uvicorn`** (always use `python -m uvicorn` rather than bare `uvicorn` so it runs inside `.venv`):

```bash
termux-wake-lock
source .venv/bin/activate
OMP_NUM_THREADS=2 \
ONNXRUNTIME_NUM_THREADS=2 \
HOMEROS_WORKER_THERMAL_DELAY_SECONDS=0.5 \
HOMEROS_WORKER_ENGINE=kokoro-onnx \
HOMEROS_WORKER_MODEL_PATH=./models/kokoro-v1.0.onnx \
HOMEROS_WORKER_VOICES_BIN_PATH=./models/voices-v1.0.bin \
HOMEROS_WORKER_VOICES_DIR=./models/voices \
python -m uvicorn homeros_worker.main:app --host 0.0.0.0 --port 8880
```

For convenient restarts, save a small `start-worker.sh` helper in the repository root:

```bash
cat <<'EOF' > start-worker.sh
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
termux-wake-lock
source .venv/bin/activate
export OMP_NUM_THREADS=2
export ONNXRUNTIME_NUM_THREADS=2
export HOMEROS_WORKER_THERMAL_DELAY_SECONDS=0.5
export HOMEROS_WORKER_ENGINE=kokoro-onnx
export HOMEROS_WORKER_MODEL_PATH=./models/kokoro-v1.0.onnx
export HOMEROS_WORKER_VOICES_BIN_PATH=./models/voices-v1.0.bin
export HOMEROS_WORKER_VOICES_DIR=./models/voices
exec python -m uvicorn homeros_worker.main:app --host 0.0.0.0 --port 8880
EOF
chmod +x start-worker.sh
./start-worker.sh
```

### 9. Connect the Phone Worker to the Hub

1. On the phone (in a second Termux/SSH session), verify the Worker responds locally:

   ```bash
   curl http://127.0.0.1:8880/health
   ```

2. Find the phone's local Wi-Fi IP address:

   ```bash
   ip -4 addr show wlan0 | grep inet
   ```

3. From the Hub machine, verify the phone is reachable over your LAN:

   ```bash
   curl http://<PHONE_IP>:8880/health
   ```

4. Open the Hub UI, go to the **Workers** tab, and register `http://<PHONE_IP>:8880`.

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
