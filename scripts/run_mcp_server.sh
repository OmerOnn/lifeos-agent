#!/usr/bin/env bash
# The real MCP server (stdio). Used by Claude Desktop, or by the backend when
# LIFEOS_TOOL_MODE=mcp. Requires: pip install -r requirements-mcp.txt
set -euo pipefail
cd "$(dirname "$0")/.."
exec python -m backend.app.mcp_servers.lifeos_server
