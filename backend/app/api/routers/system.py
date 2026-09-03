"""Health, status, tool catalogue, privacy disclosure and data deletion."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, Query

from backend.app.api.deps import current_user_id
from backend.app.auth.credentials import GoogleCredentialManager
from backend.app.core.config import get_settings
from backend.app.core.crypto import token_encryption_available
from backend.app.core.migrations import LATEST_VERSION, current_version
from backend.app.models.schemas import DeletionResponse
from backend.app.services.scheduler import get_scheduler
from backend.app.tools.registry import describe_tools
from backend.app.tools.tool_hub import ToolHub

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> Dict[str, Any]:
    settings = get_settings()
    return {
        "status": "ok",
        "service": "lifeos-agent",
        "version": "1.0.0",
        "data_mode": settings.data_mode,
        "tool_mode": settings.tool_mode,
        "schema_version": current_version(),
        "schema_latest": LATEST_VERSION,
        "llm_mode": "openai" if settings.openai_api_key else "demo",
        "embedding_provider": settings.embedding_provider,
        "scheduler": get_scheduler().status()["running"],
    }


@router.get("/status")
def status(user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    settings = get_settings()
    hub = ToolHub(user_id)
    from backend.app.services.vector_store import VectorStore

    return {
        "user_id": user_id,
        "data_mode": settings.data_mode,
        "tools": hub.health(),
        "google": GoogleCredentialManager().status(user_id),
        "scheduler": get_scheduler().status(),
        "vector_store": VectorStore().stats(),
        "privacy": {
            "planner_use_summaries_only": settings.planner_use_summaries_only,
            "max_email_chars": settings.privacy_max_email_chars,
            "max_subject_chars": settings.privacy_max_subject_chars,
            "max_document_chars": settings.privacy_max_document_chars,
            "max_context_chars": settings.privacy_max_context_chars,
            "token_encryption_configured": token_encryption_available(),
        },
        "schedule": {
            "timezone": settings.user_timezone,
            "working_hours": f"{settings.working_hours_start}-{settings.working_hours_end}",
            "daily_brief_time": settings.daily_brief_time,
        },
    }


@router.get("/tools")
def list_tools(user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    hub = ToolHub(user_id)
    return {
        "execution_mode": hub.execution_mode,
        "data_mode": hub.data_mode,
        "note": (
            "internal = in-process registry; mcp = official MCP SDK over stdio; "
            "http = the LifeOS HTTP tool bridge, which is NOT the MCP protocol."
        ),
        "tools": describe_tools(),
    }


@router.get("/tools/health")
def tools_health(user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    return ToolHub(user_id).health()


@router.get("/privacy")
def privacy_disclosure() -> Dict[str, Any]:
    """What is stored locally, what leaves the machine, and what this does not protect."""
    settings = get_settings()
    sends_to_openai = bool(settings.openai_api_key)
    return {
        "stored_locally": {
            "sqlite": [
                "users and (encrypted) Google refresh/access tokens",
                "email metadata and bodies fetched from Gmail",
                "calendar events",
                "tasks",
                "draft replies",
                "action proposals",
                "conversations and chat messages",
                "generated daily briefs",
                "sync state",
            ],
            "chroma": ["chunked text + embeddings of emails, events, documents and notes"],
            "location": {"sqlite": settings.sqlite_path, "chroma": settings.chroma_path},
        },
        "sent_to_openai": {
            "enabled": sends_to_openai,
            "what": (
                [
                    "sanitized email SUMMARIES (never raw bodies)",
                    "sanitized, truncated retrieved chunks",
                    "task titles, calendar titles and times",
                    "your chat messages and a rolling conversation summary",
                ]
                if sends_to_openai
                else []
            ),
            "never": ["OAuth tokens", "raw email bodies", "attachment contents"],
            "note": "With no OPENAI_API_KEY, nothing leaves the machine and LifeOS runs "
            "deterministically.",
        },
        "sent_to_google": {
            "what": ["OAuth token requests and read-only Gmail/Calendar API reads"],
            "scopes": ["openid", "email", "profile", "gmail.readonly", "calendar.readonly"],
            "writes": "none - LifeOS cannot send mail or modify a calendar",
        },
        "limitations": [
            "Redaction is regex-based and will miss PII formats it does not know.",
            "Prompt-injection detection is pattern-based; a novel phrasing can evade it.",
            "Sanitized summaries still contain personal information by necessity.",
            "The rate limiter is per process, not shared across workers.",
            "This is defence in depth, not a security guarantee.",
        ],
        "deletion": "DELETE /me/data removes everything stored for the current user.",
    }


@router.delete("/me/data", response_model=DeletionResponse)
def delete_my_data(
    confirm: bool = Query(default=False, description="Must be true; this is irreversible."),
    user_id: str = Depends(current_user_id),
) -> Dict[str, Any]:
    from backend.app.core.errors import ValidationError
    from backend.app.services.sql_store import SQLStore
    from backend.app.services.vector_store import VectorStore

    if not confirm:
        raise ValidationError("Pass ?confirm=true to delete all stored data for this user.")
    deleted = SQLStore().delete_all_user_data(user_id)
    vector_ok = True
    try:
        VectorStore().delete_user(user_id)
    except Exception:
        vector_ok = False
    return {
        "deleted": deleted,
        "vector_chunks_removed": vector_ok,
        "message": "All LifeOS data for this user was deleted, including stored Google "
        "credentials and sessions. Reconnect Google to start again.",
    }


@router.get("/scheduler/status")
def scheduler_status() -> Dict[str, Any]:
    return get_scheduler().status()


@router.post("/scheduler/run/{job_id}")
def run_job_now(job_id: str, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    """Trigger a background job immediately (useful for verifying setup)."""
    from backend.app.core.errors import ValidationError
    from backend.app.services import scheduler as scheduler_module

    jobs = {
        "gmail_sync": scheduler_module.job_sync_gmail,
        "calendar_sync": scheduler_module.job_sync_calendar,
        "daily_brief": scheduler_module.job_daily_brief,
    }
    if job_id not in jobs:
        raise ValidationError(f"Unknown job '{job_id}'.", details={"available": sorted(jobs)})
    return {"job": job_id, "result": jobs[job_id]()}


@router.get("/users/me")
def whoami(user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    from backend.app.services.user_store import UserStore

    user = UserStore().get_user(user_id) or {"id": user_id}
    return {
        "id": user.get("id"),
        "email": user.get("email"),
        "display_name": user.get("display_name"),
        "timezone": user.get("timezone"),
        "is_local": bool(user.get("is_local")),
    }
