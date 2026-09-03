"""API request/response models.

Response models are permissive where the payload is genuinely open-ended
(traces, tool results) and strict where shape matters. The important fix from
v0.2: `DailyBrief` now declares `privacy_report`, so FastAPI stops silently
dropping it from the response.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


# ------------------------------------------------------------------ ingestion
class EmailItem(BaseModel):
    sender: str
    subject: str
    body: str
    received_at: Optional[str] = None


class CalendarEventItem(BaseModel):
    title: str
    start: str
    end: str
    location: Optional[str] = None
    description: Optional[str] = None


# Kept under the old name for backwards compatibility.
CalendarEvent = CalendarEventItem


class IngestRequest(BaseModel):
    emails: List[EmailItem] = Field(default_factory=list)
    calendar_events: List[CalendarEventItem] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


# ----------------------------------------------------------------------- ask
class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=8, ge=1, le=50)


class RetrievedChunk(BaseModel):
    id: Optional[str] = None
    text: str = ""
    score: Optional[float] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class SourceItem(BaseModel):
    source_type: str
    id: Optional[str] = None
    label: str = ""
    text: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)
    injection_flags: List[str] = Field(default_factory=list)


class AskResponse(BaseModel):
    answer: str
    sources: List[SourceItem] = Field(default_factory=list)
    tools_used: List[str] = Field(default_factory=list)
    agent_trace: List[Dict[str, Any]] = Field(default_factory=list)
    privacy_report: Dict[str, Any] = Field(default_factory=dict)
    llm_mode: str = "demo"
    data_mode: str = "demo"
    errors: List[Dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------- chat
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: Optional[str] = Field(default=None, max_length=64)
    channel: str = Field(default="web", max_length=32)

    @field_validator("channel")
    @classmethod
    def _known_channel(cls, value: str) -> str:
        # 'whatsapp' is intentionally absent: no WhatsApp integration exists.
        allowed = {"web", "api", "cli", "ask"}
        if value not in allowed:
            raise ValueError(f"channel must be one of {sorted(allowed)}")
        return value


class ChatResponse(BaseModel):
    conversation_id: Optional[str] = None
    message_id: Optional[str] = None
    answer: str
    intent: str = "general_question"
    routing_mode: str = "deterministic"
    routing_reason: str = ""
    tools_used: List[str] = Field(default_factory=list)
    agent_trace: List[Dict[str, Any]] = Field(default_factory=list)
    sources: List[SourceItem] = Field(default_factory=list)
    privacy_report: Dict[str, Any] = Field(default_factory=dict)
    errors: List[Dict[str, Any]] = Field(default_factory=list)
    llm_mode: str = "demo"
    data_mode: str = "demo"
    execution_mode: str = "internal"


class ConversationSummary(BaseModel):
    id: str
    title: Optional[str] = None
    channel: str = "web"
    message_count: int = 0
    created_at: str
    updated_at: str
    summary: Optional[str] = None


class ChatMessageItem(BaseModel):
    id: str
    role: str
    content: str
    created_at: str
    tool_trace: List[Dict[str, Any]] = Field(default_factory=list)
    sources: List[Dict[str, Any]] = Field(default_factory=list)


# --------------------------------------------------------------------- brief
class DailyBrief(BaseModel):
    id: Optional[str] = None
    headline: str
    focus_items: List[Dict[str, Any]] = Field(default_factory=list)
    suggested_schedule: List[Dict[str, Any]] = Field(default_factory=list)
    drafts: List[Dict[str, Any]] = Field(default_factory=list)
    proposals: List[Dict[str, Any]] = Field(default_factory=list)
    free_slots: List[Dict[str, Any]] = Field(default_factory=list)
    calendar_events: List[Dict[str, Any]] = Field(default_factory=list)
    retrieval_trace: List[Dict[str, Any]] = Field(default_factory=list)
    agent_trace: List[Dict[str, Any]] = Field(default_factory=list)
    missing_information: List[str] = Field(default_factory=list)
    task_extraction: Dict[str, Any] = Field(default_factory=dict)
    # Declared explicitly: without this field FastAPI strips it from the response.
    privacy_report: Dict[str, Any] = Field(default_factory=dict)
    errors: List[Dict[str, Any]] = Field(default_factory=list)
    llm_mode: str = "demo"
    data_mode: str = "demo"
    execution_mode: str = "internal"
    timezone: Optional[str] = None
    date: Optional[str] = None
    generated_at: Optional[str] = None


class StoredBriefSummary(BaseModel):
    id: str
    brief_date: str
    generated_at: str
    data_mode: str
    llm_mode: str
    trigger: str


# --------------------------------------------------------------------- tasks
class TaskItem(BaseModel):
    id: Optional[int] = None
    title: str
    description: Optional[str] = None
    due_date: Optional[str] = None
    priority: str = "medium"
    status: str = "open"
    source_type: Optional[str] = None
    source_id: Optional[str] = None
    source_provider_id: Optional[str] = None
    reason: Optional[str] = None
    estimated_minutes: Optional[int] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    completed_at: Optional[str] = None


class TaskCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: Optional[str] = Field(default=None, max_length=2000)
    due_date: Optional[str] = Field(default=None, max_length=64)
    priority: str = "medium"
    estimated_minutes: Optional[int] = Field(default=None, ge=5, le=480)
    reason: Optional[str] = Field(default=None, max_length=500)

    @field_validator("priority")
    @classmethod
    def _priority(cls, value: str) -> str:
        if value not in {"high", "medium", "low"}:
            raise ValueError("priority must be high, medium or low")
        return value


class TaskUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=300)
    description: Optional[str] = Field(default=None, max_length=2000)
    due_date: Optional[str] = Field(default=None, max_length=64)
    priority: Optional[str] = None
    status: Optional[str] = None
    estimated_minutes: Optional[int] = Field(default=None, ge=5, le=480)

    @field_validator("status")
    @classmethod
    def _status(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in {"open", "completed", "dismissed"}:
            raise ValueError("status must be open, completed or dismissed")
        return value

    @field_validator("priority")
    @classmethod
    def _priority(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in {"high", "medium", "low"}:
            raise ValueError("priority must be high, medium or low")
        return value


# ----------------------------------------------------------------- proposals
class ProposalCreateRequest(BaseModel):
    action_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    explanation: str = Field(default="", max_length=1000)
    source_type: Optional[str] = None
    source_id: Optional[str] = None


class ProposalItem(BaseModel):
    id: str
    action_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    explanation: Optional[str] = None
    status: str
    source_type: Optional[str] = None
    source_id: Optional[str] = None
    created_at: str
    decided_at: Optional[str] = None
    executed_at: Optional[str] = None
    result: Optional[Dict[str, Any]] = None


class ProposalDecisionRequest(BaseModel):
    note: str = Field(default="", max_length=500)


# ---------------------------------------------------------------------- auth
class GoogleStatusResponse(BaseModel):
    connected: bool
    status: str
    google_email: Optional[str] = None
    scopes: List[str] = Field(default_factory=list)
    connected_at: Optional[str] = None
    last_refresh_at: Optional[str] = None
    access_token_expires_at: Optional[str] = None
    needs_reauth: bool = False
    oauth_configured: bool = False
    encryption_configured: bool = False
    data_mode: str = "demo"
    message: str = ""


class DisconnectResponse(BaseModel):
    disconnected: bool
    credentials_deleted: bool
    revoked_at_google: bool
    message: str


# --------------------------------------------------------------------- misc
class SyncResponse(BaseModel):
    ok: bool
    reset: bool = False
    data_mode: str
    execution_mode: str
    timezone: Optional[str] = None
    synced_at: Optional[str] = None
    counts: Dict[str, int] = Field(default_factory=dict)
    results: List[Dict[str, Any]] = Field(default_factory=list)
    agent_trace: List[Dict[str, Any]] = Field(default_factory=list)


class DeletionResponse(BaseModel):
    deleted: Dict[str, int]
    vector_chunks_removed: bool
    message: str
