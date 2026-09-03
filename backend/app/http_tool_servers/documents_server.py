from __future__ import annotations

from backend.app.http_tool_servers.common import create_tool_server

app = create_tool_server(name="lifeos-documents-http-tools", service="documents")
