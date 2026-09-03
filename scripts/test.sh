#!/usr/bin/env bash
# The full offline test suite. Never makes a network call.
set -euo pipefail
cd "$(dirname "$0")/.."
exec pytest "$@"
