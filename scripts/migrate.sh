#!/usr/bin/env bash
# Apply pending SQLite migrations. Idempotent; safe to run any time.
set -euo pipefail
cd "$(dirname "$0")/.."
python -c "
from backend.app.core.database import init_db
from backend.app.core.migrations import LATEST_VERSION
print(f'schema version: {init_db()} (latest {LATEST_VERSION})')
"
