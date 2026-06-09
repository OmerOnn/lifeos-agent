from __future__ import annotations

from pydantic import BaseModel, Field
from typing import Any, Optional


class EmailItem(BaseModel):
    sender: str
    subject: str
    body: str
    received_at: Optional[str] = None


class CalendarEvent(BaseModel):
    title: str
    start: str
    end: str
    location: Optional[str] = None
    description: Optional[str] = None


class IngestRequest(BaseModel):
    emails: list[EmailItem] = Field(default_factory=list)
    calendar_events: list[CalendarEvent] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class AskRequest(BaseModel):
    question: str
    top_k: int = 8


class DailyBriefRequest(BaseModel):
    date: Optional[str] = None


class RetrievedChunk(BaseModel):
    id: str
    text: str
    score: float
    metadata: dict[str, Any]


class TaskItem(BaseModel):
    id: Optional[int] = None
    title: str
    due_date: Optional[str] = None
    priority: str = "medium"
    status: str = "open"
    source_type: Optional[str] = None
    source_id: Optional[str] = None
    reason: Optional[str] = None


class DailyBrief(BaseModel):
    headline: str
    focus_items: list[dict[str, Any]]
    suggested_schedule: list[dict[str, Any]]
    drafts: list[dict[str, Any]]
    retrieval_trace: list[dict[str, Any]] = Field(default_factory=list)
    agent_trace: list[dict[str, Any]] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    llm_mode: str = "demo"


class AskResponse(BaseModel):
    answer: str
    sources: list[RetrievedChunk]
