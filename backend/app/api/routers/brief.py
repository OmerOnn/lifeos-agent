"""Daily brief endpoints."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query

from backend.app.agents.brief_workflow import DailyBriefWorkflow
from backend.app.api.deps import current_user_id
from backend.app.core.errors import NotFoundError
from backend.app.models.schemas import DailyBrief, StoredBriefSummary
from backend.app.services.sql_store import SQLStore

router = APIRouter(tags=["brief"])


@router.post("/brief", response_model=DailyBrief)
def generate_brief(
    date: Optional[str] = Query(default=None, max_length=32),
    user_id: str = Depends(current_user_id),
) -> Dict[str, Any]:
    """Run the deterministic daily-brief workflow and store the result."""
    return DailyBriefWorkflow(user_id).run(date=date, trigger="manual")


# The V2 name, kept so existing clients and docs keep working.
@router.post("/brief/agentic", response_model=DailyBrief)
def generate_agentic_brief(
    date: Optional[str] = Query(default=None, max_length=32),
    user_id: str = Depends(current_user_id),
) -> Dict[str, Any]:
    return DailyBriefWorkflow(user_id).run(date=date, trigger="manual")


@router.get("/brief/latest", response_model=DailyBrief)
def latest_brief(
    date: Optional[str] = Query(default=None, max_length=32),
    user_id: str = Depends(current_user_id),
) -> Dict[str, Any]:
    stored = SQLStore().latest_brief(user_id, brief_date=date)
    if not stored:
        raise NotFoundError(
            "No stored brief yet. Generate one with POST /brief, or enable the scheduler."
        )
    payload = stored["payload"]
    payload["id"] = stored["id"]
    payload.setdefault("generated_at", stored["generated_at"])
    return payload


@router.get("/brief/history", response_model=List[StoredBriefSummary])
def brief_history(
    limit: int = Query(default=10, ge=1, le=50), user_id: str = Depends(current_user_id)
) -> List[Dict[str, Any]]:
    return SQLStore().list_briefs(user_id, limit=limit)
