"""Turn sanitized email summaries into persisted, deduplicated LifeOS tasks.

The V2 workflow used to *read* tasks without ever writing the ones it detected,
so extraction results vanished at the end of the request. This module closes
that loop.

Idempotency: the dedupe key is derived from (source_type, provider message id,
normalized title). Regenerating the brief ten times produces the same rows, and
a task the user completed or dismissed is never resurrected.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.app.core.logging import get_logger
from backend.app.services.sql_store import SQLStore, build_task_dedupe_key

logger = get_logger(__name__)

PRIORITY_MINUTES = {"high": 45, "medium": 30, "low": 20}
MAX_TASKS_PER_RUN = 12


class TaskExtractor:
    def __init__(self, sql: Optional[SQLStore] = None):
        self.sql = sql or SQLStore()

    def extract_from_summaries(
        self, user_id: str, summaries: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Persist one task per actionable email summary."""
        created: List[Dict[str, Any]] = []
        existing: List[Dict[str, Any]] = []
        skipped = 0

        for summary in summaries[:MAX_TASKS_PER_RUN]:
            if not summary.get("requires_action"):
                skipped += 1
                continue
            title = str(summary.get("suggested_action") or summary.get("subject") or "").strip()
            if not title:
                skipped += 1
                continue

            source_id = str(summary.get("provider_message_id") or summary.get("source_id") or "")
            priority = str(summary.get("priority", "medium")).lower()
            if priority not in PRIORITY_MINUTES:
                priority = "medium"

            dedupe_key = build_task_dedupe_key("email", source_id, title)
            task_id, was_created = self.sql.upsert_task(
                user_id=user_id,
                title=title[:200],
                due_date=summary.get("detected_deadline"),
                priority=priority,
                source_type="email",
                source_id=source_id,
                source_provider_id=summary.get("provider_message_id"),
                reason=f"Detected from email: {str(summary.get('subject', ''))[:120]}",
                description=str(summary.get("summary", ""))[:500],
                estimated_minutes=PRIORITY_MINUTES[priority],
                dedupe_key=dedupe_key,
            )
            record = {
                "id": task_id,
                "title": title,
                "priority": priority,
                "due_date": summary.get("detected_deadline"),
                "source_type": "email",
                "source_id": source_id,
            }
            (created if was_created else existing).append(record)

        logger.info(
            "task extraction complete",
            extra={"user_id": user_id, "created": len(created), "existing": len(existing)},
        )
        return {
            "created": created,
            "already_existed": existing,
            "skipped_no_action": skipped,
            "total_seen": len(summaries),
        }

    def propose_drafts(
        self, user_id: str, summaries: List[Dict[str, Any]], limit: int = 3
    ) -> List[Dict[str, Any]]:
        """Draft replies are *proposals*, never sent. See services/proposals.py."""
        from backend.app.services.proposals import ProposalService

        service = ProposalService()
        proposals: List[Dict[str, Any]] = []
        for summary in summaries:
            if len(proposals) >= limit:
                break
            sender = str(summary.get("sender", "")).strip()
            if not summary.get("requires_action") or not sender:
                continue
            subject = str(summary.get("subject", ""))
            payload = {
                "to": sender,
                "subject": f"Re: {subject}"[:200],
                "body": (
                    "Hi,\n\nThanks for the message. I saw the request and will take care of it.\n\nBest,"
                ),
                "source_id": summary.get("provider_message_id") or summary.get("source_id"),
            }
            proposal, _ = service.propose(
                user_id=user_id,
                action_type="prepare_email_draft",
                payload=payload,
                explanation=f"'{subject[:80]}' looks like it needs a reply.",
                source_type="email",
                source_id=str(payload["source_id"] or ""),
            )
            proposals.append(proposal)
        return proposals
