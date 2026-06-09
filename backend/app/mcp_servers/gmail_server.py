from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Install the optional MCP SDK first: pip install mcp") from exc

mcp = FastMCP("lifeos-gmail")


def _emails() -> List[Dict[str, Any]]:
    path = Path("sample_data/emails.json")
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


@mcp.tool()
def search_recent_emails(query: str = "newer_than:3d", limit: int = 20) -> str:
    """Return recent demo emails as JSON. Replace with Gmail API in production."""
    return json.dumps({"query": query, "emails": _emails()[:limit]}, ensure_ascii=False)


@mcp.tool()
def find_action_emails(limit: int = 20) -> str:
    """Return recent emails that probably require action."""
    keywords = ["please", "send", "submit", "review", "pay", "prepare", "confirm", "before", "deadline"]
    items = []
    for email in _emails():
        text = f"{email.get('subject', '')} {email.get('body', '')}".lower()
        if any(keyword in text for keyword in keywords):
            items.append(email)
    return json.dumps({"emails": items[:limit]}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
