"""The specialized agents.

Each agent owns one concern, declares the tools it is allowed to use, and is a
plain `state -> state` function so it can be unit-tested without a graph.

Error handling note: every node catches its own failures and records them in
`state["errors"]`. The old design wrapped the whole pipeline in one try/except,
which re-ran every node from the start on any inner bug (executing side effects
twice) and hid the real traceback. Failures are now local and visible.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timezone as dt_timezone
from typing import Any, Dict, List, Optional

from backend.app.agents.state import LifeOSState
from backend.app.core.logging import get_logger
from backend.app.services import timeutils
from backend.app.services.llm import LLMService
from backend.app.services.privacy import PrivacyGuard
from backend.app.tools.tool_hub import ToolHub

logger = get_logger(__name__)


class BaseAgent:
    name = "Agent"
    allowed_tools: List[str] = []

    def __init__(self, hub: ToolHub):
        self.hub = hub

    def call(self, tool: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.hub.call(
            tool, arguments or {}, allowed_tools=self.allowed_tools, agent=self.name
        )

    def _record_error(self, state: LifeOSState, result: Dict[str, Any]) -> None:
        error = result.get("error") or {}
        state.setdefault("errors", []).append(
            {
                "agent": self.name,
                "tool": result.get("tool"),
                "code": error.get("code", "unknown"),
                "message": error.get("message", "Tool call failed."),
                "details": error.get("details", {}),
            }
        )


class GmailAgent(BaseAgent):
    name = "GmailAgent"
    allowed_tools = [
        "gmail.search_emails",
        "gmail.get_recent_emails",
        "gmail.get_unread_emails",
        "gmail.find_action_emails",
        "gmail.get_email",
    ]

    def collect_action_emails(
        self, state: LifeOSState, limit: int = 15, days: int = 3
    ) -> LifeOSState:
        result = self.call("gmail.find_action_emails", {"limit": limit, "days": days})
        if result["ok"]:
            state["raw_emails"] = result["items"]
        else:
            state["raw_emails"] = []
            self._record_error(state, result)
        return state


class CalendarAgent(BaseAgent):
    name = "CalendarAgent"
    allowed_tools = [
        "calendar.get_today_events",
        "calendar.get_events",
        "calendar.get_upcoming_events",
        "calendar.find_free_slots",
    ]

    def collect_day(self, state: LifeOSState, date: Optional[str] = None) -> LifeOSState:
        events = self.call("calendar.get_today_events", {"date": date or "today"})
        if events["ok"]:
            state["events"] = events["items"]
        else:
            state["events"] = []
            self._record_error(state, events)

        slots = self.call("calendar.find_free_slots", {"date": date or "today", "min_minutes": 20})
        if slots["ok"]:
            state["free_slots"] = slots["items"]
        else:
            state["free_slots"] = []
            self._record_error(state, slots)
        return state


class TaskAgent(BaseAgent):
    name = "TaskAgent"
    allowed_tools = [
        "tasks.get_open_tasks",
        "tasks.get_tasks",
        "tasks.create_task",
        "tasks.update_task_status",
    ]

    def collect_open_tasks(self, state: LifeOSState, limit: int = 30) -> LifeOSState:
        result = self.call("tasks.get_open_tasks", {"limit": limit})
        if result["ok"]:
            state["tasks"] = result["items"]
        else:
            state["tasks"] = []
            self._record_error(state, result)
        return state

    def persist_extracted_tasks(self, state: LifeOSState) -> LifeOSState:
        """Write the tasks the summarizer found, then re-read the open list."""
        from backend.app.services.task_extraction import TaskExtractor

        summaries = state.get("email_summaries", [])
        extraction = TaskExtractor().extract_from_summaries(state["user_id"], summaries)
        state["extraction"] = extraction
        state.setdefault("agent_trace", []).append(
            {
                "agent": self.name,
                "tool": "tasks.extract_from_email_summaries",
                "arguments": {"summaries": len(summaries)},
                "ok": True,
                "result_count": len(extraction["created"]),
                "execution_mode": "internal",
                "data_mode": self.hub.data_mode,
                "duration_ms": 0.0,
                "attempts": 1,
                "error_code": None,
            }
        )
        return self.collect_open_tasks(state)


class DocumentAgent(BaseAgent):
    name = "DocumentAgent"
    allowed_tools = ["documents.search_documents", "documents.list_documents"]

    def retrieve(
        self, state: LifeOSState, query: Optional[str] = None, top_k: int = 5
    ) -> LifeOSState:
        # Built from the *summaries*, never from raw bodies.
        derived = (
            query
            or " ".join(
                f"{summary.get('subject', '')} {summary.get('suggested_action', '')}"
                for summary in state.get("email_summaries", [])[:5]
            ).strip()
        )
        if not derived:
            derived = "documents and notes relevant to today"
        result = self.call("documents.search_documents", {"query": derived[:400], "top_k": top_k})
        if result["ok"]:
            state["retrieved"] = result["items"]
        else:
            state["retrieved"] = []
            self._record_error(state, result)
        return state


class PrivacySummarizerAgent:
    """The privacy boundary. Everything downstream reads only its output."""

    name = "PrivacySummarizerAgent"

    def __init__(
        self, hub: ToolHub, llm: Optional[LLMService] = None, privacy: Optional[PrivacyGuard] = None
    ):
        self.hub = hub
        self.llm = llm or LLMService()
        self.privacy = privacy or PrivacyGuard()

    def summarize(self, state: LifeOSState) -> LifeOSState:
        """Sanitize + summarize raw email, then DROP the raw bodies from state.

        This is the only place raw message bodies are ever read. After this
        node `state["raw_emails"]` is empty, so no later node - and therefore
        no LLM prompt - can reach them even by mistake.
        """
        raw_emails = state.get("raw_emails", [])
        filter_result = self.privacy.filter_and_sanitize_emails(raw_emails)
        summary_result = self.llm.summarize_emails_for_planner(filter_result["kept"])
        summaries = summary_result.get("summaries", [])

        state["email_summaries"] = summaries
        state["raw_emails"] = []
        state["filter_result"] = filter_result
        state["summarizer_mode"] = summary_result.get("mode", "demo")

        state.setdefault("agent_trace", []).append(
            {
                "agent": self.name,
                "tool": "privacy.filter_and_summarize_emails",
                "arguments": {"raw_emails": len(raw_emails)},
                "ok": True,
                "result_count": len(summaries),
                "execution_mode": "internal",
                "data_mode": self.hub.data_mode,
                "duration_ms": 0.0,
                "attempts": 1,
                "error_code": None,
                "note": f"{filter_result['estimated_reduction_percent']}% of characters removed "
                "before any LLM call",
            }
        )
        return state

    def build_context(self, state: LifeOSState) -> LifeOSState:
        """Assemble the sanitized, fenced blocks the LLM is allowed to see."""
        filter_result = state.get("filter_result") or {}
        blocks = self.privacy.blocks_from_email_summaries(state.get("email_summaries", []))
        blocks += self.privacy.sanitize_retrieved_chunks(state.get("retrieved", []))
        blocks += self.privacy.blocks_from_records(
            state.get("events", []),
            source_type="calendar_event",
            fields=["title", "start_local", "end_local", "location", "description"],
            id_field="provider_event_id",
        )
        blocks += self.privacy.blocks_from_records(
            state.get("tasks", []),
            source_type="task",
            fields=["title", "due_date", "priority", "reason", "status"],
        )
        state["context_blocks"] = blocks
        state["privacy_report"] = self.privacy.build_report(
            filter_result=filter_result,
            blocks=blocks,
            summarizer_mode=str(state.get("summarizer_mode") or "demo"),
        )
        state.setdefault("agent_trace", []).append(
            {
                "agent": self.name,
                "tool": "privacy.build_untrusted_context",
                "arguments": {"blocks": len(blocks)},
                "ok": True,
                "result_count": len(blocks),
                "execution_mode": "internal",
                "data_mode": self.hub.data_mode,
                "duration_ms": 0.0,
                "attempts": 1,
                "error_code": None,
            }
        )
        return state


class PlannerAgent:
    """The only node that produces the final plan. It sees summaries, not mail."""

    name = "PlannerAgent"

    def __init__(self, llm: Optional[LLMService] = None):
        self.llm = llm or LLMService()

    def plan(self, state: LifeOSState) -> LifeOSState:
        from backend.app.services.privacy import SanitizedBlock
        from backend.app.services.scheduling import build_schedule

        tasks = state.get("tasks", [])
        events = state.get("events", [])
        schedule = build_schedule(
            tasks, state.get("free_slots", []), events, timezone_name=state.get("timezone")
        )
        state["schedule"] = schedule

        document_blocks = [
            block
            for block in state.get("context_blocks", [])
            if isinstance(block, SanitizedBlock)
            and block.source_type not in {"email_summary", "task", "calendar_event"}
        ]

        plan = self.llm.generate_daily_plan(
            email_summaries=state.get("email_summaries", []),
            events=events,
            tasks=tasks,
            document_blocks=document_blocks,
            free_slots=state.get("free_slots", []),
            proposed_schedule=schedule,
            timezone_name=state.get("timezone") or "UTC",
        )

        missing = list(plan.get("missing_information") or [])
        for error in state.get("errors", []):
            missing.append(f"{error['agent']}: {error['message']}")

        state["llm_mode"] = plan.get("mode", self.llm.mode())
        state["brief"] = {
            "headline": plan.get("headline") or "Daily plan ready.",
            "focus_items": plan.get("focus_items") or [],
            "suggested_schedule": plan.get("suggested_schedule") or schedule,
            "drafts": plan.get("drafts") or [],
            "free_slots": state.get("free_slots", []),
            "calendar_events": events,
            "retrieval_trace": state.get("retrieved", []),
            "agent_trace": state.get("agent_trace", []),
            "missing_information": missing,
            "privacy_report": state.get("privacy_report", {}),
            "errors": state.get("errors", []),
            "task_extraction": state.get("extraction", {}),
            "llm_mode": state["llm_mode"],
            "data_mode": state.get("data_mode", "demo"),
            "execution_mode": state.get("execution_mode", "internal"),
            "timezone": state.get("timezone") or "UTC",
            "date": state.get("date") or timeutils.today_in_tz().isoformat(),
            "generated_at": datetime.now(dt_timezone.utc).isoformat(),
        }
        return state
