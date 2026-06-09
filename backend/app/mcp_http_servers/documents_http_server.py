from __future__ import annotations

from typing import Any, Dict

from backend.app.mcp_http_servers.common import create_tool_server
from backend.app.services.vector_store import VectorStore


def search_documents(query: str, top_k: int = 5) -> Dict[str, Any]:
    results = VectorStore().search(query, top_k=top_k)
    return {"query": query, "items": results, "count": len(results)}


app = create_tool_server(
    name="lifeos-documents-http-mcp",
    tools={"documents.search_documents": search_documents},
    descriptions={"documents.search_documents": "Search LifeOS Vector DB for documents, notes, emails, and calendar chunks."},
)
