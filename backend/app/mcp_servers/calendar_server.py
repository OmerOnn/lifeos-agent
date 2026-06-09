from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Install the optional MCP SDK first: pip install mcp") from exc

mcp = FastMCP("lifeos-calendar")


def _events() -> List[Dict[str, Any]]:
    path = Path("sample_data/calendar.json")
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


@mcp.tool()
def get_today_events(date: str = "demo-today") -> str:
    """Return today's demo calendar events as JSON."""
    return json.dumps({"date": date, "events": _events()}, ensure_ascii=False)


@mcp.tool()
def find_free_slots(date: str = "demo-today") -> str:
    """Return simple demo free slots. Replace with Calendar API availability later."""
    slots = ["09:00-10:00", "10:30-11:30", "13:00-14:00", "15:00-16:00"]
    return json.dumps({"date": date, "free_slots": slots}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
