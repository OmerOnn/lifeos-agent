"""The conversational workflow: supervisor-routed, bounded, channel-independent.

Shape of one turn:
    route -> execute allowed tools -> sanitize -> answer -> persist

Bounds that hold regardless of what the model says:
  * tools come from a fixed allowlist (read-only in chat);
  * at most AGENT_MAX_TOOL_CALLS calls and AGENT_MAX_STEPS reasoning steps;
  * arguments are schema-validated before a handler sees them;
  * retrieved text is fenced as untrusted data and can never pick a tool.

Nothing here knows about HTTP or Streamlit, so a future WhatsApp webhook can
call `ChatService.handle_message(...)` unchanged. (WhatsApp is NOT implemented.)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.app.agents.state import LifeOSState, new_state
from backend.app.agents.supervisor import CHAT_ALLOWLIST, SupervisorAgent
from backend.app.core.config import get_settings
from backend.app.core.logging import get_logger
from backend.app.services import timeutils
from backend.app.services.conversation_store import ConversationStore
from backend.app.services.llm import LLMService
from backend.app.services.privacy import PrivacyGuard
from backend.app.tools.tool_hub import ToolHub

logger = get_logger(__name__)

# How each tool's payload lands in state.
RESULT_ROUTING = {
    "gmail.search_emails": "raw_emails",
    "gmail.get_recent_emails": "raw_emails",
    "gmail.get_unread_emails": "raw_emails",
    "gmail.find_action_emails": "raw_emails",
    "gmail.get_email": "raw_emails",
    "calendar.get_today_events": "events",
    "calendar.get_events": "events",
    "calendar.get_upcoming_events": "events",
    "calendar.find_free_slots": "free_slots",
    "tasks.get_open_tasks": "tasks",
    "tasks.get_tasks": "tasks",
    "documents.search_documents": "retrieved",
    "documents.list_documents": "retrieved",
}

CHAT_INSTRUCTIONS = """
You are answering one turn of an ongoing conversation with the owner of this data.
- Be concrete and short. Use the retrieved context; do not speculate.
- If the context is empty or a tool failed, say exactly what is missing and what the
  user can do about it (connect Google, run a sync, rephrase).
- Never claim you sent an email or changed a calendar. LifeOS is read-only and every
  action needs the user's approval.
- Times are already in the user's timezone.
""".strip()


class ChatService:
    """One turn of conversation. Reusable by any channel."""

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
        self.privacy = PrivacyGuard(self.settings)
        self.supervisor = SupervisorAgent(self.llm, self.settings)
        self.conversations = ConversationStore()

    # ------------------------------------------------------------------ turn
    def handle_message(
        self,
        message: str,
        *,
        conversation_id: Optional[str] = None,
        channel: str = "web",
        persist: bool = True,
    ) -> Dict[str, Any]:
        """`persist=False` runs one stateless turn (used by the legacy /ask)."""
        message = (message or "").strip()
        if not message:
            from backend.app.core.errors import ValidationError

            raise ValidationError("Message cannot be empty.")

        if persist:
            conversation = self.conversations.ensure_conversation(
                self.user_id, conversation_id, channel=channel, title=message[:80]
            )
            self.conversations.add_message(
                user_id=self.user_id,
                conversation_id=conversation["id"],
                role="user",
                content=message,
            )
        else:
            conversation = {"id": None, "summary": None, "message_count": 0}

        state = new_state(
            self.user_id,
            question=message,
            data_mode=self.hub.data_mode,
            execution_mode=self.hub.execution_mode,
            timezone=str(timeutils.user_timezone()),
        )
        state = self._route(state, previous_question=self._previous_question(conversation))
        state = self._execute(state)
        state = self._sanitize(state)
        state = self._answer(state, conversation)

        message_id = None
        if persist:
            assistant_message = self.conversations.add_message(
                user_id=self.user_id,
                conversation_id=conversation["id"],
                role="assistant",
                content=state["answer"],
                tool_trace=self.hub.trace,
                sources=state.get("sources", []),
            )
            message_id = assistant_message["id"]
            self._maybe_summarize(conversation["id"])

        return {
            "conversation_id": conversation["id"],
            "message_id": message_id,
            "answer": state["answer"],
            "intent": state.get("intent", "general_question"),
            "routing_mode": state.get("routing_mode", "deterministic"),
            "routing_reason": state.get("routing_reason", ""),
            "tools_used": [entry["tool"] for entry in self.hub.trace],
            "agent_trace": self.hub.trace + state.get("agent_trace", []),
            "sources": state.get("sources", []),
            "privacy_report": state.get("privacy_report", {}),
            "errors": state.get("errors", []),
            "llm_mode": state.get("llm_mode", self.llm.mode()),
            "data_mode": self.hub.data_mode,
            "execution_mode": self.hub.execution_mode,
        }

    # ----------------------------------------------------------------- nodes
    def _route(self, state: LifeOSState, previous_question: Optional[str] = None) -> LifeOSState:
        plan = self.supervisor.route(
            state["question"], allowlist=CHAT_ALLOWLIST, previous_question=previous_question
        )
        state["intent"] = plan.intent
        state["routed_tools"] = plan.as_dicts()
        state["routing_mode"] = plan.mode
        state["routing_reason"] = plan.reason
        return state

    def _previous_question(self, conversation: Dict[str, Any]) -> Optional[str]:
        """The user's own previous message, for follow-up routing."""
        if not conversation.get("id"):
            return None
        history = self.conversations.recent_context(
            self.user_id, conversation["id"], self.settings.chat_recent_message_window
        )
        user_turns = [turn["content"] for turn in history if turn["role"] == "user"]
        # The last entry is the message being answered right now.
        return user_turns[-2] if len(user_turns) >= 2 else None

    def _execute(self, state: LifeOSState) -> LifeOSState:
        """Run the routed calls. Bounded by max steps and max tool calls."""
        calls = state.get("routed_tools", [])[: self.settings.agent_max_tool_calls]
        steps = 0
        for call in calls:
            if steps >= self.settings.agent_max_steps * self.settings.agent_max_tool_calls:
                break
            steps += 1
            result = self.hub.call(
                call["name"],
                call.get("arguments", {}),
                allowed_tools=CHAT_ALLOWLIST,
                agent="SupervisorAgent",
            )
            if not result["ok"]:
                error = result.get("error") or {}
                state.setdefault("errors", []).append(
                    {
                        "agent": "SupervisorAgent",
                        "tool": call["name"],
                        "code": error.get("code", "unknown"),
                        "message": error.get("message", "Tool failed."),
                        "details": error.get("details", {}),
                    }
                )
                continue
            bucket = RESULT_ROUTING.get(call["name"])
            if bucket:
                existing = list(state.get(bucket) or [])  # type: ignore[arg-type]
                existing.extend(result["items"])
                state[bucket] = existing  # type: ignore[literal-required]
        return state

    def _sanitize(self, state: LifeOSState) -> LifeOSState:
        raw_emails = state.get("raw_emails", [])
        filter_result = self.privacy.filter_and_sanitize_emails(raw_emails)
        summarizer_mode = "skipped"
        if filter_result["kept"]:
            summary_result = self.llm.summarize_emails_for_planner(filter_result["kept"])
            state["email_summaries"] = summary_result.get("summaries", [])
            summarizer_mode = summary_result.get("mode", "demo")
        state["raw_emails"] = []  # raw bodies stop here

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
            fields=["title", "due_date", "priority", "status", "reason"],
        )
        blocks += self.privacy.blocks_from_records(
            state.get("free_slots", []),
            source_type="free_slot",
            fields=["label", "minutes"],
            id_field="label",
        )
        state["context_blocks"] = blocks
        state["privacy_report"] = self.privacy.build_report(
            filter_result=filter_result, blocks=blocks, summarizer_mode=summarizer_mode
        )
        state["sources"] = [
            {
                "source_type": block.source_type,
                "id": block.source_id,
                "label": block.label,
                "text": block.text[:400],
                "metadata": block.metadata,
                "injection_flags": block.injection_flags,
            }
            for block in blocks
        ]
        return state

    def _answer(self, state: LifeOSState, conversation: Dict[str, Any]) -> LifeOSState:
        window = self.settings.chat_recent_message_window
        history: List[Dict[str, str]] = []
        if conversation.get("id"):
            history = self.conversations.recent_context(self.user_id, conversation["id"], window)
            # Drop the just-stored user turn; it is passed as `question`.
            if history and history[-1]["role"] == "user":
                history = history[:-1]

        today = timeutils.today_in_tz()
        instructions = (
            f"{CHAT_INSTRUCTIONS}\n\nToday is {today.isoformat()} "
            f"({state.get('timezone')}). Data mode: {state.get('data_mode')}."
        )
        result = self.llm.generate_grounded(
            question=state["question"],
            blocks=state.get("context_blocks", []),
            history=history,
            conversation_summary=conversation.get("summary"),
            extra_instructions=instructions,
        )
        answer = result["answer"]
        state["llm_mode"] = result["mode"]

        if state.get("errors"):
            notes = "; ".join(
                f"{error['tool']}: {error['message']}" for error in state["errors"][:3]
            )
            answer = f"{answer}\n\n⚠️ Some sources were unavailable — {notes}"
        state["answer"] = answer
        return state

    def _maybe_summarize(self, conversation_id: str) -> None:
        """Roll older turns into a summary once the thread gets long."""
        conversation = self.conversations.get_conversation(self.user_id, conversation_id)
        if not conversation or conversation["message_count"] < self.settings.chat_summary_trigger:
            return
        older = self.conversations.older_messages(
            self.user_id, conversation_id, self.settings.chat_recent_message_window
        )
        if not older:
            return
        summary = self.llm.summarize_conversation(older)
        if summary:
            self.conversations.set_summary(self.user_id, conversation_id, summary)

    # ------------------------------------------------------------- utilities
    def available_tools(self) -> List[Dict[str, Any]]:
        return self.hub.list_tools(CHAT_ALLOWLIST)
