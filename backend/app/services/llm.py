from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from backend.app.core.config import get_settings


class LLMService:
    def __init__(self):
        self.settings = get_settings()

    def available(self) -> bool:
        return bool(self.settings.openai_api_key)

    def generate(self, system: str, user: str) -> str:
        if not self.available():
            return self._demo_generate(user)
        try:
            from openai import OpenAI

            client = OpenAI(api_key=self.settings.openai_api_key)
            response = client.chat.completions.create(
                model=self.settings.openai_model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.2,
            )
            return response.choices[0].message.content or ""
        except Exception as exc:
            return f"Demo fallback: the LLM provider failed ({exc}).\n\n{self._demo_generate(user)}"

    def generate_json(self, system: str, user: str) -> Dict[str, Any]:
        """Ask the LLM for JSON. Falls back to a deterministic JSON parser/demo."""
        if not self.available():
            return self._demo_daily_brief_json(user)

        try:
            from openai import OpenAI

            client = OpenAI(api_key=self.settings.openai_api_key)
            response = client.chat.completions.create(
                model=self.settings.openai_model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.2,
                response_format={"type": "json_object"},
            )
            content = response.choices[0].message.content or "{}"
            return json.loads(content)
        except Exception:
            return self._demo_daily_brief_json(user)

    def generate_agentic_daily_brief(
        self,
        email_summaries: List[Dict[str, Any]],
        events: List[Dict[str, Any]],
        tasks: List[Dict[str, Any]],
        related_documents: List[Dict[str, Any]],
        agent_trace: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        system = """
You are LifeOS, an intelligent daily operating system.
You receive minimized tool outputs from specialized agents: SummarizerAgent, CalendarAgent, TaskAgent, and DocumentAgent.
The email input is already summarized and sanitized. Create a clear, practical daily plan from these summaries.
Rules:
- Do not invent facts.
- Keep actions human-approved. Never say that an email was sent or calendar was modified.
- Prioritize by urgency, deadlines, and calendar constraints.
- Return valid JSON only.
JSON schema:
{
  "headline": "string",
  "focus_items": [
    {"title": "string", "priority": "high|medium|low", "due_date": "string|null", "reason": "string", "source_type": "string", "source_id": "string|null"}
  ],
  "suggested_schedule": [
    {"time": "string", "title": "string", "reason": "string"}
  ],
  "drafts": [
    {"to": "string", "subject": "string", "body": "string"}
  ],
  "missing_information": ["string"]
}
""".strip()
        user = json.dumps(
            {
                "email_summaries": email_summaries,
                "calendar_events": events,
                "open_tasks": tasks,
                "related_documents": related_documents,
                "agent_trace": agent_trace,
            },
            ensure_ascii=False,
            indent=2,
        )
        return self.generate_json(system, user)


    def summarize_emails_for_planner(self, sanitized_emails: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Create compact, safe email summaries before planner LLM.

        The final planner receives these summaries, not full email bodies. This saves
        tokens and reduces exposure of sensitive content. If no API key is present,
        a deterministic local summarizer is used.
        """
        if not sanitized_emails:
            return {"summaries": [], "mode": "empty", "notes": ["No emails to summarize"]}

        system = """
You are LifeOS SummarizerAgent.
You receive sanitized email snippets. Your job is to convert them into compact task-oriented summaries.
Do not include unnecessary personal data. Do not invent facts. Return valid JSON only.
JSON schema:
{
  "summaries": [
    {
      "source_id": "string|null",
      "sender": "string",
      "subject": "string",
      "summary": "one short sentence",
      "requires_action": true,
      "priority": "high|medium|low",
      "detected_deadline": "string|null",
      "suggested_action": "string",
      "category": "deadline|meeting|payment|document|reply|fyi"
    }
  ],
  "notes": ["string"]
}
""".strip()
        user = json.dumps({"sanitized_emails": sanitized_emails}, ensure_ascii=False, indent=2)

        if not self.available():
            return self._demo_email_summaries(sanitized_emails)

        try:
            from openai import OpenAI

            client = OpenAI(api_key=self.settings.openai_api_key)
            response = client.chat.completions.create(
                model=self.settings.openai_model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.1,
                response_format={"type": "json_object"},
            )
            content = response.choices[0].message.content or "{}"
            data = json.loads(content)
            if "summaries" not in data:
                return self._demo_email_summaries(sanitized_emails)
            data["mode"] = "openai"
            return data
        except Exception as exc:
            fallback = self._demo_email_summaries(sanitized_emails)
            fallback.setdefault("notes", []).append(f"LLM summarization fallback used: {exc}")
            return fallback

    def _demo_email_summaries(self, sanitized_emails: List[Dict[str, Any]]) -> Dict[str, Any]:
        summaries: List[Dict[str, Any]] = []
        for index, email in enumerate(sanitized_emails, start=1):
            subject = str(email.get("subject", ""))
            body = str(email.get("body", ""))
            text = f"{subject} {body}".lower()
            requires_action = bool(re.search(r"please|send|submit|review|pay|prepare|confirm|sign|attach|deadline|before|today|tomorrow|overdue", text))
            priority = "high" if re.search(r"today|tomorrow|deadline|before|overdue|friday", text) else ("medium" if requires_action else "low")
            deadline = self._extract_due_hint(f"{subject} {body}")
            category = "fyi"
            if any(word in text for word in ["invoice", "bill", "payment", "pay"]):
                category = "payment"
            elif any(word in text for word in ["meeting", "call", "zoom", "sync"]):
                category = "meeting"
            elif any(word in text for word in ["form", "document", "attach", "signed"]):
                category = "document"
            elif deadline != "No explicit due date found":
                category = "deadline"
            elif requires_action:
                category = "reply"

            summaries.append(
                {
                    "source_id": str(email.get("id", index)),
                    "sender": str(email.get("sender", "")),
                    "subject": subject,
                    "summary": self._compact_summary(subject, body),
                    "requires_action": requires_action,
                    "priority": priority,
                    "detected_deadline": None if deadline == "No explicit due date found" else deadline,
                    "suggested_action": self._action_title(subject, body),
                    "category": category,
                }
            )
        return {"summaries": summaries, "notes": [], "mode": "demo"}

    def _compact_summary(self, subject: str, body: str) -> str:
        text = re.sub(r"\s+", " ", f"{subject}. {body}").strip()
        if len(text) <= 180:
            return text
        return text[:177] + "..."

    def _demo_generate(self, prompt: str) -> str:
        lines = [line.strip() for line in prompt.splitlines() if line.strip()]
        context_lines = [line for line in lines if line.startswith("[")][:5]
        if not context_lines:
            return "I could not find enough grounded context. Add more emails, documents, or notes and try again."
        bullets = "\n".join(f"- {line[:240]}" for line in context_lines)
        return (
            "Based on the available context, here is the grounded answer:\n\n"
            f"{bullets}\n\n"
            "Next step: review the related item, create a task if it requires action, and draft a reply only after human approval."
        )

    def _demo_daily_brief_json(self, prompt: str) -> Dict[str, Any]:
        """Deterministic fallback used when no API key exists.

        It reads the JSON-like prompt created by generate_agentic_daily_brief and creates
        a useful plan without needing an external LLM.
        """
        try:
            data = json.loads(prompt)
        except Exception:
            data = {"emails": [], "calendar_events": [], "open_tasks": [], "related_documents": []}

        emails = data.get("email_summaries", []) or data.get("emails", []) or []
        events = data.get("calendar_events", []) or []
        documents = data.get("related_documents", []) or []

        focus_items: List[Dict[str, Any]] = []
        drafts: List[Dict[str, Any]] = []
        for index, email in enumerate(emails[:6], start=1):
            subject = str(email.get("subject", "Email action"))
            body = str(email.get("body", ""))
            sender = str(email.get("sender", ""))
            priority = "high" if re.search(r"today|tomorrow|deadline|before|overdue|friday", f"{subject} {body}", re.I) else "medium"
            due_date = self._extract_due_hint(f"{subject} {body}")
            focus_items.append(
                {
                    "title": self._action_title(subject, body),
                    "priority": priority,
                    "due_date": due_date,
                    "reason": f"GmailAgent found an email that likely requires action: {subject}",
                    "source_type": "email",
                    "source_id": str(email.get("id", index)),
                }
            )
            if sender:
                drafts.append(
                    {
                        "to": sender,
                        "subject": f"Re: {subject}",
                        "body": "Hi,\n\nThanks for the message. I saw the request and will take care of it.\n\nBest,",
                    }
                )

        schedule_slots = ["09:00-10:00", "10:30-11:30", "13:00-14:00", "15:00-16:00"]
        schedule: List[Dict[str, Any]] = []
        for slot, item in zip(schedule_slots, focus_items):
            schedule.append({"time": slot, "title": item["title"], "reason": item["reason"]})

        for event in events[:3]:
            schedule.append(
                {
                    "time": f"{event.get('start', '')} - {event.get('end', '')}",
                    "title": str(event.get("title", "Calendar event")),
                    "reason": "CalendarAgent found this event on your calendar.",
                }
            )

        headline = f"Agentic plan ready: {len(focus_items)} focus item(s), {len(events)} calendar event(s), and {len(documents)} related document result(s)."
        return {
            "headline": headline,
            "focus_items": focus_items,
            "suggested_schedule": schedule,
            "drafts": drafts[:3],
            "missing_information": [] if emails or events else ["Connect Gmail/Calendar or sync demo sources."],
        }

    def _extract_due_hint(self, text: str) -> str:
        lowered = text.lower()
        for phrase in ["today", "tomorrow", "friday", "before the meeting", "deadline", "overdue"]:
            if phrase in lowered:
                return phrase
        return "No explicit due date found"

    def _action_title(self, subject: str, body: str) -> str:
        text = f"{subject} {body}".lower()
        if any(word in text for word in ["invoice", "bill", "payment"]):
            return "Review and handle payment or invoice"
        if any(word in text for word in ["presentation", "outline"]):
            return "Prepare the requested presentation material"
        if any(word in text for word in ["form", "document", "attach", "signed"]):
            return "Send the requested document"
        if any(word in text for word in ["meeting", "sync", "call"]):
            return "Prepare for or confirm the meeting"
        return f"Handle email: {subject}"
