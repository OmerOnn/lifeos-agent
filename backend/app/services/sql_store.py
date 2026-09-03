"""Operational storage for emails, calendar events, documents, tasks, drafts,
sync state and generated daily briefs.

Everything here is user-scoped: every read takes a `user_id` and every write
records one. Cross-user reads are not possible through this API.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.app.core.database import get_connection

ACTION_KEYWORDS = [
    "please",
    "send",
    "submit",
    "review",
    "pay",
    "prepare",
    "confirm",
    "sign",
    "attach",
    "deadline",
    "before",
    "by",
]
URGENT_KEYWORDS = [
    "urgent",
    "today",
    "tomorrow",
    "deadline",
    "asap",
    "by friday",
    "before the meeting",
    "overdue",
]

# Hebrew keyword sets: LifeOS answers in Hebrew and English, so the
# deterministic classifiers have to see both.
ACTION_KEYWORDS_HE = [
    "בבקשה",
    "לשלוח",
    "להגיש",
    "לבדוק",
    "לשלם",
    "להכין",
    "לאשר",
    "לחתום",
    "מצורף",
    "דדליין",
    "עד",
]
URGENT_KEYWORDS_HE = ["דחוף", "היום", "מחר", "דדליין", "באיחור", "בהקדם"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _contains_any(text: str, keywords: List[str]) -> bool:
    lower = text.lower()
    return any(keyword in lower for keyword in keywords)


def classify_email(subject: str, body: str) -> Dict[str, Any]:
    text = f"{subject}\n{body}"
    requires_action = _contains_any(text, ACTION_KEYWORDS) or _contains_any(
        text, ACTION_KEYWORDS_HE
    )
    urgent = _contains_any(text, URGENT_KEYWORDS) or _contains_any(text, URGENT_KEYWORDS_HE)
    urgency = "high" if urgent else "medium" if requires_action else "low"
    lowered = text.lower()
    if any(
        word in lowered for word in ["invoice", "bill", "payment", "receipt", "חשבונית", "תשלום"]
    ):
        category = "payment_or_invoice"
    elif any(word in lowered for word in ["meeting", "call", "zoom", "sync", "פגישה", "שיחה"]):
        category = "meeting"
    elif requires_action:
        category = "requires_action"
    else:
        category = "fyi"
    summary = (body or "").strip().replace("\n", " ")[:220]
    return {
        "summary": summary,
        "category": category,
        "urgency": urgency,
        "requires_action": 1 if requires_action else 0,
    }


def normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", (title or "").strip().lower())


def build_task_dedupe_key(source_type: Optional[str], source_id: Optional[str], title: str) -> str:
    """Deterministic identity for an extracted task.

    Same source message + same normalized title => same key => one row, no
    matter how many times the brief is regenerated.
    """
    raw = f"{source_type or 'manual'}|{source_id or ''}|{normalize_title(title)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class SQLStore:
    # ------------------------------------------------------------------ emails
    def upsert_email(
        self,
        *,
        user_id: str,
        provider: str,
        provider_message_id: Optional[str],
        sender: str,
        subject: str,
        body: str,
        received_at: Optional[str] = None,
        provider_thread_id: Optional[str] = None,
        recipients: Optional[str] = None,
        cc: Optional[str] = None,
        snippet: Optional[str] = None,
        labels: Optional[List[str]] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        is_unread: bool = False,
    ) -> Tuple[int, bool]:
        """Insert or update by (user_id, provider, provider_message_id).

        Returns (row_id, created). Re-syncing the same message updates it
        instead of adding a duplicate.
        """
        classification = classify_email(subject, body)
        now = _now()
        labels_json = json.dumps(labels or [], ensure_ascii=False)
        attachments_json = json.dumps(attachments or [], ensure_ascii=False)

        with get_connection() as conn:
            existing = None
            if provider_message_id:
                existing = conn.execute(
                    "SELECT id FROM emails WHERE user_id = ? AND provider = ? AND provider_message_id = ?",
                    (user_id, provider, provider_message_id),
                ).fetchone()

            if existing:
                conn.execute(
                    """
                    UPDATE emails SET sender=?, subject=?, body=?, received_at=?,
                        provider_thread_id=?, recipients=?, cc=?, snippet=?, labels=?,
                        attachments=?, has_attachments=?, is_unread=?, summary=?,
                        category=?, urgency=?, requires_action=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        sender,
                        subject,
                        body,
                        received_at,
                        provider_thread_id,
                        recipients,
                        cc,
                        snippet,
                        labels_json,
                        attachments_json,
                        1 if attachments else 0,
                        1 if is_unread else 0,
                        classification["summary"],
                        classification["category"],
                        classification["urgency"],
                        classification["requires_action"],
                        now,
                        int(existing["id"]),
                    ),
                )
                return int(existing["id"]), False

            cursor = conn.execute(
                """
                INSERT INTO emails(user_id, provider, provider_message_id, provider_thread_id,
                    sender, recipients, cc, subject, body, snippet, received_at, labels,
                    attachments, has_attachments, is_unread, summary, category, urgency,
                    requires_action, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    user_id,
                    provider,
                    provider_message_id,
                    provider_thread_id,
                    sender,
                    recipients,
                    cc,
                    subject,
                    body,
                    snippet,
                    received_at,
                    labels_json,
                    attachments_json,
                    1 if attachments else 0,
                    1 if is_unread else 0,
                    classification["summary"],
                    classification["category"],
                    classification["urgency"],
                    classification["requires_action"],
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid), True

    def list_emails(
        self,
        user_id: str,
        *,
        limit: int = 20,
        requires_action: Optional[bool] = None,
        unread_only: bool = False,
        since: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["user_id = ?"]
        params: List[Any] = [user_id]
        if requires_action is not None:
            clauses.append("requires_action = ?")
            params.append(1 if requires_action else 0)
        if unread_only:
            clauses.append("is_unread = 1")
        if since:
            clauses.append("received_at >= ?")
            params.append(since)
        params.append(limit)
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM emails WHERE {' AND '.join(clauses)}
                ORDER BY CASE urgency WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                         COALESCE(received_at, '') DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._email_row(row) for row in rows]

    def get_email(
        self,
        user_id: str,
        *,
        email_id: Optional[int] = None,
        provider_message_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with get_connection() as conn:
            if email_id is not None:
                row = conn.execute(
                    "SELECT * FROM emails WHERE user_id = ? AND id = ?", (user_id, email_id)
                ).fetchone()
            elif provider_message_id is not None:
                row = conn.execute(
                    "SELECT * FROM emails WHERE user_id = ? AND provider_message_id = ?",
                    (user_id, provider_message_id),
                ).fetchone()
            else:
                return None
        return self._email_row(row) if row else None

    @staticmethod
    def _email_row(row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        for field in ("labels", "attachments"):
            raw = item.get(field)
            if isinstance(raw, str) and raw:
                try:
                    item[field] = json.loads(raw)
                except json.JSONDecodeError:
                    item[field] = []
            elif raw is None:
                item[field] = []
        return item

    # --------------------------------------------------------- calendar events
    def upsert_calendar_event(
        self,
        *,
        user_id: str,
        provider: str,
        provider_event_id: Optional[str],
        title: str,
        start: str,
        end: str,
        location: Optional[str] = None,
        description: Optional[str] = None,
        calendar_id: Optional[str] = None,
        is_all_day: bool = False,
        event_timezone: Optional[str] = None,
        status: Optional[str] = None,
        recurring_event_id: Optional[str] = None,
        html_link: Optional[str] = None,
    ) -> Tuple[int, bool]:
        now = _now()
        with get_connection() as conn:
            existing = None
            if provider_event_id:
                existing = conn.execute(
                    "SELECT id FROM calendar_events WHERE user_id=? AND provider=? AND provider_event_id=?",
                    (user_id, provider, provider_event_id),
                ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE calendar_events SET title=?, start=?, end=?, location=?, description=?,
                        calendar_id=?, is_all_day=?, timezone=?, status=?, recurring_event_id=?,
                        html_link=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        title,
                        start,
                        end,
                        location,
                        description,
                        calendar_id,
                        1 if is_all_day else 0,
                        event_timezone,
                        status,
                        recurring_event_id,
                        html_link,
                        now,
                        int(existing["id"]),
                    ),
                )
                return int(existing["id"]), False
            cursor = conn.execute(
                """
                INSERT INTO calendar_events(user_id, provider, provider_event_id, calendar_id,
                    title, start, end, location, description, is_all_day, timezone, status,
                    recurring_event_id, html_link, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    user_id,
                    provider,
                    provider_event_id,
                    calendar_id,
                    title,
                    start,
                    end,
                    location,
                    description,
                    1 if is_all_day else 0,
                    event_timezone,
                    status,
                    recurring_event_id,
                    html_link,
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid), True

    def list_calendar_events(
        self,
        user_id: str,
        *,
        start: Optional[str] = None,
        end: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses = ["user_id = ?"]
        params: List[Any] = [user_id]
        if start:
            clauses.append("end >= ?")
            params.append(start)
        if end:
            clauses.append("start <= ?")
            params.append(end)
        params.append(limit)
        with get_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM calendar_events WHERE {' AND '.join(clauses)} ORDER BY start LIMIT ?",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- documents
    def upsert_document(
        self,
        *,
        user_id: str,
        doc_id: str,
        file_name: str,
        source_type: str,
        content_hash: str,
        chunk_count: int,
        byte_size: int,
    ) -> bool:
        """Returns True when the stored content actually changed."""
        now = _now()
        with get_connection() as conn:
            existing = conn.execute(
                "SELECT content_hash FROM documents WHERE id = ?", (doc_id,)
            ).fetchone()
            if existing and existing["content_hash"] == content_hash:
                return False
            conn.execute(
                """
                INSERT INTO documents(id, user_id, file_name, source_type, content_hash,
                                      chunk_count, byte_size, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    file_name=excluded.file_name, source_type=excluded.source_type,
                    content_hash=excluded.content_hash, chunk_count=excluded.chunk_count,
                    byte_size=excluded.byte_size, updated_at=excluded.updated_at
                """,
                (
                    doc_id,
                    user_id,
                    file_name,
                    source_type,
                    content_hash,
                    chunk_count,
                    byte_size,
                    now,
                    now,
                ),
            )
            return True

    def list_documents(self, user_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE user_id = ? ORDER BY COALESCE(updated_at, created_at) DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------- tasks
    def upsert_task(
        self,
        *,
        user_id: str,
        title: str,
        due_date: Optional[str] = None,
        priority: str = "medium",
        source_type: Optional[str] = None,
        source_id: Optional[str] = None,
        source_provider_id: Optional[str] = None,
        reason: Optional[str] = None,
        description: Optional[str] = None,
        estimated_minutes: Optional[int] = None,
        status: str = "open",
        dedupe_key: Optional[str] = None,
    ) -> Tuple[int, bool]:
        """Idempotent task write. Returns (task_id, created)."""
        key = dedupe_key or build_task_dedupe_key(source_type, source_id, title)
        now = _now()
        with get_connection() as conn:
            existing = conn.execute(
                "SELECT id, status FROM tasks WHERE user_id = ? AND dedupe_key = ?",
                (user_id, key),
            ).fetchone()
            if existing:
                # Never resurrect a task the user already completed or dismissed.
                conn.execute(
                    """
                    UPDATE tasks SET title=?, due_date=COALESCE(?, due_date), priority=?,
                        reason=COALESCE(?, reason), description=COALESCE(?, description),
                        estimated_minutes=COALESCE(?, estimated_minutes),
                        source_provider_id=COALESCE(?, source_provider_id), updated_at=?
                    WHERE id=?
                    """,
                    (
                        title,
                        due_date,
                        priority,
                        reason,
                        description,
                        estimated_minutes,
                        source_provider_id,
                        now,
                        int(existing["id"]),
                    ),
                )
                return int(existing["id"]), False
            cursor = conn.execute(
                """
                INSERT INTO tasks(user_id, title, description, due_date, priority, status,
                    source_type, source_id, source_provider_id, reason, estimated_minutes,
                    dedupe_key, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    user_id,
                    title,
                    description,
                    due_date,
                    priority,
                    status,
                    source_type,
                    source_id,
                    source_provider_id,
                    reason,
                    estimated_minutes,
                    key,
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid), True

    def list_tasks(
        self, user_id: str, *, status: Optional[str] = "open", limit: int = 50
    ) -> List[Dict[str, Any]]:
        """status=None returns every state; the default returns only open tasks."""
        clauses = ["user_id = ?"]
        params: List[Any] = [user_id]
        if status:
            clauses.append("status = ?")
            params.append(status)
        params.append(limit)
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM tasks WHERE {' AND '.join(clauses)}
                ORDER BY CASE priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                         COALESCE(due_date, '9999-12-31'), id
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def get_task(self, user_id: str, task_id: int) -> Optional[Dict[str, Any]]:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE user_id = ? AND id = ?", (user_id, task_id)
            ).fetchone()
        return dict(row) if row else None

    def update_task(self, user_id: str, task_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        allowed = {
            "title",
            "description",
            "due_date",
            "priority",
            "status",
            "reason",
            "estimated_minutes",
        }
        updates = {
            key: value for key, value in fields.items() if key in allowed and value is not None
        }
        if not updates:
            return self.get_task(user_id, task_id)
        updates["updated_at"] = _now()
        if updates.get("status") == "completed":
            updates["completed_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with get_connection() as conn:
            conn.execute(
                f"UPDATE tasks SET {assignments} WHERE user_id = ? AND id = ?",
                [*updates.values(), user_id, task_id],
            )
        return self.get_task(user_id, task_id)

    # ------------------------------------------------------------ draft replies
    def upsert_draft_reply(
        self,
        *,
        user_id: str,
        recipient: str,
        subject: str,
        body: str,
        source_email_id: Optional[int] = None,
        source_provider_message_id: Optional[str] = None,
        proposal_id: Optional[str] = None,
        dedupe_key: Optional[str] = None,
    ) -> Tuple[int, bool]:
        key = (
            dedupe_key
            or hashlib.sha256(
                f"{source_provider_message_id or source_email_id}|{normalize_title(subject)}".encode()
            ).hexdigest()[:32]
        )
        now = _now()
        with get_connection() as conn:
            existing = conn.execute(
                "SELECT id FROM draft_replies WHERE user_id = ? AND dedupe_key = ?", (user_id, key)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE draft_replies SET recipient=?, subject=?, body=?, proposal_id=COALESCE(?, proposal_id), updated_at=? WHERE id=?",
                    (recipient, subject, body, proposal_id, now, int(existing["id"])),
                )
                return int(existing["id"]), False
            cursor = conn.execute(
                """
                INSERT INTO draft_replies(user_id, source_email_id, source_provider_message_id,
                    recipient, subject, body, status, proposal_id, dedupe_key, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    user_id,
                    source_email_id,
                    source_provider_message_id,
                    recipient,
                    subject,
                    body,
                    "draft",
                    proposal_id,
                    key,
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid), True

    def list_draft_replies(self, user_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM draft_replies WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    # -------------------------------------------------------------- sync state
    def record_sync(
        self,
        *,
        user_id: str,
        source: str,
        data_mode: str,
        status: str,
        items_seen: int = 0,
        items_written: int = 0,
        error: Optional[str] = None,
        cursor: Optional[str] = None,
    ) -> None:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO sync_state(user_id, source, data_mode, last_sync_at, last_status,
                                       last_error, cursor, items_seen, items_written)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(user_id, source) DO UPDATE SET
                    data_mode=excluded.data_mode, last_sync_at=excluded.last_sync_at,
                    last_status=excluded.last_status, last_error=excluded.last_error,
                    cursor=COALESCE(excluded.cursor, sync_state.cursor),
                    items_seen=excluded.items_seen, items_written=excluded.items_written
                """,
                (
                    user_id,
                    source,
                    data_mode,
                    _now(),
                    status,
                    error,
                    cursor,
                    items_seen,
                    items_written,
                ),
            )

    def get_sync_state(self, user_id: str) -> List[Dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_state WHERE user_id = ? ORDER BY source", (user_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------ daily briefs
    def save_brief(
        self,
        *,
        brief_id: str,
        user_id: str,
        brief_date: str,
        payload: Dict[str, Any],
        data_mode: str,
        llm_mode: str,
        trigger: str = "manual",
    ) -> str:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO daily_briefs(id, user_id, brief_date, generated_at, data_mode,
                                         llm_mode, trigger, payload)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    brief_id,
                    user_id,
                    brief_date,
                    _now(),
                    data_mode,
                    llm_mode,
                    trigger,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
        return brief_id

    def latest_brief(
        self, user_id: str, brief_date: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        clauses = ["user_id = ?"]
        params: List[Any] = [user_id]
        if brief_date:
            clauses.append("brief_date = ?")
            params.append(brief_date)
        with get_connection() as conn:
            row = conn.execute(
                f"SELECT * FROM daily_briefs WHERE {' AND '.join(clauses)} "
                "ORDER BY generated_at DESC LIMIT 1",
                params,
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["payload"] = json.loads(item["payload"])
        return item

    def list_briefs(self, user_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT id, brief_date, generated_at, data_mode, llm_mode, trigger "
                "FROM daily_briefs WHERE user_id = ? ORDER BY generated_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- deletion
    def reset_demo_data(self, user_id: str) -> None:
        """Wipe synced/derived content for one user. Users and Google
        credentials are untouched."""
        with get_connection() as conn:
            for table in ("emails", "calendar_events", "tasks", "draft_replies", "documents"):
                conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM sync_state WHERE user_id = ?", (user_id,))

    def delete_all_user_data(self, user_id: str) -> Dict[str, int]:
        """Right-to-delete: removes everything LifeOS stored for this user."""
        deleted: Dict[str, int] = {}
        tables = (
            "emails",
            "calendar_events",
            "tasks",
            "draft_replies",
            "documents",
            "sync_state",
            "daily_briefs",
            "action_proposals",
            "chat_messages",
            "conversations",
            "google_credentials",
            "sessions",
        )
        with get_connection() as conn:
            for table in tables:
                cursor = conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
                deleted[table] = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        return deleted
