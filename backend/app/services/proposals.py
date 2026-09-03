"""Human-in-the-loop action proposals.

LifeOS never performs an outward-facing action on its own. It writes a
*proposal*, the user approves or rejects it, and only approved proposals of an
internal type are executed.

Action types
------------
  create_task          -> executable now (writes to LifeOS SQLite only)
  update_task_status   -> executable now (writes to LifeOS SQLite only)
  prepare_email_draft  -> stored as a local draft; sending is NOT implemented
  suggest_calendar_event -> stored as a suggestion; writing to Google is NOT implemented

The last two stay unexecuted by design: the OAuth scopes are read-only, so
approval prepares the architecture for future write access rather than
pretending to have it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.app.core.database import get_connection
from backend.app.core.errors import NotFoundError, ValidationError
from backend.app.core.logging import get_logger

logger = get_logger(__name__)

ACTION_TYPES = {
    "create_task",
    "update_task_status",
    "prepare_email_draft",
    "suggest_calendar_event",
}
EXECUTABLE_TYPES = {"create_task", "update_task_status"}
READ_ONLY_BLOCKED = {
    "prepare_email_draft": "Sending email requires a Gmail write scope, which LifeOS does not request.",
    "suggest_calendar_event": "Creating events requires a Calendar write scope, which LifeOS does not request.",
}
STATUSES = {"pending", "approved", "rejected", "executed"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_dedupe_key(action_type: str, payload: Dict[str, Any]) -> str:
    """Same proposal from the same source twice = one row."""
    signature = json.dumps(
        {
            "type": action_type,
            "title": str(payload.get("title") or payload.get("subject") or "").strip().lower(),
            "source_id": payload.get("source_id"),
            "task_id": payload.get("task_id"),
            "status": payload.get("status"),
        },
        sort_keys=True,
    )
    return hashlib.sha256(signature.encode("utf-8")).hexdigest()[:32]


class ProposalService:
    # ---------------------------------------------------------------- create
    def propose(
        self,
        *,
        user_id: str,
        action_type: str,
        payload: Dict[str, Any],
        explanation: str = "",
        source_type: Optional[str] = None,
        source_id: Optional[str] = None,
        dedupe_key: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        if action_type not in ACTION_TYPES:
            raise ValidationError(
                f"Unknown action_type '{action_type}'.", details={"allowed": sorted(ACTION_TYPES)}
            )
        key = dedupe_key or build_dedupe_key(action_type, payload)
        with get_connection() as conn:
            existing = conn.execute(
                "SELECT * FROM action_proposals WHERE user_id = ? AND dedupe_key = ?",
                (user_id, key),
            ).fetchone()
            if existing:
                return self._row(existing), False
            proposal_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO action_proposals(id, user_id, action_type, payload, explanation,
                    status, dedupe_key, source_type, source_id, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    proposal_id,
                    user_id,
                    action_type,
                    json.dumps(payload, ensure_ascii=False),
                    explanation,
                    "pending",
                    key,
                    source_type,
                    source_id,
                    _now(),
                ),
            )
            row = conn.execute(
                "SELECT * FROM action_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
        logger.info("action proposed", extra={"user_id": user_id, "action_type": action_type})
        return self._row(row), True

    # ------------------------------------------------------------------ read
    def list_proposals(
        self, user_id: str, *, status: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        clauses = ["user_id = ?"]
        params: List[Any] = [user_id]
        if status and status != "all":
            if status not in STATUSES:
                raise ValidationError(f"status must be one of {sorted(STATUSES)} or 'all'.")
            clauses.append("status = ?")
            params.append(status)
        params.append(limit)
        with get_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM action_proposals WHERE {' AND '.join(clauses)} "
                "ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row(row) for row in rows]

    def get(self, user_id: str, proposal_id: str) -> Dict[str, Any]:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM action_proposals WHERE id = ? AND user_id = ?",
                (proposal_id, user_id),
            ).fetchone()
        if row is None:
            raise NotFoundError("Proposal not found for this user.")
        return self._row(row)

    # -------------------------------------------------------------- decisions
    def reject(self, user_id: str, proposal_id: str, note: str = "") -> Dict[str, Any]:
        proposal = self.get(user_id, proposal_id)
        if proposal["status"] in {"executed"}:
            raise ValidationError("An executed proposal cannot be rejected.")
        with get_connection() as conn:
            conn.execute(
                "UPDATE action_proposals SET status='rejected', decided_at=?, result=? WHERE id=? AND user_id=?",
                (_now(), json.dumps({"note": note}, ensure_ascii=False), proposal_id, user_id),
            )
        return self.get(user_id, proposal_id)

    def approve(self, user_id: str, proposal_id: str) -> Dict[str, Any]:
        """Approve, then execute if the action type is internal and safe."""
        proposal = self.get(user_id, proposal_id)
        if proposal["status"] == "executed":
            return proposal
        if proposal["status"] == "rejected":
            raise ValidationError("A rejected proposal cannot be approved. Create a new one.")

        with get_connection() as conn:
            conn.execute(
                "UPDATE action_proposals SET status='approved', decided_at=? WHERE id=? AND user_id=?",
                (_now(), proposal_id, user_id),
            )

        action_type = proposal["action_type"]
        if action_type not in EXECUTABLE_TYPES:
            result = {
                "executed": False,
                "reason": READ_ONLY_BLOCKED.get(action_type, "Not executable in this version."),
            }
            if action_type == "prepare_email_draft":
                result.update(self._store_draft(user_id, proposal))
            with get_connection() as conn:
                conn.execute(
                    "UPDATE action_proposals SET result=? WHERE id=? AND user_id=?",
                    (json.dumps(result, ensure_ascii=False), proposal_id, user_id),
                )
            return self.get(user_id, proposal_id)

        result = self._execute(user_id, proposal)
        with get_connection() as conn:
            conn.execute(
                "UPDATE action_proposals SET status='executed', executed_at=?, result=? WHERE id=? AND user_id=?",
                (_now(), json.dumps(result, ensure_ascii=False), proposal_id, user_id),
            )
        logger.info("proposal executed", extra={"user_id": user_id, "action_type": action_type})
        return self.get(user_id, proposal_id)

    # -------------------------------------------------------------- execution
    def _execute(self, user_id: str, proposal: Dict[str, Any]) -> Dict[str, Any]:
        from backend.app.services.sql_store import SQLStore

        payload = proposal["payload"]
        store = SQLStore()
        if proposal["action_type"] == "create_task":
            task_id, created = store.upsert_task(
                user_id=user_id,
                title=str(payload.get("title", "")).strip(),
                due_date=payload.get("due_date"),
                priority=payload.get("priority", "medium"),
                source_type=payload.get("source_type", "proposal"),
                source_id=payload.get("source_id"),
                reason=payload.get("reason") or proposal.get("explanation"),
                estimated_minutes=payload.get("estimated_minutes"),
            )
            return {"executed": True, "task_id": task_id, "created": created}

        task_id = payload.get("task_id")
        status = payload.get("status")
        if not task_id or status not in {"open", "completed", "dismissed"}:
            raise ValidationError("update_task_status needs task_id and a valid status.")
        task = store.update_task(user_id, int(task_id), status=status)
        if not task:
            raise NotFoundError(f"Task {task_id} not found for this user.")
        return {"executed": True, "task_id": task_id, "status": status}

    def _store_draft(self, user_id: str, proposal: Dict[str, Any]) -> Dict[str, Any]:
        from backend.app.services.sql_store import SQLStore

        payload = proposal["payload"]
        draft_id, created = SQLStore().upsert_draft_reply(
            user_id=user_id,
            recipient=str(payload.get("to", "")),
            subject=str(payload.get("subject", "")),
            body=str(payload.get("body", "")),
            source_provider_message_id=payload.get("source_id"),
            proposal_id=proposal["id"],
        )
        return {
            "draft_id": draft_id,
            "draft_created": created,
            "note": "Draft stored locally in LifeOS. It was NOT sent and no Gmail draft was created.",
        }

    @staticmethod
    def _row(row: Any) -> Dict[str, Any]:
        item = dict(row)
        for field in ("payload", "result"):
            raw = item.get(field)
            if isinstance(raw, str) and raw:
                try:
                    item[field] = json.loads(raw)
                except json.JSONDecodeError:
                    item[field] = {}
            elif raw is None:
                item[field] = {} if field == "payload" else None
        return item
