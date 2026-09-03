#!/usr/bin/env bash
# The background sync + daily-brief scheduler, as its own process.
# Needs ENABLE_SCHEDULER=true. Only one instance can hold the lock.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python -m backend.app.services.scheduler_runner
