from __future__ import annotations

import json

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Install the optional MCP SDK first: pip install mcp") from exc

from backend.app.services.sql_store import SQLStore

mcp = FastMCP("lifeos-tasks")


@mcp.tool()
def get_open_tasks(limit: int = 50) -> str:
    """Return open tasks from the local LifeOS SQLite store."""
    tasks = SQLStore().list_tasks(limit=limit)
    return json.dumps({"tasks": tasks}, ensure_ascii=False)


@mcp.tool()
def create_task(title: str, due_date: str = "", priority: str = "medium", reason: str = "Created by MCP tool") -> str:
    """Create a task in the local LifeOS SQLite store."""
    task_id = SQLStore().insert_task(
        title=title,
        due_date=due_date or None,
        priority=priority,
        source_type="mcp",
        source_id="lifeos-tasks",
        reason=reason,
    )
    return json.dumps({"task_id": task_id, "title": title}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
