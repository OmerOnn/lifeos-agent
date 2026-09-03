#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec streamlit run frontend/streamlit_app.py --server.port "${STREAMLIT_PORT:-8501}"
