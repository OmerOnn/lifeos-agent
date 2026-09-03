#!/usr/bin/env bash
# The LifeOS HTTP tool bridge (NOT MCP) on ports 8101-8104.
# Only needed when LIFEOS_TOOL_MODE=http.
#   ./scripts/run_http_tools.sh            # all four, in the background
#   ./scripts/run_http_tools.sh gmail      # just one, in the foreground
#
# Written for bash 3.2 (the version macOS ships), so no associative arrays.
set -euo pipefail
cd "$(dirname "$0")/.."

SERVICES="gmail:8101 calendar:8102 tasks:8103 documents:8104"

port_for() {
  for entry in $SERVICES; do
    if [ "${entry%%:*}" = "$1" ]; then echo "${entry##*:}"; return 0; fi
  done
  return 1
}

if [ $# -eq 1 ]; then
  port="$(port_for "$1")" || { echo "unknown service: $1" >&2; exit 2; }
  exec uvicorn "backend.app.http_tool_servers.$1_server:app" --host 127.0.0.1 --port "$port"
fi

pids=""
for entry in $SERVICES; do
  service="${entry%%:*}"
  port="${entry##*:}"
  uvicorn "backend.app.http_tool_servers.${service}_server:app" \
    --host 127.0.0.1 --port "$port" &
  pids="$pids $!"
  echo "started ${service} on 127.0.0.1:${port} (pid $!)"
done
# shellcheck disable=SC2086
trap 'kill $pids 2>/dev/null' INT TERM
wait
