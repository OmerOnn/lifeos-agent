#!/usr/bin/env bash
set -e
uvicorn backend.app.mcp_http_servers.tasks_http_server:app --port 8103
