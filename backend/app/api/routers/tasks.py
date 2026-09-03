"""Task lifecycle endpoints: open / completed / dismissed."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query

from backend.app.api.deps import current_user_id
from backend.app.core.errors import NotFoundError, ValidationError
from backend.app.models.schemas import TaskCreateRequest, TaskItem, TaskUpdateRequest
from backend.app.services.sql_store import SQLStore

router = APIRouter(prefix="/tasks", tags=["tasks"])
VALID_STATUS = {"open", "completed", "dismissed", "all"}


@router.get("", response_model=List[TaskItem])
def list_tasks(
    status: str = Query(default="open"),
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str = Depends(current_user_id),
) -> List[Dict[str, Any]]:
    if status not in VALID_STATUS:
        raise ValidationError(f"status must be one of {sorted(VALID_STATUS)}.")
    return SQLStore().list_tasks(user_id, status=None if status == "all" else status, limit=limit)


@router.post("", response_model=TaskItem, status_code=201)
def create_task(
    payload: TaskCreateRequest, user_id: str = Depends(current_user_id)
) -> Dict[str, Any]:
    store = SQLStore()
    task_id, _created = store.upsert_task(
        user_id=user_id,
        title=payload.title,
        description=payload.description,
        due_date=payload.due_date,
        priority=payload.priority,
        source_type="manual",
        source_id=None,
        reason=payload.reason,
        estimated_minutes=payload.estimated_minutes,
    )
    task = store.get_task(user_id, task_id)
    if task is None:
        raise NotFoundError("Task could not be created.")
    return task


@router.get("/{task_id}", response_model=TaskItem)
def get_task(task_id: int, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    task = SQLStore().get_task(user_id, task_id)
    if task is None:
        raise NotFoundError(f"No task {task_id} for this user.")
    return task


@router.patch("/{task_id}", response_model=TaskItem)
def update_task(
    task_id: int, payload: TaskUpdateRequest, user_id: str = Depends(current_user_id)
) -> Dict[str, Any]:
    store = SQLStore()
    if store.get_task(user_id, task_id) is None:
        raise NotFoundError(f"No task {task_id} for this user.")
    task = store.update_task(user_id, task_id, **payload.model_dump(exclude_none=True))
    if task is None:
        raise NotFoundError(f"No task {task_id} for this user.")
    return task


@router.post("/{task_id}/complete", response_model=TaskItem)
def complete_task(task_id: int, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    return update_task(task_id, TaskUpdateRequest(status="completed"), user_id)


@router.post("/{task_id}/dismiss", response_model=TaskItem)
def dismiss_task(task_id: int, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    return update_task(task_id, TaskUpdateRequest(status="dismissed"), user_id)


@router.post("/{task_id}/reopen", response_model=TaskItem)
def reopen_task(task_id: int, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    return update_task(task_id, TaskUpdateRequest(status="open"), user_id)


@router.get("/{task_id}/source", response_model=Optional[Dict[str, Any]])
def task_source(task_id: int, user_id: str = Depends(current_user_id)) -> Optional[Dict[str, Any]]:
    """The email a task was extracted from, if any."""
    store = SQLStore()
    task = store.get_task(user_id, task_id)
    if task is None:
        raise NotFoundError(f"No task {task_id} for this user.")
    if task.get("source_type") != "email" or not task.get("source_id"):
        return None
    email = store.get_email(user_id, provider_message_id=str(task["source_id"]))
    if not email:
        return None
    # Body is deliberately excluded: this endpoint is a link, not a mail reader.
    return {
        "id": email["id"],
        "provider_message_id": email.get("provider_message_id"),
        "sender": email.get("sender"),
        "subject": email.get("subject"),
        "received_at": email.get("received_at"),
        "summary": email.get("summary"),
    }
