#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> ruff check"
.venv/bin/ruff check hub worker

echo "==> ruff format --check"
.venv/bin/ruff format --check hub worker

echo "==> pytest"
.venv/bin/pytest hub/tests worker/tests

echo "==> web build & test"
(
  cd web
  CI=true XDG_STATE_HOME=/tmp/mise-state mise exec -- npm run build
  CI=true XDG_STATE_HOME=/tmp/mise-state mise exec -- npm test
)
