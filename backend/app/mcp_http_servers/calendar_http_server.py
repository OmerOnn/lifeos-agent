from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from backend.app.mcp_http_servers.common import create_tool_server


def _events() -> List[Dict[str, Any]]:
    path = Path("sample_data/calendar.json")
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def get_today_events(date: str = "demo-today") -> Dict[str, Any]:
    events = _events()
    return {"date": date, "items": events, "count": len(events)}


def find_free_slots(date: str = "demo-today") -> Dict[str, Any]:
    return {"date": date, "items": ["09:00-10:00", "10:30-11:30", "13:00-14:00", "15:00-16:00"], "count": 4}


app = create_tool_server(
    name="lifeos-calendar-http-mcp",
    tools={
        "calendar.get_today_events": get_today_events,
        "calendar.find_free_slots": find_free_slots,
    },
    descriptions={
        "calendar.get_today_events": "Return today's calendar events.",
        "calendar.find_free_slots": "Return simple available time windows for planning.",
    },
)
