"""Synchronisation of Gmail / Calendar / local documents into LifeOS storage.

Idempotent by construction: it goes through the tool layer, whose handlers
upsert on the provider id, so running it every 15 minutes converges instead of
accumulating. Each source records its own `sync_state` row with the outcome, so
a failure is visible rather than silent.

A failure in `google` mode is reported as a failure. It never falls back to
sample data.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.core.logging import get_logger
from backend.app.services.sql_store import SQLStore
from backend.app.tools.tool_hub import ToolHub

logger = get_logger(__name__)


class SyncService:
    def __init__(
        self,
        user_id: str,
        *,
        data_mode: Optional[str] = None,
        execution_mode: Optional[str] = None,
        settings: Optional[Any] = None,
    ):
        self.settings = settings or get_settings()
        self.user_id = user_id
        self.hub = ToolHub(
            user_id, data_mode=data_mode, execution_mode=execution_mode, settings=self.settings
        )
        self.sql = SQLStore()

    # ------------------------------------------------------------------ gmail
    def sync_emails(
        self, *, query: Optional[str] = None, limit: Optional[int] = None
    ) -> Dict[str, Any]:
        query = query or self.settings.gmail_sync_query
        limit = limit or self.settings.gmail_sync_limit
        result = self.hub.call(
            "gmail.search_emails",
            {"query": query, "limit": limit},
            allowed_tools=["gmail.search_emails"],
            agent="SyncService",
        )
        return self._record("gmail", result, cursor=query)

    # --------------------------------------------------------------- calendar
    def sync_calendar(self, *, days: int = 7) -> Dict[str, Any]:
        result = self.hub.call(
            "calendar.get_upcoming_events",
            {"days": days, "limit": 100},
            allowed_tools=["calendar.get_upcoming_events"],
            agent="SyncService",
        )
        return self._record("calendar", result, cursor=f"upcoming:{days}d")

    # -------------------------------------------------------------- documents
    def sync_local_documents(self) -> Dict[str, Any]:
        """Index the tracked sample_data documents/notes folders.

        Demo-only: LifeOS has no Google Drive integration, so in `google` mode
        this is a no-op rather than a pretend document source.
        """
        if self.hub.data_mode != "demo":
            self.sql.record_sync(
                user_id=self.user_id,
                source="documents",
                data_mode=self.hub.data_mode,
                status="skipped",
                items_seen=0,
                items_written=0,
                error="Local sample documents are only indexed in demo mode.",
            )
            return {
                "source": "documents",
                "ok": True,
                "skipped": True,
                "count": 0,
                "reason": "Local sample documents are only indexed in demo mode.",
            }

        from backend.app.services.ingestion import IngestionService

        counts = IngestionService().index_sample_documents(self.user_id)
        total = sum(counts.values())
        self.sql.record_sync(
            user_id=self.user_id,
            source="documents",
            data_mode=self.hub.data_mode,
            status="ok",
            items_seen=total,
            items_written=total,
        )
        return {
            "source": "documents",
            "ok": True,
            "count": total,
            "counts": counts,
            "data_mode": self.hub.data_mode,
        }

    # ------------------------------------------------------------------- all
    def sync_today(self, *, reset: bool = False, days: int = 7) -> Dict[str, Any]:
        if reset:
            # Scoped to this user: other users' data and all Google credentials survive.
            from backend.app.services.vector_store import VectorStore

            self.sql.reset_demo_data(self.user_id)
            VectorStore().reset(user_id=self.user_id)

        results = [self.sync_emails(), self.sync_calendar(days=days), self.sync_local_documents()]
        ok = all(item.get("ok") for item in results)
        return {
            "ok": ok,
            "reset": reset,
            "data_mode": self.hub.data_mode,
            "execution_mode": self.hub.execution_mode,
            "timezone": self.settings.user_timezone,
            "synced_at": datetime.now(timezone.utc).isoformat(),
            "results": results,
            "agent_trace": self.hub.trace,
            "counts": {item["source"]: item.get("count", 0) for item in results},
        }

    def status(self) -> List[Dict[str, Any]]:
        return self.sql.get_sync_state(self.user_id)

    # --------------------------------------------------------------- helpers
    def _record(
        self, source: str, result: Dict[str, Any], cursor: Optional[str] = None
    ) -> Dict[str, Any]:
        if result["ok"]:
            written = int((result.get("data") or {}).get("persisted") or result["count"])
            self.sql.record_sync(
                user_id=self.user_id,
                source=source,
                data_mode=self.hub.data_mode,
                status="ok",
                items_seen=result["count"],
                items_written=written,
                cursor=cursor,
            )
            logger.info(
                "sync ok",
                extra={"source": source, "count": result["count"], "data_mode": self.hub.data_mode},
            )
            return {
                "source": source,
                "ok": True,
                "count": result["count"],
                "written": written,
                "data_mode": result["data_mode"],
                "execution_mode": result["execution_mode"],
            }

        error = result.get("error") or {}
        self.sql.record_sync(
            user_id=self.user_id,
            source=source,
            data_mode=self.hub.data_mode,
            status="error",
            items_seen=0,
            items_written=0,
            error=f"{error.get('code')}: {error.get('message')}"[:400],
            cursor=cursor,
        )
        logger.warning("sync failed", extra={"source": source, "code": error.get("code")})
        return {
            "source": source,
            "ok": False,
            "count": 0,
            "error": error,
            "data_mode": result["data_mode"],
            "execution_mode": result["execution_mode"],
        }
