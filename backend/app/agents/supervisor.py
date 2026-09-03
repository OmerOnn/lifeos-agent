"""Supervisor / router agent.

Decides which tools a question needs, instead of running every agent every
time. Two strategies:

  * deterministic keyword routing (Hebrew + English) - always available,
    always the fallback;
  * LLM routing over the tool catalogue when OPENAI_API_KEY is set.

Safety properties that do not depend on the model:
  * routing reads ONLY the user's own message, never retrieved content, so an
    email cannot influence which tools run;
  * every proposed tool name is checked against a fixed allowlist and dropped
    if it is not there;
  * the number of tool calls is hard-capped by AGENT_MAX_TOOL_CALLS;
  * write-capable tools are never in a chat allowlist - chat can only read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.core.logging import get_logger
from backend.app.tools.registry import READ_ONLY_TOOLS, TOOL_SPECS, describe_tools

logger = get_logger(__name__)

# Chat may read anything read-only. It may not create or mutate tasks: those
# go through the human-approval proposal flow instead.
CHAT_ALLOWLIST: List[str] = list(READ_ONLY_TOOLS)

BRIEF_ALLOWLIST: List[str] = [
    "gmail.find_action_emails",
    "gmail.get_recent_emails",
    "calendar.get_today_events",
    "calendar.find_free_slots",
    "tasks.get_open_tasks",
    "documents.search_documents",
]

CALENDAR_WORDS = [
    "meeting",
    "meetings",
    "calendar",
    "schedule",
    "event",
    "events",
    "busy",
    "free time",
    "free slot",
    "availability",
    "appointment",
    "agenda",
    "פגישה",
    "פגישות",
    "יומן",
    "לוח זמנים",
    "פנוי",
    "זמין",
    "אירוע",
    "אירועים",
]
EMAIL_WORDS = [
    "email",
    "emails",
    "mail",
    "inbox",
    "message",
    "messages",
    "unread",
    "wrote",
    "sent me",
    "receive",
    "received",
    "gmail",
    "reply",
    "hear from",
    "מייל",
    "מיילים",
    "אימייל",
    "דואר",
    "הודעה",
    "הודעות",
    "תיבה",
    "שלח לי",
    "קיבלתי",
]
TASK_WORDS = [
    "task",
    "tasks",
    "todo",
    "to-do",
    "to do",
    "deadline",
    "due",
    "open item",
    "משימה",
    "משימות",
    "מטלה",
    "מטלות",
    "דדליין",
    "לעשות",
]
DOCUMENT_WORDS = [
    "document",
    "documents",
    "file",
    "note",
    "notes",
    "pdf",
    "attachment",
    "contract",
    "מסמך",
    "מסמכים",
    "קובץ",
    "קבצים",
    "פתק",
    "הערות",
]
PLANNING_WORDS = [
    "focus",
    "priorit",
    "my day",
    "today",
    "plan",
    "brief",
    "overview",
    "what should i",
    "מה חשוב",
    "היום שלי",
    "תכנון",
    "סדר יום",
    "על מה",
    "מה לעשות",
]
TOMORROW_WORDS = ["tomorrow", "מחר"]


@dataclass
class RoutedCall:
    name: str
    arguments: Dict[str, Any]


@dataclass
class RoutingPlan:
    intent: str
    calls: List[RoutedCall]
    mode: str
    reason: str

    def as_dicts(self) -> List[Dict[str, Any]]:
        return [{"name": call.name, "arguments": call.arguments} for call in self.calls]


class SupervisorAgent:
    def __init__(self, llm: Optional[Any] = None, settings: Optional[Any] = None):
        self.settings = settings or get_settings()
        self.llm = llm

    # ------------------------------------------------------------------ route
    def route(
        self,
        question: str,
        *,
        allowlist: Optional[List[str]] = None,
        previous_question: Optional[str] = None,
    ) -> RoutingPlan:
        """Pick tools for this turn.

        `previous_question` is the user's own previous message. It is used only
        to give a bare follow-up ("and tomorrow?") the same domain as the turn
        before it. Assistant output and retrieved content are never routing
        inputs, so nothing an email says can change which tools run.
        """
        allowed = list(allowlist or CHAT_ALLOWLIST)
        deterministic = self.route_deterministic(
            question, allowed, previous_question=previous_question
        )
        if not self._llm_available():
            return deterministic
        llm_plan = self._route_with_llm(question, allowed, previous_question=previous_question)
        return llm_plan or deterministic

    def _llm_available(self) -> bool:
        if self.llm is None:
            from backend.app.services.llm import LLMService

            self.llm = LLMService(self.settings)
        return bool(self.llm.available())

    # --------------------------------------------------------- deterministic
    def route_deterministic(
        self, question: str, allowed: List[str], previous_question: Optional[str] = None
    ) -> RoutingPlan:
        text = (question or "").lower()

        def hits(words: List[str], haystack: Optional[str] = None) -> bool:
            return any(word in (haystack if haystack is not None else text) for word in words)

        # Date hints always come from the CURRENT message.
        date_hint = "tomorrow" if hits(TOMORROW_WORDS) else None

        domain_words = CALENDAR_WORDS + EMAIL_WORDS + TASK_WORDS + DOCUMENT_WORDS + PLANNING_WORDS
        inherited = False
        if previous_question and not hits(domain_words):
            # A follow-up with no domain of its own inherits the previous turn's.
            text = f"{previous_question.lower()} {text}"
            inherited = True

        wants_calendar = hits(CALENDAR_WORDS)
        wants_email = hits(EMAIL_WORDS)
        wants_tasks = hits(TASK_WORDS)
        wants_documents = hits(DOCUMENT_WORDS)
        wants_plan = hits(PLANNING_WORDS)

        calls: List[RoutedCall] = []
        intent = "general_question"

        if wants_plan and not (wants_email or wants_calendar or wants_tasks or wants_documents):
            intent = "daily_planning"
            calls = [
                RoutedCall("calendar.get_today_events", {"date": date_hint or "today"}),
                RoutedCall("tasks.get_open_tasks", {"limit": 20}),
                RoutedCall("gmail.find_action_emails", {"limit": 10, "days": 3}),
                RoutedCall("documents.search_documents", {"query": question[:300], "top_k": 4}),
            ]
        else:
            if wants_calendar:
                intent = "calendar_question"
                calls.append(
                    RoutedCall("calendar.get_today_events", {"date": date_hint or "today"})
                )
                if "free" in text or "פנוי" in text or "זמין" in text:
                    calls.append(
                        RoutedCall("calendar.find_free_slots", {"date": date_hint or "today"})
                    )
            if wants_email:
                intent = "email_question" if not wants_calendar else "mixed_question"
                calls.append(
                    RoutedCall(
                        "gmail.search_emails",
                        {"query": self._gmail_query_from(question), "limit": 15},
                    )
                )
            if wants_tasks:
                intent = "task_question" if len(calls) == 0 else "mixed_question"
                calls.append(RoutedCall("tasks.get_open_tasks", {"limit": 25}))
            if wants_documents or not calls:
                if not calls:
                    intent = "knowledge_question"
                calls.append(
                    RoutedCall("documents.search_documents", {"query": question[:300], "top_k": 6})
                )

        calls = self._sanitize_calls(calls, allowed)
        reason = f"Keyword routing selected {len(calls)} tool(s) for intent '{intent}'."
        if inherited:
            reason += " Domain inherited from the previous question (follow-up)."
        return RoutingPlan(intent=intent, calls=calls, mode="deterministic", reason=reason)

    def _gmail_query_from(self, question: str) -> str:
        """Build a Gmail query from the user's own words.

        Deliberately conservative: names/keywords only, never operators the
        user did not ask for.
        """
        import re

        text = question or ""
        sender = re.search(r"(?:from|by|מ-?)\s+([A-Za-z][A-Za-z0-9._%-]{1,40})", text, re.I)
        parts: List[str] = ["newer_than:14d"]
        if sender:
            parts.append(f"from:{sender.group(1)}")
        if "unread" in text.lower() or "לא נקרא" in text:
            parts.append("is:unread")
        stop = {
            "did",
            "i",
            "receive",
            "anything",
            "important",
            "from",
            "the",
            "a",
            "an",
            "any",
            "email",
            "emails",
            "mail",
            "get",
            "was",
            "there",
            "is",
            "what",
            "about",
            "have",
            "show",
            "me",
            "my",
            "in",
            "of",
            "to",
            "and",
            "or",
            "for",
            "do",
        }
        keywords = [
            word for word in re.findall(r"[A-Za-z֐-׿]{3,}", text) if word.lower() not in stop
        ][:4]
        if keywords and not sender:
            parts.append("(" + " OR ".join(keywords) + ")")
        return " ".join(parts)

    # ------------------------------------------------------------------- llm
    def _route_with_llm(
        self, question: str, allowed: List[str], previous_question: Optional[str] = None
    ) -> Optional[RoutingPlan]:
        catalogue = describe_tools(allowed)
        system = """
You are LifeOS SupervisorAgent. Pick the minimum set of tools needed to answer the
user's question. Use only tools from the provided catalogue. Do not answer the
question yourself. Return valid JSON only.
{"intent":"string","reasoning":"one sentence",
 "tool_calls":[{"name":"exact tool name","arguments":{}}]}
Guidance:
- A calendar question needs calendar tools, not Gmail.
- A question about a specific person's messages needs gmail.search_emails with a
  Gmail query such as "from:daniel newer_than:14d".
- "What should I focus on today" needs calendar + tasks + gmail + documents.
- A short follow-up ("and tomorrow?") is about the same subject as
  previous_user_question; route it to the same tools with the new parameters.
- Prefer 1-3 tools. Never more than {max_calls}.
""".strip().replace(
            "{max_calls}", str(self.settings.agent_max_tool_calls)
        )

        payload = {
            "question": question,
            "previous_user_question": previous_question,
            "available_tools": catalogue,
            "max_tool_calls": self.settings.agent_max_tool_calls,
        }
        try:
            raw = self.llm.generate_structured(
                system=system,
                payload=payload,
                demo_impl=lambda _payload: {"tool_calls": []},
                temperature=0.0,
            )
        except Exception as exc:
            logger.warning("llm routing failed", extra={"reason": exc.__class__.__name__})
            return None

        proposed = raw.get("tool_calls")
        if not isinstance(proposed, list) or not proposed:
            return None

        calls: List[RoutedCall] = []
        for entry in proposed:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name", ""))
            arguments = entry.get("arguments")
            calls.append(RoutedCall(name, arguments if isinstance(arguments, dict) else {}))

        calls = self._sanitize_calls(calls, allowed)
        if not calls:
            return None
        return RoutingPlan(
            intent=str(raw.get("intent", "general_question")),
            calls=calls,
            mode="llm",
            reason=str(raw.get("reasoning", ""))[:300],
        )

    # -------------------------------------------------------------- guardrail
    def _sanitize_calls(self, calls: List[RoutedCall], allowed: List[str]) -> List[RoutedCall]:
        """Allowlist + dedupe + hard cap. Nothing outside this list can run."""
        allowed_set = set(allowed)
        cleaned: List[RoutedCall] = []
        seen = set()
        for call in calls:
            if call.name not in allowed_set or call.name not in TOOL_SPECS:
                logger.info(
                    "routing dropped a tool outside the allowlist", extra={"tool": call.name}
                )
                continue
            signature = (call.name, json.dumps(call.arguments, sort_keys=True, default=str))
            if signature in seen:
                continue
            seen.add(signature)
            cleaned.append(call)
            if len(cleaned) >= self.settings.agent_max_tool_calls:
                break
        return cleaned
