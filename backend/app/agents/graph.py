"""Backwards-compatible facade over the refactored agent layer.

`LifeOSAgentGraph` used to hold the whole implementation. It is now a thin
adapter so existing callers (and the older endpoints) keep working while the
real logic lives in:

    agents/supervisor.py      routing
    agents/agents.py          the specialized agents
    agents/brief_workflow.py  the deterministic daily brief
    agents/chat_workflow.py   the bounded conversational turn
    tools/tool_hub.py         tool execution, tracing, errors
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from backend.app.agents.brief_workflow import DailyBriefWorkflow
from backend.app.agents.chat_workflow import ChatService
from backend.app.core.config import get_settings
from backend.app.services.sync import SyncService


class LifeOSAgentGraph:
    def __init__(
        self, user_id: str, *, data_mode: Optional[str] = None, execution_mode: Optional[str] = None
    ):
        self.settings = get_settings()
        self.user_id = user_id
        self.data_mode = data_mode
        self.execution_mode = execution_mode

    # ---------------------------------------------------------------- chat
    def chat(
        self, message: str, conversation_id: Optional[str] = None, channel: str = "web"
    ) -> Dict[str, Any]:
        return ChatService(
            self.user_id, data_mode=self.data_mode, execution_mode=self.execution_mode
        ).handle_message(message, conversation_id=conversation_id, channel=channel)

    def ask(self, question: str, top_k: int = 8) -> Dict[str, Any]:
        """Legacy one-shot question. Same routing and privacy path as /chat,
        just without conversation persistence."""
        result = ChatService(
            self.user_id, data_mode=self.data_mode, execution_mode=self.execution_mode
        ).handle_message(question, persist=False, channel="ask")
        return {
            "answer": result["answer"],
            "sources": result["sources"][:top_k],
            "tools_used": result["tools_used"],
            "agent_trace": result["agent_trace"],
            "privacy_report": result["privacy_report"],
            "llm_mode": result["llm_mode"],
            "data_mode": result["data_mode"],
            "errors": result["errors"],
        }

    # --------------------------------------------------------------- briefs
    def generate_daily_brief(
        self, date: Optional[str] = None, trigger: str = "manual"
    ) -> Dict[str, Any]:
        return DailyBriefWorkflow(
            self.user_id, data_mode=self.data_mode, execution_mode=self.execution_mode
        ).run(date=date, trigger=trigger)

    # Kept so older clients calling the V2 name still work.
    generate_agentic_daily_brief = generate_daily_brief

    # ----------------------------------------------------------------- sync
    def sync_today_context(self, reset: bool = False) -> Dict[str, Any]:
        return SyncService(
            self.user_id, data_mode=self.data_mode, execution_mode=self.execution_mode
        ).sync_today(reset=reset)
