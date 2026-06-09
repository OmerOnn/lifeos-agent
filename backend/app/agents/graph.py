from __future__ import annotations

from typing import Any, Dict, List, TypedDict

from backend.app.services.llm import LLMService
from backend.app.services.planner import create_daily_schedule, draft_reply_for_email, extract_due_hint, task_title_from_email
from backend.app.services.privacy import PrivacyFilter
from backend.app.services.reranker import SimpleReRanker
from backend.app.services.sql_store import SQLStore
from backend.app.services.vector_store import VectorStore
from backend.app.tools.mcp_tool_hub import MCPToolHub


class LifeOSState(TypedDict, total=False):
    question: str
    retrieved: List[Dict[str, Any]]
    reranked: List[Dict[str, Any]]
    answer: str
    tasks: List[Dict[str, Any]]
    events: List[Dict[str, Any]]
    action_emails: List[Dict[str, Any]]
    email_summaries: List[Dict[str, Any]]
    privacy_report: Dict[str, Any]
    drafts: List[Dict[str, Any]]
    schedule: List[Dict[str, Any]]
    brief: Dict[str, Any]
    agent_trace: List[Dict[str, Any]]
    related_documents: List[Dict[str, Any]]


class LifeOSAgentGraph:
    """Agentic workflow for LifeOS.

    V1 used SQL + Vector DB directly.
    V2 adds an MCP-style tool hub and LLM planner:
    - GmailAgent calls gmail.search_recent_emails
    - CalendarAgent calls calendar.get_today_events
    - TaskAgent calls tasks.get_open_tasks
    - DocumentAgent calls documents.search_documents
    - SummarizerAgent filters/summarizes email content before the final PlannerAgent LLM call
    - PlannerAgent receives compact summaries, not full raw email bodies
    """

    def __init__(self):
        self.sql = SQLStore()
        self.vector = VectorStore()
        self.reranker = SimpleReRanker()
        self.llm = LLMService()
        self.mcp = MCPToolHub()
        self.privacy = PrivacyFilter()

    def sync_today_context(self, reset: bool = False) -> Dict[str, Any]:
        return self.mcp.sync_today_context(reset=reset)

    def ask(self, question: str, top_k: int = 8) -> Dict[str, Any]:
        retrieved = self.vector.search(question, top_k=top_k)
        reranked = self.reranker.rerank(question, retrieved, top_k=min(5, top_k))
        context = "\n".join(
            f"[{i+1}] {item['text']}\nMetadata: {item['metadata']}" for i, item in enumerate(reranked)
        )
        system = "You are LifeOS, a grounded personal admin assistant. Answer only using the provided context."
        user = f"Question: {question}\n\nContext:\n{context}"
        answer = self.llm.generate(system, user)
        return {"answer": answer, "sources": reranked}

    def _load_day_state(self, state: LifeOSState) -> LifeOSState:
        state["action_emails"] = self.sql.list_action_emails(limit=10)
        state["events"] = self.sql.list_calendar_events(limit=10)
        return state

    def _extract_tasks_node(self, state: LifeOSState) -> LifeOSState:
        tasks: List[Dict[str, Any]] = []
        drafts: List[Dict[str, Any]] = []
        for email in state.get("action_emails", [])[:6]:
            due_hint = extract_due_hint(f"{email.get('subject', '')} {email.get('body', '')}")
            task = {
                "title": task_title_from_email(email),
                "due_date": due_hint,
                "priority": email.get("urgency", "medium"),
                "source_type": "email",
                "source_id": str(email.get("id")),
                "reason": f"Detected from email: {email.get('subject')}",
            }
            task_id = self.sql.insert_task(**task)
            task["id"] = task_id
            tasks.append(task)
            drafts.append(draft_reply_for_email(email))
        state["tasks"] = tasks
        state["drafts"] = drafts[:3]
        return state

    def _schedule_node(self, state: LifeOSState) -> LifeOSState:
        state["schedule"] = create_daily_schedule(state.get("tasks", []), state.get("events", []))
        return state

    def _finalize_brief_node(self, state: LifeOSState) -> LifeOSState:
        tasks = state.get("tasks", [])
        events = state.get("events", [])
        state["brief"] = {
            "headline": f"You have {len(tasks)} action item(s) and {len(events)} calendar event(s) to consider today.",
            "focus_items": tasks,
            "suggested_schedule": state.get("schedule", []),
            "drafts": state.get("drafts", []),
            "retrieval_trace": [],
            "agent_trace": state.get("agent_trace", []),
            "llm_mode": "demo" if not self.llm.available() else "openai",
        }
        return state

    def generate_daily_brief(self) -> Dict[str, Any]:
        """Backward-compatible V1 brief."""
        try:
            from langgraph.graph import END, StateGraph

            workflow = StateGraph(LifeOSState)
            workflow.add_node("load_day_state", self._load_day_state)
            workflow.add_node("extract_tasks", self._extract_tasks_node)
            workflow.add_node("schedule_day", self._schedule_node)
            workflow.add_node("finalize_brief", self._finalize_brief_node)
            workflow.set_entry_point("load_day_state")
            workflow.add_edge("load_day_state", "extract_tasks")
            workflow.add_edge("extract_tasks", "schedule_day")
            workflow.add_edge("schedule_day", "finalize_brief")
            workflow.add_edge("finalize_brief", END)
            graph = workflow.compile()
            final_state = graph.invoke({})
            return final_state["brief"]
        except Exception:
            state: LifeOSState = {}
            state = self._load_day_state(state)
            state = self._extract_tasks_node(state)
            state = self._schedule_node(state)
            state = self._finalize_brief_node(state)
            return state["brief"]

    def _gmail_agent_node(self, state: LifeOSState) -> LifeOSState:
        result = self.mcp.gmail_search_recent_emails(query="newer_than:3d important_or_unread", limit=20)
        state["action_emails"] = result["items"]
        state.setdefault("agent_trace", []).append(
            {"agent": "GmailAgent", "tool": result["tool"], "result_count": result["count"], "mode": result.get("mode"), "server": result.get("server")}
        )
        return state


    def _summarizer_agent_node(self, state: LifeOSState) -> LifeOSState:
        raw_emails = state.get("action_emails", [])
        privacy_result = self.privacy.filter_and_sanitize_emails(raw_emails)
        summary_result = self.llm.summarize_emails_for_planner(privacy_result["kept"])
        summaries = summary_result.get("summaries", [])
        state["email_summaries"] = summaries
        state["privacy_report"] = {
            "raw_email_count": len(raw_emails),
            "kept_for_summary": len(privacy_result.get("kept", [])),
            "filtered_out": len(privacy_result.get("filtered", [])),
            "raw_chars": privacy_result.get("raw_chars", 0),
            "sanitized_chars": privacy_result.get("sanitized_chars", 0),
            "estimated_reduction_percent": privacy_result.get("estimated_reduction_percent", 0),
            "summarizer_mode": summary_result.get("mode", "demo"),
            "filtered_examples": privacy_result.get("filtered", [])[:3],
        }
        state.setdefault("agent_trace", []).append(
            {
                "agent": "SummarizerAgent",
                "tool": "llm.summarize_emails_for_planner",
                "result_count": len(summaries),
                "input_items": len(raw_emails),
                "filtered_out": len(privacy_result.get("filtered", [])),
                "token_saving_estimate": f"{privacy_result.get('estimated_reduction_percent', 0)}% chars reduced before planner",
                "mode": summary_result.get("mode", "demo"),
            }
        )
        return state

    def _calendar_agent_node(self, state: LifeOSState) -> LifeOSState:
        result = self.mcp.calendar_get_today_events()
        state["events"] = result["items"]
        state.setdefault("agent_trace", []).append(
            {"agent": "CalendarAgent", "tool": result["tool"], "result_count": result["count"], "mode": result.get("mode"), "server": result.get("server")}
        )
        return state

    def _task_agent_node(self, state: LifeOSState) -> LifeOSState:
        result = self.mcp.tasks_get_open_tasks(limit=50)
        state["tasks"] = result["items"]
        state.setdefault("agent_trace", []).append(
            {"agent": "TaskAgent", "tool": result["tool"], "result_count": result["count"], "mode": result.get("mode"), "server": result.get("server")}
        )
        return state

    def _document_agent_node(self, state: LifeOSState) -> LifeOSState:
        email_text = " ".join(
            f"{email.get('subject', '')} {email.get('summary', '')} {email.get('suggested_action', '')}"
            for email in state.get("email_summaries", [])[:5]
        )
        query = email_text[:500] or "today important documents"
        result = self.mcp.documents_search(query=query, top_k=5)
        state["related_documents"] = result["items"]
        state.setdefault("agent_trace", []).append(
            {"agent": "DocumentAgent", "tool": result["tool"], "result_count": result["count"], "mode": result.get("mode"), "server": result.get("server")}
        )
        return state

    def _llm_planner_node(self, state: LifeOSState) -> LifeOSState:
        plan = self.llm.generate_agentic_daily_brief(
            email_summaries=state.get("email_summaries", []),
            events=state.get("events", []),
            tasks=state.get("tasks", []),
            related_documents=state.get("related_documents", []),
            agent_trace=state.get("agent_trace", []),
        )
        state["brief"] = {
            "headline": plan.get("headline", "Agentic daily plan ready."),
            "focus_items": plan.get("focus_items", []),
            "suggested_schedule": plan.get("suggested_schedule", []),
            "drafts": plan.get("drafts", []),
            "retrieval_trace": state.get("related_documents", []),
            "agent_trace": state.get("agent_trace", []),
            "missing_information": plan.get("missing_information", []),
            "privacy_report": state.get("privacy_report", {}),
            "llm_mode": "demo" if not self.llm.available() else "openai",
        }
        return state

    def generate_agentic_daily_brief(self) -> Dict[str, Any]:
        """V2 brief: tool-calling agents + LLM planner.

        This is the more impressive workflow. It intentionally acts like the real
        product: the user asks what they have today, then agents collect context
        from tools and the LLM creates the final daily plan.
        """
        try:
            from langgraph.graph import END, StateGraph

            workflow = StateGraph(LifeOSState)
            workflow.add_node("gmail_agent", self._gmail_agent_node)
            workflow.add_node("summarizer_agent", self._summarizer_agent_node)
            workflow.add_node("calendar_agent", self._calendar_agent_node)
            workflow.add_node("task_agent", self._task_agent_node)
            workflow.add_node("document_agent", self._document_agent_node)
            workflow.add_node("llm_planner", self._llm_planner_node)
            workflow.set_entry_point("gmail_agent")
            workflow.add_edge("gmail_agent", "summarizer_agent")
            workflow.add_edge("summarizer_agent", "calendar_agent")
            workflow.add_edge("calendar_agent", "task_agent")
            workflow.add_edge("task_agent", "document_agent")
            workflow.add_edge("document_agent", "llm_planner")
            workflow.add_edge("llm_planner", END)
            graph = workflow.compile()
            final_state = graph.invoke({"agent_trace": []})
            return final_state["brief"]
        except Exception:
            state: LifeOSState = {"agent_trace": []}
            state = self._gmail_agent_node(state)
            state = self._summarizer_agent_node(state)
            state = self._calendar_agent_node(state)
            state = self._task_agent_node(state)
            state = self._document_agent_node(state)
            state = self._llm_planner_node(state)
            return state["brief"]
