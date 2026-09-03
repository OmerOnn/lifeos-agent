"""Human-approval endpoints for proposed actions.

Approving an internal action (create_task / update_task_status) executes it.
Approving an outward-facing action (email draft, calendar event) records the
approval and explains why it was not executed: LifeOS holds read-only Google
scopes in this version.
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Query

from backend.app.api.deps import current_user_id
from backend.app.models.schemas import (
    ProposalCreateRequest,
    ProposalDecisionRequest,
    ProposalItem,
)
from backend.app.services.proposals import ACTION_TYPES, EXECUTABLE_TYPES, ProposalService

router = APIRouter(prefix="/proposals", tags=["proposals"])


@router.get("", response_model=List[ProposalItem])
def list_proposals(
    status: str = Query(default="pending"),
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str = Depends(current_user_id),
) -> List[Dict[str, Any]]:
    return ProposalService().list_proposals(user_id, status=status, limit=limit)


@router.post("", response_model=ProposalItem, status_code=201)
def create_proposal(
    payload: ProposalCreateRequest, user_id: str = Depends(current_user_id)
) -> Dict[str, Any]:
    proposal, _created = ProposalService().propose(
        user_id=user_id,
        action_type=payload.action_type,
        payload=payload.payload,
        explanation=payload.explanation,
        source_type=payload.source_type,
        source_id=payload.source_id,
    )
    return proposal


@router.get("/types")
def proposal_types() -> Dict[str, Any]:
    return {
        "action_types": sorted(ACTION_TYPES),
        "executable_on_approval": sorted(EXECUTABLE_TYPES),
        "blocked_by_read_only_scopes": sorted(ACTION_TYPES - EXECUTABLE_TYPES),
        "note": "Gmail and Calendar are read-only in this version. Approving an email or "
        "calendar action stores it for a future write-enabled release; nothing is sent.",
    }


@router.get("/{proposal_id}", response_model=ProposalItem)
def get_proposal(proposal_id: str, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    return ProposalService().get(user_id, proposal_id)


@router.post("/{proposal_id}/approve", response_model=ProposalItem)
def approve(proposal_id: str, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    return ProposalService().approve(user_id, proposal_id)


@router.post("/{proposal_id}/reject", response_model=ProposalItem)
def reject(
    proposal_id: str,
    payload: ProposalDecisionRequest = ProposalDecisionRequest(),
    user_id: str = Depends(current_user_id),
) -> Dict[str, Any]:
    return ProposalService().reject(user_id, proposal_id, note=payload.note)
