from __future__ import annotations

import json

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Install the optional MCP SDK first: pip install mcp") from exc

from backend.app.services.vector_store import VectorStore

mcp = FastMCP("lifeos-documents")


@mcp.tool()
def search_documents(query: str, top_k: int = 5) -> str:
    """Search LifeOS documents, notes, emails, and calendar chunks using the vector DB."""
    results = VectorStore().search(query, top_k=top_k)
    return json.dumps({"query": query, "results": results}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
