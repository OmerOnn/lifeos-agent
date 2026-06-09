from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Union
from backend.app.models.schemas import CalendarEvent, EmailItem
from backend.app.services.chunker import chunk_text
from backend.app.services.sql_store import SQLStore, classify_email
from backend.app.services.vector_store import VectorStore


class IngestionService:
    def __init__(self):
        self.sql = SQLStore()
        self.vector = VectorStore()

    def ingest_email(self, email: EmailItem) -> int:
        email_id = self.sql.insert_email(email.sender, email.subject, email.body, email.received_at)
        classification = classify_email(email.subject, email.body)
        text = f"Subject: {email.subject}\nFrom: {email.sender}\nBody: {email.body}"
        chunks = chunk_text(text, max_words=140, overlap=25)
        metadatas = [
            {
                "type": "email",
                "source_id": str(email_id),
                "sender": email.sender,
                "subject": email.subject,
                "received_at": email.received_at or "unknown",
                "category": classification["category"],
                "urgency": classification["urgency"],
                "requires_action": bool(classification["requires_action"]),
            }
            for _ in chunks
        ]
        self.vector.add_texts(chunks, metadatas)
        return email_id

    def ingest_calendar_event(self, event: CalendarEvent) -> int:
        event_id = self.sql.insert_calendar_event(event.title, event.start, event.end, event.location, event.description)
        text = f"Calendar event: {event.title}. Starts: {event.start}. Ends: {event.end}. Location: {event.location or 'N/A'}. Description: {event.description or ''}"
        self.vector.add_texts(
            [text],
            [
                {
                    "type": "calendar_event",
                    "source_id": str(event_id),
                    "title": event.title,
                    "start": event.start,
                    "end": event.end,
                }
            ],
        )
        return event_id

    def ingest_document_text(self, file_name: str, text: str, source_type: str = "document") -> list[str]:
        chunks = chunk_text(text, max_words=180, overlap=35)
        metadatas = [
            {
                "type": source_type,
                "file_name": file_name,
                "chunk_index": index,
            }
            for index, _ in enumerate(chunks)
        ]
        return self.vector.add_texts(chunks, metadatas)

    def ingest_sample_folder(self, root: Union[str, Path] = "sample_data") -> dict[str, Any]:
        root = Path(root)
        counts = {"emails": 0, "calendar_events": 0, "documents": 0, "notes": 0}

        emails_path = root / "emails.json"
        if emails_path.exists():
            for item in json.loads(emails_path.read_text(encoding="utf-8")):
                self.ingest_email(EmailItem(**item))
                counts["emails"] += 1

        calendar_path = root / "calendar.json"
        if calendar_path.exists():
            for item in json.loads(calendar_path.read_text(encoding="utf-8")):
                self.ingest_calendar_event(CalendarEvent(**item))
                counts["calendar_events"] += 1

        for folder_name, source_type in [("documents", "document"), ("notes", "note")]:
            folder = root / folder_name
            if folder.exists():
                for path in folder.glob("*.txt"):
                    self.ingest_document_text(path.name, path.read_text(encoding="utf-8"), source_type=source_type)
                    counts[folder_name] += 1

        return counts
