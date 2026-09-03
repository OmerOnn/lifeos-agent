"""Synchronisation and document-upload endpoints."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, Query, UploadFile

from backend.app.api.deps import current_user_id
from backend.app.core.config import get_settings
from backend.app.core.errors import ValidationError
from backend.app.models.schemas import IngestRequest, SyncResponse
from backend.app.services import timeutils
from backend.app.services.ingestion import IngestionService
from backend.app.services.sync import SyncService

router = APIRouter(tags=["sync"])

ALLOWED_UPLOAD_SUFFIXES = {".txt", ".md", ".csv", ".json", ".log"}
ALLOWED_UPLOAD_TYPES = {
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/json",
    "text/x-log",
    "",
}


@router.post("/sync/today", response_model=SyncResponse)
def sync_today(
    reset: bool = Query(default=False),
    days: int = Query(default=7, ge=1, le=60),
    user_id: str = Depends(current_user_id),
) -> Dict[str, Any]:
    """Pull Gmail + Calendar through the tool layer. Idempotent.

    `reset=true` wipes only THIS user's synced data (and their vectors);
    Google credentials, conversations and proposals are untouched.
    """
    return SyncService(user_id).sync_today(reset=reset, days=days)


@router.post("/sync/gmail")
def sync_gmail(
    query: str = Query(default="", max_length=300),
    limit: int = Query(default=25, ge=1, le=200),
    user_id: str = Depends(current_user_id),
) -> Dict[str, Any]:
    return SyncService(user_id).sync_emails(query=query or None, limit=limit)


@router.post("/sync/calendar")
def sync_calendar(
    days: int = Query(default=7, ge=1, le=60), user_id: str = Depends(current_user_id)
) -> Dict[str, Any]:
    return SyncService(user_id).sync_calendar(days=days)


@router.get("/sync/status")
def sync_status(user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    settings = get_settings()
    return {
        "data_mode": settings.data_mode,
        "execution_mode": settings.tool_mode,
        "timezone": settings.user_timezone,
        "now": timeutils.datetime_now_iso(),
        "sources": SyncService(user_id).status(),
    }


@router.post("/ingest")
def ingest(payload: IngestRequest, user_id: str = Depends(current_user_id)) -> Dict[str, int]:
    """Manual ingestion, mostly for tests and fixtures."""
    service = IngestionService()
    counts = {"emails": 0, "calendar_events": 0, "notes": 0}
    for index, email in enumerate(payload.emails):
        service.index_email(
            user_id,
            {
                "provider": "manual",
                "provider_message_id": f"manual-{abs(hash((email.sender, email.subject, index)))}",
                "sender": email.sender,
                "subject": email.subject,
                "body": email.body,
                "received_at": timeutils.to_utc_iso(email.received_at) or None,
            },
        )
        counts["emails"] += 1
    for index, event in enumerate(payload.calendar_events):
        service.index_event(
            user_id,
            {
                "provider": "manual",
                "provider_event_id": f"manual-{abs(hash((event.title, event.start, index)))}",
                "title": event.title,
                "start": timeutils.to_utc_iso(event.start) or event.start,
                "end": timeutils.to_utc_iso(event.end) or event.end,
                "location": event.location,
                "description": event.description,
            },
        )
        counts["calendar_events"] += 1
    for index, note in enumerate(payload.notes):
        service.index_document(user_id, f"note_{index}.txt", note, source_type="note")
        counts["notes"] += 1
    return counts


@router.post("/ingest/sample")
def ingest_sample(
    reset: bool = Query(default=False), user_id: str = Depends(current_user_id)
) -> Dict[str, Any]:
    """Index the tracked sample_data folder. Demo mode only."""
    settings = get_settings()
    if settings.data_mode != "demo":
        raise ValidationError(
            "Sample data can only be ingested in demo mode. "
            "Set LIFEOS_DATA_MODE=demo, or use POST /sync/today for real Google data."
        )
    return SyncService(user_id).sync_today(reset=reset)


@router.post("/upload/document")
async def upload_document(
    file: UploadFile = File(...), user_id: str = Depends(current_user_id)
) -> Dict[str, Any]:
    settings = get_settings()
    filename = PurePosixPath(file.filename or "uploaded.txt").name  # strip any path
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_SUFFIXES:
        raise ValidationError(
            f"Unsupported file type '{suffix or 'none'}'.",
            details={"allowed": sorted(ALLOWED_UPLOAD_SUFFIXES)},
        )
    if file.content_type and file.content_type not in ALLOWED_UPLOAD_TYPES:
        raise ValidationError(
            f"Unsupported content type '{file.content_type}'.",
            details={"allowed": sorted(ALLOWED_UPLOAD_TYPES - {""})},
        )

    raw = await file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise ValidationError(
            f"File is larger than the {settings.max_upload_bytes} byte limit.",
            details={"max_bytes": settings.max_upload_bytes},
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="ignore")

    result = IngestionService().index_document(
        user_id, filename, text, source_type="uploaded_document"
    )
    return {
        "file_name": filename,
        "chunks": result["chunks"],
        "indexed": result["changed"],
        "bytes": len(raw),
    }


@router.get("/documents")
def list_documents(
    limit: int = Query(default=50, ge=1, le=200), user_id: str = Depends(current_user_id)
) -> List[Dict[str, Any]]:
    from backend.app.services.sql_store import SQLStore

    return SQLStore().list_documents(user_id, limit=limit)
