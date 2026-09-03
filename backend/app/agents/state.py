"""Shared, explicitly-typed agent state.

Both workflows (deterministic daily brief, bounded chat) use this one shape so
a node written for one is readable in the other.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, TypedDict


class LifeOSState(TypedDict, total=False):
    # ---- request
    user_id: str
    question: str
    date: Optional[str]
    data_mode: str
    execution_mode: str
    timezone: str

    # ---- routing
    intent: str
    routed_tools: List[Dict[str, Any]]
    routing_mode: str
    routing_reason: str

    # ---- raw tool output (never goes to the LLM directly)
    raw_emails: List[Dict[str, Any]]
    events: List[Dict[str, Any]]
    tasks: List[Dict[str, Any]]
    retrieved: List[Dict[str, Any]]
    free_slots: List[Dict[str, Any]]

    # ---- sanitized, LLM-facing
    email_summaries: List[Dict[str, Any]]
    context_blocks: List[Any]  # List[SanitizedBlock]
    privacy_report: Dict[str, Any]
    # Intermediate privacy state. These MUST be declared: LangGraph drops any
    # key that is not part of the state schema, which silently emptied the
    # privacy report when they were passed as undeclared keys.
    filter_result: Dict[str, Any]
    summarizer_mode: str

    # ---- output
    answer: str
    brief: Dict[str, Any]
    schedule: List[Dict[str, Any]]
    proposals: List[Dict[str, Any]]
    extraction: Dict[str, Any]
    sources: List[Dict[str, Any]]
    agent_trace: List[Dict[str, Any]]
    errors: List[Dict[str, Any]]
    llm_mode: str


def new_state(user_id: str, **kwargs: Any) -> LifeOSState:
    state: LifeOSState = {
        "user_id": user_id,
        "agent_trace": [],
        "errors": [],
        "raw_emails": [],
        "events": [],
        "tasks": [],
        "retrieved": [],
        "free_slots": [],
        "email_summaries": [],
        "context_blocks": [],
        "sources": [],
    }
    state.update(kwargs)  # type: ignore[typeddict-item]
    return state
