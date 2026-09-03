#!/usr/bin/env bash
# Format check + lint. Pass --fix to apply safe fixes.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" == "--fix" ]]; then
  ruff check --fix backend frontend tests
  black backend frontend tests
else
  ruff check backend frontend tests
  black --check backend frontend tests
fi
