from __future__ import annotations

from typing import Any, Dict, Optional

from backend.app.mcp_http_servers.common import create_tool_server
from backend.app.services.sql_store import SQLStore


def get_open_tasks(limit: int = 50) -> Dict[str, Any]:
    tasks = SQLStore().list_tasks(limit=limit)
    return {"items": tasks, "count": len(tasks)}


def create_task(title: str, due_date: str = "", priority: str = "medium", reason: str = "Created by MCP HTTP tool") -> Dict[str, Any]:
    task_id = SQLStore().insert_task(
        title=title,
        due_date=due_date or None,
        priority=priority,
        source_type="mcp_http",
        source_id="lifeos-tasks-http-mcp",
        reason=reason,
    )
    return {"task_id": task_id, "title": title, "priority": priority}


app = create_tool_server(
    name="lifeos-tasks-http-mcp",
    tools={
        "tasks.get_open_tasks": get_open_tasks,
        "tasks.create_task": create_task,
    },
    descriptions={
        "tasks.get_open_tasks": "Read open tasks from LifeOS SQLite.",
        "tasks.create_task": "Create a task in LifeOS SQLite.",
    },
)
