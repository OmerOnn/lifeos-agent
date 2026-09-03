"""The scheduled daily brief: a deterministic, always-run-everything workflow.

For a brief we *want* every source, so there is no routing here. It is built as
a LangGraph `StateGraph` when the library is importable and falls back to
calling the same node functions in order when it is not.

The fallback is triggered ONLY by LangGraph being unavailable, not by a node
raising - each node handles its own errors - so a bug can no longer cause the
whole pipeline (and its writes) to run twice.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from backend.app.agents.agents import (
    CalendarAgent,
    DocumentAgent,
    GmailAgent,
    PlannerAgent,
    PrivacySummarizerAgent,
    TaskAgent,
)
from backend.app.agents.state import LifeOSState, new_state
from backend.app.core.config import get_settings
from backend.app.core.logging import get_logger
from backend.app.services import timeutils
from backend.app.services.llm import LLMService
from backend.app.services.sql_store import SQLStore
from backend.app.tools.tool_hub import ToolHub

logger = get_logger(__name__)


class DailyBriefWorkflow:
    def __init__(
        self,
        user_id: str,
        *,
        data_mode: Optional[str] = None,
        execution_mode: Optional[str] = None,
        settings: Optional[Any] = None,
    ):
        self.settings = settings or get_settings()
        self.user_id = user_id
        self.hub = ToolHub(
            user_id, data_mode=data_mode, execution_mode=execution_mode, settings=self.settings
        )
        self.llm = LLMService(self.settings)
        self.gmail = GmailAgent(self.hub)
        self.calendar = CalendarAgent(self.hub)
        self.tasks = TaskAgent(self.hub)
        self.documents = DocumentAgent(self.hub)
        self.summarizer = PrivacySummarizerAgent(self.hub, llm=self.llm)
        self.planner = PlannerAgent(self.llm)

    # --------------------------------------------------------------- nodes
    def node_gmail(self, state: LifeOSState) -> LifeOSState:
        return self.gmail.collect_action_emails(state, limit=15, days=3)

    def node_summarize(self, state: LifeOSState) -> LifeOSState:
        return self.summarizer.summarize(state)

    def node_calendar(self, state: LifeOSState) -> LifeOSState:
        return self.calendar.collect_day(state, date=state.get("date"))

    def node_tasks(self, state: LifeOSState) -> LifeOSState:
        return self.tasks.persist_extracted_tasks(state)

    def node_documents(self, state: LifeOSState) -> LifeOSState:
        return self.documents.retrieve(state, top_k=5)

    def node_context(self, state: LifeOSState) -> LifeOSState:
        return self.summarizer.build_context(state)

    def node_plan(self, state: LifeOSState) -> LifeOSState:
        state = self.planner.plan(state)
        return self._node_propose(state)

    def _node_propose(self, state: LifeOSState) -> LifeOSState:
        """Draft replies become pending proposals, never sent messages."""
        from backend.app.services.task_extraction import TaskExtractor

        proposals = TaskExtractor().propose_drafts(self.user_id, state.get("email_summaries", []))
        state["proposals"] = proposals
        brief = state.get("brief") or {}
        brief["proposals"] = proposals
        brief["drafts"] = [
            {
                "to": proposal["payload"].get("to"),
                "subject": proposal["payload"].get("subject"),
                "body": proposal["payload"].get("body"),
                "proposal_id": proposal["id"],
                "status": proposal["status"],
            }
            for proposal in proposals
        ] or brief.get("drafts", [])
        state["brief"] = brief
        return state

    # Node names are suffixed because LangGraph rejects a node whose name
    # collides with a state key ("tasks", "events", ...).
    NODE_ORDER = [
        "gmail_agent",
        "summarizer_agent",
        "calendar_agent",
        "task_agent",
        "document_agent",
        "privacy_context",
        "planner_agent",
    ]

    def _nodes(self) -> Dict[str, Any]:
        return {
            "gmail_agent": self.node_gmail,
            "summarizer_agent": self.node_summarize,
            "calendar_agent": self.node_calendar,
            "task_agent": self.node_tasks,
            "document_agent": self.node_documents,
            "privacy_context": self.node_context,
            "planner_agent": self.node_plan,
        }

    # ------------------------------------------------------------------- run
    def run(
        self, *, date: Optional[str] = None, trigger: str = "manual", persist: bool = True
    ) -> Dict[str, Any]:
        tz = timeutils.user_timezone()
        state = new_state(
            self.user_id,
            date=timeutils.resolve_date(date, tz).isoformat(),
            data_mode=self.hub.data_mode,
            execution_mode=self.hub.execution_mode,
            timezone=str(tz),
        )
        state = self._invoke(state)

        brief = state.get("brief") or {}
        brief["agent_trace"] = self.hub.trace + [
            entry
            for entry in state.get("agent_trace", [])
            if entry.get("tool", "").startswith(("privacy.", "tasks.extract"))
        ]
        brief.setdefault("errors", state.get("errors", []))

        if persist:
            brief_id = str(uuid.uuid4())
            SQLStore().save_brief(
                brief_id=brief_id,
                user_id=self.user_id,
                brief_date=str(brief.get("date") or timeutils.today_in_tz(tz).isoformat()),
                payload=brief,
                data_mode=self.hub.data_mode,
                llm_mode=str(brief.get("llm_mode", "demo")),
                trigger=trigger,
            )
            brief["id"] = brief_id
        return brief

    def _invoke(self, state: LifeOSState) -> LifeOSState:
        nodes = self._nodes()
        try:
            from langgraph.graph import END, StateGraph
        except ImportError:
            logger.info("langgraph unavailable; running nodes sequentially")
            for name in self.NODE_ORDER:
                state = nodes[name](state)
            return state

        workflow = StateGraph(LifeOSState)
        for name in self.NODE_ORDER:
            workflow.add_node(name, nodes[name])
        workflow.set_entry_point(self.NODE_ORDER[0])
        for current, following in zip(self.NODE_ORDER, self.NODE_ORDER[1:], strict=False):
            workflow.add_edge(current, following)
        workflow.add_edge(self.NODE_ORDER[-1], END)
        return workflow.compile().invoke(state)


def executed_tool_names(trace: List[Dict[str, Any]]) -> List[str]:
    return [entry["tool"] for entry in trace]
