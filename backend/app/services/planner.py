from __future__ import annotations

from typing import Any, Optional


def extract_due_hint(text: str) -> Optional[str]:
    lower = text.lower()
    if "today" in lower:
        return "today"
    if "tomorrow" in lower:
        return "tomorrow"
    if "friday" in lower:
        return "Friday"
    if "before the meeting" in lower:
        return "before the related meeting"
    if "deadline" in lower:
        return "deadline mentioned in source"
    return None


def task_title_from_email(email: dict[str, Any]) -> str:
    subject = email.get("subject", "")
    body = email.get("body", "")
    text = f"{subject} {body}".lower()
    if "invoice" in text or "bill" in text or "payment" in text:
        return f"Review payment/invoice: {subject}"
    if "presentation" in text:
        return f"Prepare or send presentation: {subject}"
    if "document" in text or "form" in text or "signed" in text:
        return f"Send requested document: {subject}"
    if "meeting" in text or "call" in text:
        return f"Prepare for meeting: {subject}"
    return f"Handle email: {subject}"


def create_daily_schedule(tasks: list[dict[str, Any]], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    schedule: list[dict[str, Any]] = []
    slots = ["09:00-10:00", "10:30-11:30", "13:00-14:00", "15:00-16:00"]
    for slot, task in zip(slots, tasks[:4]):
        schedule.append(
            {
                "time": slot,
                "title": task.get("title"),
                "reason": task.get("reason") or "Prioritized from detected action items",
            }
        )
    if events:
        schedule.append({"time": "Calendar", "title": f"You also have {len(events)} calendar event(s)", "reason": "Imported from calendar data"})
    return schedule


def draft_reply_for_email(email: dict[str, Any]) -> dict[str, Any]:
    return {
        "to": email.get("sender"),
        "subject": f"Re: {email.get('subject', '')}",
        "body": (
            "Hi,\n\n"
            "Thanks for the message. I saw the request and will take care of it.\n\n"
            "Best,"
        ),
        "source_email_id": email.get("id"),
    }
