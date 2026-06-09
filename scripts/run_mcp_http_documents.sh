#!/usr/bin/env bash
set -e
uvicorn backend.app.mcp_http_servers.documents_http_server:app --port 8104
