"""Conversation and message persistence.

Channel-independent on purpose: `channel` is just a label ('web', 'api', and
later 'whatsapp'). Nothing in this module or in the chat agent knows anything
about a transport, so a future webhook can reuse the exact same service.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.app.core.database import get_connection
from backend.app.core.errors import NotFoundError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ConversationStore:
    # --------------------------------------------------------- conversations
    def create_conversation(
        self, user_id: str, *, title: Optional[str] = None, channel: str = "web"
    ) -> Dict[str, Any]:
        conversation_id = str(uuid.uuid4())
        now = _now()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO conversations(id, user_id, title, summary, channel,
                                          message_count, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (conversation_id, user_id, title, None, channel, 0, now, now),
            )
        return {
            "id": conversation_id,
            "user_id": user_id,
            "title": title,
            "channel": channel,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
        }

    def get_conversation(self, user_id: str, conversation_id: str) -> Optional[Dict[str, Any]]:
        """User-scoped by construction: another user's id simply returns None."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user_id),
            ).fetchone()
        return dict(row) if row else None

    def require_conversation(self, user_id: str, conversation_id: str) -> Dict[str, Any]:
        conversation = self.get_conversation(user_id, conversation_id)
        if conversation is None:
            raise NotFoundError("Conversation not found for this user.")
        return conversation

    def ensure_conversation(
        self,
        user_id: str,
        conversation_id: Optional[str],
        *,
        channel: str = "web",
        title: Optional[str] = None,
    ) -> Dict[str, Any]:
        if conversation_id:
            return self.require_conversation(user_id, conversation_id)
        return self.create_conversation(user_id, title=title, channel=channel)

    def list_conversations(self, user_id: str, limit: int = 30) -> List[Dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM conversations WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        with get_connection() as conn:
            cursor = conn.execute(
                "DELETE FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user_id),
            )
            return bool(cursor.rowcount)

    def set_title(self, user_id: str, conversation_id: str, title: str) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (title[:120], _now(), conversation_id, user_id),
            )

    def set_summary(self, user_id: str, conversation_id: str, summary: str) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE conversations SET summary = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (summary, _now(), conversation_id, user_id),
            )

    # -------------------------------------------------------------- messages
    def add_message(
        self,
        *,
        user_id: str,
        conversation_id: str,
        role: str,
        content: str,
        tool_trace: Optional[List[Dict[str, Any]]] = None,
        sources: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        message_id = str(uuid.uuid4())
        now = _now()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO chat_messages(id, conversation_id, user_id, role, content,
                                          tool_trace, sources, created_at)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    message_id,
                    conversation_id,
                    user_id,
                    role,
                    content,
                    json.dumps(tool_trace or [], ensure_ascii=False, default=str),
                    json.dumps(sources or [], ensure_ascii=False, default=str),
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET message_count = message_count + 1, updated_at = ? "
                "WHERE id = ? AND user_id = ?",
                (now, conversation_id, user_id),
            )
        return {"id": message_id, "role": role, "content": content, "created_at": now}

    def list_messages(
        self, user_id: str, conversation_id: str, *, limit: int = 200, newest_first: bool = False
    ) -> List[Dict[str, Any]]:
        order = "DESC" if newest_first else "ASC"
        with get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM chat_messages
                WHERE conversation_id = ? AND user_id = ?
                ORDER BY created_at {order}, rowid {order}
                LIMIT ?
                """,
                (conversation_id, user_id, limit),
            ).fetchall()
        return [self._message_row(row) for row in rows]

    def recent_context(
        self, user_id: str, conversation_id: str, window: int
    ) -> List[Dict[str, str]]:
        """The last `window` turns, oldest first - what the model sees verbatim."""
        rows = self.list_messages(user_id, conversation_id, limit=window, newest_first=True)
        rows.reverse()
        return [{"role": row["role"], "content": row["content"]} for row in rows]

    def older_messages(
        self, user_id: str, conversation_id: str, window: int
    ) -> List[Dict[str, str]]:
        """Everything before the recent window - the summarization candidates."""
        everything = self.list_messages(user_id, conversation_id, limit=500)
        if len(everything) <= window:
            return []
        return [{"role": row["role"], "content": row["content"]} for row in everything[:-window]]

    @staticmethod
    def _message_row(row: Any) -> Dict[str, Any]:
        item = dict(row)
        for field in ("tool_trace", "sources"):
            raw = item.get(field)
            if isinstance(raw, str) and raw:
                try:
                    item[field] = json.loads(raw)
                except json.JSONDecodeError:
                    item[field] = []
            else:
                item[field] = []
        return item
