from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from backend.app.core.config import get_settings
from backend.app.models.schemas import CalendarEvent, EmailItem
from backend.app.services.ingestion import IngestionService
from backend.app.services.sql_store import SQLStore
from backend.app.services.vector_store import VectorStore


class MCPToolHub:
    """Tool hub used by LifeOS agents.

    V3 supports two execution modes:
    - internal: local Python tools, easy to run and debug.
    - http: separate MCP-style HTTP tool servers on ports 8101-8104.

    This keeps the agent graph stable while allowing the tool implementation to
    move from mock data to external servers and later to real Gmail/Calendar APIs.
    """

    def __init__(self, sample_root: str = "sample_data"):
        self.sample_root = Path(sample_root)
        self.sql = SQLStore()
        self.vector = VectorStore()
        self.ingestion = IngestionService()
        self.settings = get_settings()

    def _read_json(self, relative_path: str) -> List[Dict[str, Any]]:
        path = self.sample_root / relative_path
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def _external_call(self, base_url: str, tool_name: str, arguments: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            response = requests.post(
                f"{base_url.rstrip('/')}/tools/call",
                json={"name": tool_name, "arguments": arguments},
                timeout=10,
            )
            response.raise_for_status()
            payload = response.json()
            result = payload.get("result", {})
            if isinstance(result, dict):
                result["tool"] = tool_name
                result["server"] = payload.get("server", base_url)
                result["mode"] = "external_http_mcp"
                return result
        except Exception:
            return None
        return None

    def _maybe_external(self, service: str, tool_name: str, arguments: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if self.settings.mcp_mode.lower() != "http":
            return None
        urls = {
            "gmail": self.settings.mcp_gmail_url,
            "calendar": self.settings.mcp_calendar_url,
            "tasks": self.settings.mcp_tasks_url,
            "documents": self.settings.mcp_documents_url,
        }
        return self._external_call(urls[service], tool_name, arguments)

    def gmail_search_recent_emails(self, query: str = "newer_than:3d", limit: int = 20) -> Dict[str, Any]:
        external = self._maybe_external("gmail", "gmail.search_recent_emails", {"query": query, "limit": limit})
        if external is not None:
            items = external.get("items", [])
            return {"tool": "gmail.search_recent_emails", "query": query, "count": len(items), "items": items, "mode": external.get("mode"), "server": external.get("server")}

        emails = self._read_json("emails.json")[:limit]
        return {"tool": "gmail.search_recent_emails", "query": query, "count": len(emails), "items": emails, "mode": "internal"}

    def calendar_get_today_events(self, date: Optional[str] = None) -> Dict[str, Any]:
        external = self._maybe_external("calendar", "calendar.get_today_events", {"date": date or "demo-today"})
        if external is not None:
            items = external.get("items", [])
            return {"tool": "calendar.get_today_events", "date": date or "demo-today", "count": len(items), "items": items, "mode": external.get("mode"), "server": external.get("server")}

        events = self._read_json("calendar.json")
        return {"tool": "calendar.get_today_events", "date": date or "demo-today", "count": len(events), "items": events, "mode": "internal"}

    def tasks_get_open_tasks(self, limit: int = 50) -> Dict[str, Any]:
        external = self._maybe_external("tasks", "tasks.get_open_tasks", {"limit": limit})
        if external is not None:
            items = external.get("items", [])
            return {"tool": "tasks.get_open_tasks", "count": len(items), "items": items, "mode": external.get("mode"), "server": external.get("server")}

        tasks = self.sql.list_tasks(limit=limit)
        return {"tool": "tasks.get_open_tasks", "count": len(tasks), "items": tasks, "mode": "internal"}

    def documents_search(self, query: str, top_k: int = 5) -> Dict[str, Any]:
        external = self._maybe_external("documents", "documents.search_documents", {"query": query, "top_k": top_k})
        if external is not None:
            items = external.get("items", [])
            return {"tool": "documents.search_documents", "query": query, "count": len(items), "items": items, "mode": external.get("mode"), "server": external.get("server")}

        results = self.vector.search(query, top_k=top_k)
        return {"tool": "documents.search_documents", "query": query, "count": len(results), "items": results, "mode": "internal"}

    def sync_today_context(self, reset: bool = False) -> Dict[str, Any]:
        """Simulate live sync via tools.

        Important security/product decision:
        The tool layer may fetch raw messages, but the Planner Agent should not
        receive full raw email bodies. SummarizerAgent creates safe summaries
        before the final LLM planning step.
        """
        if reset:
            self.sql.reset_demo_data()
            self.vector.reset()

        trace: List[Dict[str, Any]] = []
        email_result = self.gmail_search_recent_emails()
        calendar_result = self.calendar_get_today_events()
        trace.append({"agent": "GmailAgent", "tool": email_result["tool"], "items": email_result["count"], "mode": email_result.get("mode"), "server": email_result.get("server")})
        trace.append({"agent": "CalendarAgent", "tool": calendar_result["tool"], "items": calendar_result["count"], "mode": calendar_result.get("mode"), "server": calendar_result.get("server")})

        counts = {"emails": 0, "calendar_events": 0, "documents": 0, "notes": 0}
        for item in email_result["items"]:
            self.ingestion.ingest_email(EmailItem(**item))
            counts["emails"] += 1

        for item in calendar_result["items"]:
            self.ingestion.ingest_calendar_event(CalendarEvent(**item))
            counts["calendar_events"] += 1

        for folder, source_type in [("documents", "document"), ("notes", "note")]:
            path = self.sample_root / folder
            if not path.exists():
                continue
            for file_path in sorted(path.glob("*.txt")):
                self.ingestion.ingest_document_text(file_path.name, file_path.read_text(encoding="utf-8"), source_type=source_type)
                counts["documents" if source_type == "document" else "notes"] += 1

        return {"message": "today context synced via LifeOS tools", "counts": counts, "agent_trace": trace}
