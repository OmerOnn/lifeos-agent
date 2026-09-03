"""Writes a normalized record into both stores (SQLite + Chroma), idempotently.

Every method takes a `user_id` and is safe to call repeatedly with the same
input: SQLite upserts on the provider id, and the vector store keys chunks by
content hash, so a re-sync updates rather than duplicates.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from backend.app.core.logging import get_logger
from backend.app.services.chunker import chunk_text
from backend.app.services.sql_store import SQLStore, classify_email
from backend.app.services.vector_store import VectorStore

logger = get_logger(__name__)


class IngestionService:
    def __init__(self, sql: Optional[SQLStore] = None, vector: Optional[VectorStore] = None):
        self.sql = sql or SQLStore()
        self.vector = vector or VectorStore()

    # ------------------------------------------------------------------ email
    def index_email(self, user_id: str, email: Dict[str, Any]) -> Dict[str, Any]:
        row_id, created = self.sql.upsert_email(
            user_id=user_id,
            provider=str(email.get("provider", "demo")),
            provider_message_id=email.get("provider_message_id"),
            provider_thread_id=email.get("provider_thread_id"),
            sender=str(email.get("sender", "")),
            subject=str(email.get("subject", "")),
            body=str(email.get("body", "")),
            received_at=email.get("received_at"),
            recipients=email.get("recipients"),
            cc=email.get("cc"),
            snippet=email.get("snippet"),
            labels=email.get("labels") or [],
            attachments=email.get("attachments") or [],
            is_unread=bool(email.get("is_unread")),
        )
        classification = classify_email(str(email.get("subject", "")), str(email.get("body", "")))
        text = (
            f"Subject: {email.get('subject', '')}\n"
            f"From: {email.get('sender', '')}\n"
            f"Date: {email.get('received_at', '')}\n"
            f"Body: {email.get('body', '')}"
        )
        self.vector.add_chunks(
            user_id=user_id,
            source_type="email",
            source_id=str(email.get("provider_message_id") or row_id),
            texts=chunk_text(text, max_words=140, overlap=25),
            metadata={
                "sender": str(email.get("sender", "")),
                "subject": str(email.get("subject", ""))[:200],
                "received_at": email.get("received_at") or "unknown",
                "category": classification["category"],
                "urgency": classification["urgency"],
                "requires_action": bool(classification["requires_action"]),
                "provider": str(email.get("provider", "demo")),
                "row_id": row_id,
            },
        )
        return {"id": row_id, "created": created}

    # ------------------------------------------------------------------ event
    def index_event(self, user_id: str, event: Dict[str, Any]) -> Dict[str, Any]:
        row_id, created = self.sql.upsert_calendar_event(
            user_id=user_id,
            provider=str(event.get("provider", "demo")),
            provider_event_id=event.get("provider_event_id"),
            title=str(event.get("title", "(no title)")),
            start=str(event.get("start") or ""),
            end=str(event.get("end") or ""),
            location=event.get("location"),
            description=event.get("description"),
            calendar_id=event.get("calendar_id"),
            is_all_day=bool(event.get("is_all_day")),
            event_timezone=event.get("timezone"),
            status=event.get("status"),
            recurring_event_id=event.get("recurring_event_id"),
            html_link=event.get("html_link"),
        )
        text = (
            f"Calendar event: {event.get('title')}. "
            f"Starts: {event.get('start_local') or event.get('start')}. "
            f"Ends: {event.get('end_local') or event.get('end')}. "
            f"Location: {event.get('location') or 'N/A'}. "
            f"Description: {event.get('description') or ''}"
        )
        self.vector.add_chunks(
            user_id=user_id,
            source_type="calendar_event",
            source_id=str(event.get("provider_event_id") or row_id),
            texts=chunk_text(text, max_words=140, overlap=20),
            metadata={
                "title": str(event.get("title", ""))[:200],
                "start": str(event.get("start") or ""),
                "end": str(event.get("end") or ""),
                "provider": str(event.get("provider", "demo")),
                "row_id": row_id,
            },
        )
        return {"id": row_id, "created": created}

    # --------------------------------------------------------------- document
    def index_document(
        self, user_id: str, file_name: str, text: str, source_type: str = "document"
    ) -> Dict[str, Any]:
        content_hash = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
        doc_id = hashlib.sha256(f"{user_id}|{source_type}|{file_name}".encode()).hexdigest()[:32]
        chunks = chunk_text(text, max_words=180, overlap=35)
        changed = self.sql.upsert_document(
            user_id=user_id,
            doc_id=doc_id,
            file_name=file_name,
            source_type=source_type,
            content_hash=content_hash,
            chunk_count=len(chunks),
            byte_size=len((text or "").encode("utf-8")),
        )
        if changed:
            self.vector.add_chunks(
                user_id=user_id,
                source_type=source_type,
                source_id=doc_id,
                texts=chunks,
                metadata={"file_name": file_name, "content_hash": content_hash},
            )
        return {"id": doc_id, "chunks": len(chunks), "changed": changed}

    # ------------------------------------------------------------ bulk helper
    def index_emails(self, user_id: str, emails: List[Dict[str, Any]]) -> Dict[str, int]:
        created = updated = 0
        for email in emails:
            result = self.index_email(user_id, email)
            created += 1 if result["created"] else 0
            updated += 0 if result["created"] else 1
        return {"created": created, "updated": updated, "total": len(emails)}

    def index_events(self, user_id: str, events: List[Dict[str, Any]]) -> Dict[str, int]:
        created = updated = 0
        for event in events:
            result = self.index_event(user_id, event)
            created += 1 if result["created"] else 0
            updated += 0 if result["created"] else 1
        return {"created": created, "updated": updated, "total": len(events)}

    def index_sample_documents(
        self, user_id: str, root: Union[str, Path] = "sample_data"
    ) -> Dict[str, int]:
        root = Path(root)
        counts = {"documents": 0, "notes": 0}
        for folder_name, source_type in [("documents", "document"), ("notes", "note")]:
            folder = root / folder_name
            if not folder.exists():
                continue
            for path in sorted(folder.glob("*.txt")):
                self.index_document(
                    user_id, path.name, path.read_text(encoding="utf-8"), source_type=source_type
                )
                counts[folder_name] += 1
        return counts
