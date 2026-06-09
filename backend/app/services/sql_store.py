from __future__ import annotations

from typing import Any, Optional
from backend.app.core.database import get_connection


ACTION_KEYWORDS = ["please", "send", "submit", "review", "pay", "prepare", "confirm", "sign", "attach", "deadline", "before", "by"]
URGENT_KEYWORDS = ["urgent", "today", "tomorrow", "deadline", "asap", "by friday", "before the meeting", "overdue"]


def _contains_any(text: str, keywords: list[str]) -> bool:
    lower = text.lower()
    return any(keyword in lower for keyword in keywords)


def classify_email(subject: str, body: str) -> dict[str, Any]:
    text = f"{subject}\n{body}"
    requires_action = _contains_any(text, ACTION_KEYWORDS)
    urgency = "high" if _contains_any(text, URGENT_KEYWORDS) else "medium" if requires_action else "low"
    if any(word in text.lower() for word in ["invoice", "bill", "payment", "receipt"]):
        category = "payment_or_invoice"
    elif any(word in text.lower() for word in ["meeting", "call", "zoom", "sync"]):
        category = "meeting"
    elif requires_action:
        category = "requires_action"
    else:
        category = "fyi"
    summary = body.strip().replace("\n", " ")[:220]
    return {
        "summary": summary,
        "category": category,
        "urgency": urgency,
        "requires_action": 1 if requires_action else 0,
    }


class SQLStore:
    def insert_email(self, sender: str, subject: str, body: str, received_at: Optional[str] = None) -> int:
        classification = classify_email(subject, body)
        with get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO emails(sender, subject, body, received_at, summary, category, urgency, requires_action)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sender,
                    subject,
                    body,
                    received_at,
                    classification["summary"],
                    classification["category"],
                    classification["urgency"],
                    classification["requires_action"],
                ),
            )
            return int(cursor.lastrowid)

    def insert_calendar_event(self, title: str, start: str, end: str, location: Optional[str], description: Optional[str]) -> int:
        with get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO calendar_events(title, start, end, location, description) VALUES (?, ?, ?, ?, ?)",
                (title, start, end, location, description),
            )
            return int(cursor.lastrowid)

    def insert_task(self, title: str, due_date: Optional[str], priority: str, source_type: Optional[str], source_id: Optional[str], reason: Optional[str]) -> int:
        with get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO tasks(title, due_date, priority, source_type, source_id, reason)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (title, due_date, priority, source_type, source_id, reason),
            )
            return int(cursor.lastrowid)

    def insert_draft_reply(self, source_email_id: int, recipient: str, subject: str, body: str) -> int:
        with get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO draft_replies(source_email_id, recipient, subject, body) VALUES (?, ?, ?, ?)",
                (source_email_id, recipient, subject, body),
            )
            return int(cursor.lastrowid)

    def list_action_emails(self, limit: int = 20) -> list[dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM emails
                WHERE requires_action = 1
                ORDER BY CASE urgency WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_calendar_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute("SELECT * FROM calendar_events ORDER BY start LIMIT ?", (limit,)).fetchall()
            return [dict(row) for row in rows]

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY CASE priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, due_date LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def reset_demo_data(self) -> None:
        with get_connection() as conn:
            for table in ["emails", "calendar_events", "tasks", "draft_replies", "documents"]:
                conn.execute(f"DELETE FROM {table}")
