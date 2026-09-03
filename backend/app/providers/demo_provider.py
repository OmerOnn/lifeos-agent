"""Explicit demo provider backed by sample_data/.

This is only ever selected when LIFEOS_DATA_MODE=demo. It is *never* used as a
fallback when Google fails - that is the whole point of keeping it in its own
module behind an explicit mode switch. Every result it returns is labelled
`provider: "demo"` so a caller can never mistake it for real mail.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.core.errors import NotFoundError
from backend.app.services import timeutils


def _stable_id(prefix: str, *parts: Any) -> str:
    raw = "|".join(str(part) for part in parts)
    return f"{prefix}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]}"


class DemoDataset:
    def __init__(self, root: Optional[Path] = None, shift_dates: bool = True):
        self.root = Path(root or "sample_data")
        self.shift_dates = shift_dates
        self.tz = timeutils.user_timezone()

    def _read(self, name: str) -> List[Dict[str, Any]]:
        path = self.root / name
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        return data if isinstance(data, list) else []

    def _shift(self, iso_value: Optional[str], anchor_day) -> Optional[str]:
        """Map the fixture's own day onto today so the demo is not empty.

        Only demo mode does this, and the tool result flags it with
        `demo_dates_shifted: true`.
        """
        parsed = timeutils.parse_datetime(iso_value, assume_tz=self.tz)
        if parsed is None:
            return None
        if self.shift_dates and anchor_day is not None:
            local = parsed.astimezone(self.tz)
            delta = timeutils.today_in_tz(self.tz) - anchor_day
            local = local + timedelta(days=delta.days)
            parsed = local
        return parsed.astimezone(timeutils.UTC).isoformat()

    def _anchor(self, records: List[Dict[str, Any]], field: str):
        days = []
        for record in records:
            parsed = timeutils.parse_datetime(record.get(field), assume_tz=self.tz)
            if parsed:
                days.append(parsed.astimezone(self.tz).date())
        return min(days) if days else None

    # ------------------------------------------------------------------ emails
    def emails(self) -> List[Dict[str, Any]]:
        raw_records = self._read("emails.json")
        anchor = self._anchor(raw_records, "received_at")
        items: List[Dict[str, Any]] = []
        for record in raw_records:
            received = self._shift(record.get("received_at"), anchor)
            sender = str(record.get("sender", ""))
            subject = str(record.get("subject", ""))
            items.append(
                {
                    "provider": "demo",
                    # Stable across runs -> re-syncing demo data is idempotent too.
                    "provider_message_id": _stable_id(
                        "demo-msg", sender, subject, record.get("received_at")
                    ),
                    "provider_thread_id": _stable_id("demo-thread", sender, subject),
                    "sender": sender,
                    "recipients": str(record.get("recipients", "me@example.com")),
                    "cc": "",
                    "subject": subject,
                    "body": str(record.get("body", "")),
                    "snippet": str(record.get("body", ""))[:200],
                    "received_at": received,
                    "labels": ["INBOX"] + (["UNREAD"] if record.get("unread", True) else []),
                    "is_unread": bool(record.get("unread", True)),
                    "attachments": [],
                    "has_attachments": False,
                }
            )
        items.sort(key=lambda item: item.get("received_at") or "", reverse=True)
        return items

    # ------------------------------------------------------------------ events
    def events(self) -> List[Dict[str, Any]]:
        raw_records = self._read("calendar.json")
        anchor = self._anchor(raw_records, "start")
        items: List[Dict[str, Any]] = []
        for record in raw_records:
            start = self._shift(record.get("start"), anchor)
            end = self._shift(record.get("end"), anchor)
            items.append(
                {
                    "provider": "demo",
                    "provider_event_id": _stable_id(
                        "demo-evt", record.get("title"), record.get("start")
                    ),
                    "calendar_id": "demo-primary",
                    "title": str(record.get("title", "(no title)")),
                    "start": start,
                    "end": end,
                    "start_local": timeutils.to_local_iso(start, self.tz),
                    "end_local": timeutils.to_local_iso(end, self.tz),
                    "is_all_day": bool(record.get("all_day", False)),
                    "timezone": str(self.tz),
                    "location": record.get("location"),
                    "description": record.get("description"),
                    "status": "confirmed",
                    "recurring_event_id": None,
                    "html_link": None,
                }
            )
        items.sort(key=lambda item: item.get("start") or "")
        return items


_QUERY_FROM = re.compile(r"from:(\S+)", re.I)
_QUERY_SUBJECT = re.compile(r"subject:(\S+)", re.I)
_QUERY_NEWER = re.compile(r"newer_than:(\d+)([dmy])", re.I)


class DemoEmailProvider:
    provider = "demo"

    def __init__(self, dataset: Optional[DemoDataset] = None):
        settings = get_settings()
        self.dataset = dataset or DemoDataset(shift_dates=True)
        self.settings = settings

    def _matches(self, email: Dict[str, Any], query: str) -> bool:
        """A small, honest subset of Gmail query syntax for the fixtures."""
        if not query:
            return True
        remaining = query

        for match in _QUERY_FROM.finditer(query):
            remaining = remaining.replace(match.group(0), " ")
            if match.group(1).lower() not in str(email.get("sender", "")).lower():
                return False
        for match in _QUERY_SUBJECT.finditer(query):
            remaining = remaining.replace(match.group(0), " ")
            if match.group(1).lower() not in str(email.get("subject", "")).lower():
                return False
        newer = _QUERY_NEWER.search(query)
        if newer:
            remaining = remaining.replace(newer.group(0), " ")
            multiplier = {"d": 1, "m": 30, "y": 365}[newer.group(2).lower()]
            cutoff = datetime.now(timeutils.UTC) - timedelta(days=int(newer.group(1)) * multiplier)
            received = timeutils.parse_datetime(email.get("received_at"))
            if received and received < cutoff:
                return False
        if "is:unread" in remaining.lower():
            remaining = re.sub(r"is:unread", " ", remaining, flags=re.I)
            if not email.get("is_unread"):
                return False

        terms = [
            term.strip('"()').lower()
            for term in remaining.split()
            if term.strip('"()') and not term.startswith("-") and term.upper() != "OR"
        ]
        if not terms:
            return True
        haystack = (
            f"{email.get('subject', '')} {email.get('body', '')} {email.get('sender', '')}".lower()
        )
        return any(term in haystack for term in terms)

    def search_messages(
        self,
        query: str = "",
        limit: int = 20,
        page_token: Optional[str] = None,  # noqa: ARG002
    ) -> Dict[str, Any]:
        """`page_token` mirrors GmailClient; the fixture set is never paged."""
        items = [email for email in self.dataset.emails() if self._matches(email, query or "")]
        return {
            "items": items[: max(1, int(limit))],
            "count": len(items[: max(1, int(limit))]),
            "query": query,
            "next_page_token": None,
            "provider": self.provider,
            "demo_dates_shifted": self.dataset.shift_dates,
        }

    def get_recent_messages(self, limit: int = 20, days: int = 3) -> Dict[str, Any]:
        return self.search_messages(query=f"newer_than:{days}d", limit=limit)

    def get_unread_messages(self, limit: int = 20) -> Dict[str, Any]:
        return self.search_messages(query="is:unread", limit=limit)

    def find_action_messages(
        self,
        limit: int = 20,
        days: int = 5,  # noqa: ARG002 - mirrors GmailClient; fixtures are not dated
    ) -> Dict[str, Any]:
        keywords = [
            "please",
            "send",
            "submit",
            "review",
            "pay",
            "prepare",
            "confirm",
            "before",
            "deadline",
            "today",
            "tomorrow",
            "sign",
        ]
        items = [
            email
            for email in self.dataset.emails()
            if any(
                word in f"{email.get('subject', '')} {email.get('body', '')}".lower()
                for word in keywords
            )
        ]
        return {
            "items": items[:limit],
            "count": len(items[:limit]),
            "query": "demo:action-keywords",
            "next_page_token": None,
            "provider": self.provider,
            "demo_dates_shifted": self.dataset.shift_dates,
        }

    def get_message(self, message_id: str) -> Dict[str, Any]:
        for email in self.dataset.emails():
            if email["provider_message_id"] == message_id:
                return email
        raise NotFoundError(f"No demo message with id {message_id}.")

    def get_profile(self) -> Dict[str, Any]:
        emails = self.dataset.emails()
        return {
            "email_address": "demo@lifeos.local",
            "messages_total": len(emails),
            "threads_total": len(emails),
        }


class DemoCalendarProvider:
    provider = "demo"

    def __init__(self, dataset: Optional[DemoDataset] = None):
        self.dataset = dataset or DemoDataset(shift_dates=True)
        self.tz = timeutils.user_timezone()

    def list_events(
        self,
        *,
        time_min_utc: str,
        time_max_utc: str,
        calendar_id: str = "primary",  # noqa: ARG002 - mirrors CalendarClient
        limit: int = 50,
    ) -> Dict[str, Any]:
        items = [
            event
            for event in self.dataset.events()
            if (event.get("end") or "") >= time_min_utc
            and (event.get("start") or "") <= time_max_utc
        ]
        return {
            "items": items[:limit],
            "count": len(items[:limit]),
            "provider": self.provider,
            "time_min": time_min_utc,
            "time_max": time_max_utc,
            "demo_dates_shifted": self.dataset.shift_dates,
        }

    def get_events_for_date(self, date: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
        start, end, local_date = timeutils.day_bounds_utc(date, self.tz)
        result = self.list_events(time_min_utc=start, time_max_utc=end, limit=limit)
        result["date"] = local_date
        result["timezone"] = str(self.tz)
        return result

    def get_upcoming_events(self, days: int = 7, limit: int = 50) -> Dict[str, Any]:
        now = datetime.now(self.tz)
        start = now.astimezone(timeutils.UTC).isoformat()
        end = (now + timedelta(days=max(1, int(days)))).astimezone(timeutils.UTC).isoformat()
        result = self.list_events(time_min_utc=start, time_max_utc=end, limit=limit)
        result["days"] = days
        result["timezone"] = str(self.tz)
        return result

    def list_calendars(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": "demo-primary",
                "summary": "Demo calendar",
                "primary": True,
                "timezone": str(self.tz),
            }
        ]
