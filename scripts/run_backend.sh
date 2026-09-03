#!/usr/bin/env bash
# LifeOS API. Run from the repo root: paths and imports are CWD-relative.
set -euo pipefail
cd "$(dirname "$0")/.."
exec uvicorn backend.app.main:app --reload --port "${PORT:-8000}"
