"""Read-only Google Calendar access.

Guarantees:
  * Scope is calendar.readonly. LifeOS can propose a schedule but cannot write
    a single event to Google.
  * `singleEvents=True` makes Google expand recurring series into concrete
    instances, so a weekly standup shows up on the right day with the right
    exceptions applied.
  * All-day events (Google sends bare dates with an *exclusive* end) are
    normalised to real UTC instants using the user's timezone.
  * Failures raise typed errors. This module NEVER returns sample data.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from backend.app.auth.credentials import GoogleCredentialManager
from backend.app.core.errors import LifeOSError
from backend.app.core.logging import get_logger
from backend.app.providers.gmail_client import _translate_http_error
from backend.app.services import timeutils

logger = get_logger(__name__)

HARD_LIMIT = 250


def _build_service(access_token: str):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    credentials = Credentials(token=access_token)
    return build("calendar", "v3", credentials=credentials, cache_discovery=False)


def normalize_event(raw: Dict[str, Any], tz) -> Dict[str, Any]:
    """Google event -> LifeOS event, with UTC instants plus local display times."""
    start_block = raw.get("start") or {}
    end_block = raw.get("end") or {}
    is_all_day = "date" in start_block and "dateTime" not in start_block

    if is_all_day:
        start_utc = timeutils.to_utc_iso(start_block.get("date"), assume_tz=tz)
        # Google's all-day end date is exclusive; keep it as the real end instant.
        end_utc = timeutils.to_utc_iso(end_block.get("date"), assume_tz=tz)
    else:
        start_utc = timeutils.to_utc_iso(start_block.get("dateTime"), assume_tz=tz)
        end_utc = timeutils.to_utc_iso(end_block.get("dateTime"), assume_tz=tz)

    if start_utc and not end_utc:
        parsed = timeutils.parse_datetime(start_utc)
        end_utc = (parsed + timedelta(hours=1)).isoformat() if parsed else start_utc

    return {
        "provider": "google",
        "provider_event_id": str(raw.get("id") or ""),
        "calendar_id": (raw.get("organizer") or {}).get("email") or "primary",
        "title": raw.get("summary") or "(no title)",
        "start": start_utc,
        "end": end_utc,
        "start_local": timeutils.to_local_iso(start_utc, tz),
        "end_local": timeutils.to_local_iso(end_utc, tz),
        "is_all_day": is_all_day,
        "timezone": start_block.get("timeZone") or str(tz),
        "location": raw.get("location"),
        "description": raw.get("description"),
        "status": raw.get("status"),
        "recurring_event_id": raw.get("recurringEventId"),
        "html_link": raw.get("htmlLink"),
    }


class CalendarClient:
    provider = "google"

    def __init__(
        self,
        user_id: str,
        credentials: Optional[GoogleCredentialManager] = None,
        service_factory=None,
        timezone_name: Optional[str] = None,
        service=None,
    ):
        self.user_id = user_id
        self.credentials = credentials or GoogleCredentialManager()
        self._service_factory = service_factory or _build_service
        # An injected service skips credential lookup entirely (tests, adapters).
        self._service = service
        self.tz = timeutils.user_timezone(timezone_name)

    def service(self):
        if self._service is None:
            self._service = self._service_factory(self.credentials.get_access_token(self.user_id))
        return self._service

    # ------------------------------------------------------------------ events
    def list_events(
        self,
        *,
        time_min_utc: str,
        time_max_utc: str,
        calendar_id: str = "primary",
        limit: int = 50,
    ) -> Dict[str, Any]:
        limit = max(1, min(int(limit), HARD_LIMIT))
        items: List[Dict[str, Any]] = []
        page_token: Optional[str] = None
        try:
            events_api = self.service().events()
            while len(items) < limit:
                response = events_api.list(
                    calendarId=calendar_id,
                    timeMin=time_min_utc,
                    timeMax=time_max_utc,
                    singleEvents=True,  # expand recurring series
                    orderBy="startTime",
                    maxResults=min(250, limit - len(items)),
                    pageToken=page_token,
                    timeZone=str(self.tz),
                ).execute()
                for raw in response.get("items", []) or []:
                    if raw.get("status") == "cancelled":
                        continue
                    items.append(normalize_event(raw, self.tz))
                page_token = response.get("nextPageToken")
                if not page_token:
                    break
        except LifeOSError:
            raise
        except Exception as exc:
            raise _translate_http_error(exc) from exc

        items.sort(key=lambda event: event.get("start") or "")
        logger.info(
            "calendar list complete",
            extra={"user_id": self.user_id, "count": len(items), "calendar_id": calendar_id},
        )
        return {
            "items": items[:limit],
            "count": len(items[:limit]),
            "provider": self.provider,
            "time_min": time_min_utc,
            "time_max": time_max_utc,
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
        try:
            response = self.service().calendarList().list().execute()
        except LifeOSError:
            raise
        except Exception as exc:
            raise _translate_http_error(exc) from exc
        return [
            {
                "id": item.get("id"),
                "summary": item.get("summary"),
                "primary": bool(item.get("primary")),
                "timezone": item.get("timeZone"),
            }
            for item in response.get("items", []) or []
        ]
