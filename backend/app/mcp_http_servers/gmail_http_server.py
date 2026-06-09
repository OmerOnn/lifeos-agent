from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from backend.app.mcp_http_servers.common import create_tool_server


def _emails() -> List[Dict[str, Any]]:
    path = Path("sample_data/emails.json")
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def search_recent_emails(query: str = "newer_than:3d", limit: int = 20) -> Dict[str, Any]:
    return {"query": query, "items": _emails()[:limit], "count": len(_emails()[:limit])}


def find_action_emails(limit: int = 20) -> Dict[str, Any]:
    keywords = ["please", "send", "submit", "review", "pay", "prepare", "confirm", "before", "deadline", "today", "tomorrow"]
    items: List[Dict[str, Any]] = []
    for email in _emails():
        text = f"{email.get('subject', '')} {email.get('body', '')}".lower()
        if any(keyword in text for keyword in keywords):
            items.append(email)
    return {"items": items[:limit], "count": len(items[:limit])}


app = create_tool_server(
    name="lifeos-gmail-http-mcp",
    tools={
        "gmail.search_recent_emails": search_recent_emails,
        "gmail.find_action_emails": find_action_emails,
    },
    descriptions={
        "gmail.search_recent_emails": "Search recent email messages. Demo reads sample_data/emails.json.",
        "gmail.find_action_emails": "Find email messages that likely require human action.",
    },
)
