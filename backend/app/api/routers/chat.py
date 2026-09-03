"""Conversational endpoints.

`/chat` is channel-independent: it takes a message plus an optional
conversation id and returns an answer with its sources and tool trace. A future
WhatsApp webhook would call the same `ChatService` - no WhatsApp code exists
here or anywhere else in this repository.
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Query

from backend.app.agents.chat_workflow import ChatService
from backend.app.api.deps import current_user_id
from backend.app.core.errors import NotFoundError
from backend.app.models.schemas import (
    ChatMessageItem,
    ChatRequest,
    ChatResponse,
    ConversationSummary,
)
from backend.app.services.conversation_store import ConversationStore

router = APIRouter(tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
def chat(payload: ChatRequest, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    return ChatService(user_id).handle_message(
        payload.message, conversation_id=payload.conversation_id, channel=payload.channel
    )


@router.get("/conversations", response_model=List[ConversationSummary])
def list_conversations(
    limit: int = Query(default=30, ge=1, le=100), user_id: str = Depends(current_user_id)
) -> List[Dict[str, Any]]:
    return ConversationStore().list_conversations(user_id, limit=limit)


@router.get("/conversations/{conversation_id}/messages", response_model=List[ChatMessageItem])
def list_messages(
    conversation_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    user_id: str = Depends(current_user_id),
) -> List[Dict[str, Any]]:
    store = ConversationStore()
    store.require_conversation(user_id, conversation_id)  # 404s for another user's id
    return store.list_messages(user_id, conversation_id, limit=limit)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str, user_id: str = Depends(current_user_id)
) -> Dict[str, Any]:
    if not ConversationStore().delete_conversation(user_id, conversation_id):
        raise NotFoundError("Conversation not found for this user.")
    return {"deleted": True, "conversation_id": conversation_id}


@router.get("/chat/tools")
def chat_tools(user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    """What the supervisor is allowed to call in a chat turn."""
    service = ChatService(user_id)
    return {"allowlist": service.available_tools(), "execution_mode": service.hub.execution_mode}
