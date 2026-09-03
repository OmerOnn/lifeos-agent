"""Calendar timezone handling, all-day events, recurrence and free slots."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backend.app.core.errors import GoogleNotConnectedError
from backend.app.providers.calendar_client import CalendarClient, normalize_event
from backend.app.services import timeutils
from backend.app.services.scheduling import build_schedule, compute_free_slots
from tests.fakes import FakeCalendarService

TZ = timeutils.user_timezone("Asia/Jerusalem")


def _timed_event(event_id, title, start_local, end_local, **extra):
    payload = {
        "id": event_id,
        "summary": title,
        "status": "confirmed",
        "start": {"dateTime": start_local, "timeZone": "Asia/Jerusalem"},
        "end": {"dateTime": end_local, "timeZone": "Asia/Jerusalem"},
    }
    payload.update(extra)
    return payload


# ------------------------------------------------------------- normalisation
def test_timed_event_normalises_to_utc_with_local_display():
    event = normalize_event(
        _timed_event(
            "e1",
            "Sync",
            "2026-09-03T16:00:00+03:00",
            "2026-09-03T16:30:00+03:00",
            location="Meet",
            description="d",
        ),
        TZ,
    )
    assert event["start"] == "2026-09-03T13:00:00+00:00"
    assert event["end"] == "2026-09-03T13:30:00+00:00"
    assert event["start_local"].startswith("2026-09-03T16:00:00+03:00")
    assert event["is_all_day"] is False
    assert event["location"] == "Meet"
    assert event["provider_event_id"] == "e1"


def test_all_day_event_uses_user_timezone_midnight():
    event = normalize_event(
        {
            "id": "e2",
            "summary": "Vacation",
            "status": "confirmed",
            "start": {"date": "2026-09-03"},
            "end": {"date": "2026-09-04"},
        },
        TZ,
    )
    assert event["is_all_day"] is True
    # Midnight in Asia/Jerusalem (UTC+3 in September), not midnight UTC.
    assert event["start"] == "2026-09-02T21:00:00+00:00"
    assert event["end"] == "2026-09-03T21:00:00+00:00"


def test_recurring_instance_keeps_its_series_id():
    event = normalize_event(
        _timed_event(
            "e3_20260903T060000Z",
            "Standup",
            "2026-09-03T09:00:00+03:00",
            "2026-09-03T09:15:00+03:00",
            recurringEventId="e3",
        ),
        TZ,
    )
    assert event["recurring_event_id"] == "e3"
    assert event["provider_event_id"] == "e3_20260903T060000Z"


def test_event_without_end_gets_a_one_hour_default():
    event = normalize_event(
        {
            "id": "e4",
            "summary": "Open ended",
            "start": {"dateTime": "2026-09-03T10:00:00+03:00"},
            "end": {},
        },
        TZ,
    )
    assert event["start"] == "2026-09-03T07:00:00+00:00"
    assert event["end"] == "2026-09-03T08:00:00+00:00"


# ----------------------------------------------------------------- api calls
def test_today_uses_user_timezone_day_boundaries(user_id):
    service = FakeCalendarService([])
    client = CalendarClient(user_id, service=service, timezone_name="Asia/Jerusalem")
    client.get_events_for_date(date="2026-09-03")
    call = service.events_api.calls[0]

    # 00:00 and 24:00 Jerusalem time expressed in UTC.
    assert call["timeMin"] == "2026-09-02T21:00:00+00:00"
    assert call["timeMax"] == "2026-09-03T21:00:00+00:00"
    assert call["singleEvents"] is True  # expands recurring series
    assert call["orderBy"] == "startTime"


def test_requested_date_is_respected(user_id):
    service = FakeCalendarService([])
    client = CalendarClient(user_id, service=service, timezone_name="Asia/Jerusalem")
    result = client.get_events_for_date(date="2026-12-25")
    assert result["date"] == "2026-12-25"
    # December is UTC+2 in Jerusalem.
    assert service.events_api.calls[0]["timeMin"] == "2026-12-24T22:00:00+00:00"


def test_cancelled_events_are_dropped(user_id):
    events = [
        _timed_event("ok", "Kept", "2026-09-03T10:00:00+03:00", "2026-09-03T11:00:00+03:00"),
        {
            "id": "gone",
            "summary": "Cancelled",
            "status": "cancelled",
            "start": {"dateTime": "2026-09-03T12:00:00+03:00"},
            "end": {"dateTime": "2026-09-03T13:00:00+03:00"},
        },
    ]
    client = CalendarClient(
        user_id, service=FakeCalendarService(events), timezone_name="Asia/Jerusalem"
    )
    result = client.get_events_for_date(date="2026-09-03")
    assert result["count"] == 1
    assert result["items"][0]["title"] == "Kept"


def test_calendar_without_credentials_raises_not_connected(user_id, google_mode):
    with pytest.raises(GoogleNotConnectedError):
        CalendarClient(user_id).get_events_for_date()


# ---------------------------------------------------------------- free slots
def _slot_labels(slots):
    return [slot["label"] for slot in slots]


def test_free_slots_exclude_busy_time_and_respect_working_hours():
    events = [
        normalize_event(
            _timed_event("a", "Meeting", "2026-09-03T10:00:00+03:00", "2026-09-03T11:00:00+03:00"),
            TZ,
        ),
        normalize_event(
            _timed_event("b", "Review", "2026-09-03T14:00:00+03:00", "2026-09-03T15:30:00+03:00"),
            TZ,
        ),
    ]
    reference = datetime(2026, 9, 3, 7, 0, tzinfo=TZ)  # before working hours
    slots = compute_free_slots(
        events, date="2026-09-03", timezone_name="Asia/Jerusalem", min_minutes=30, now=reference
    )
    assert _slot_labels(slots) == ["09:00-10:00", "11:00-14:00", "15:30-18:00"]


def test_overlapping_events_are_merged():
    events = [
        normalize_event(
            _timed_event("a", "A", "2026-09-03T10:00:00+03:00", "2026-09-03T12:00:00+03:00"), TZ
        ),
        normalize_event(
            _timed_event("b", "B", "2026-09-03T11:00:00+03:00", "2026-09-03T13:00:00+03:00"), TZ
        ),
    ]
    reference = datetime(2026, 9, 3, 7, 0, tzinfo=TZ)
    slots = compute_free_slots(
        events, date="2026-09-03", timezone_name="Asia/Jerusalem", min_minutes=30, now=reference
    )
    assert _slot_labels(slots) == ["09:00-10:00", "13:00-18:00"]


def test_all_day_event_blocks_the_whole_day():
    events = [
        normalize_event(
            {
                "id": "v",
                "summary": "Vacation",
                "start": {"date": "2026-09-03"},
                "end": {"date": "2026-09-04"},
            },
            TZ,
        )
    ]
    reference = datetime(2026, 9, 3, 7, 0, tzinfo=TZ)
    slots = compute_free_slots(
        events, date="2026-09-03", timezone_name="Asia/Jerusalem", now=reference
    )
    assert slots == []


def test_past_time_today_is_never_offered():
    reference = datetime(2026, 9, 3, 13, 5, tzinfo=TZ)
    slots = compute_free_slots(
        [], date="2026-09-03", timezone_name="Asia/Jerusalem", min_minutes=30, now=reference
    )
    assert _slot_labels(slots) == ["13:15-18:00"]


# ----------------------------------------------------------------- schedule
def test_schedule_never_overlaps_an_existing_event():
    events = [
        normalize_event(
            _timed_event("a", "Standup", "2026-09-03T09:00:00+03:00", "2026-09-03T09:30:00+03:00"),
            TZ,
        )
    ]
    reference = datetime(2026, 9, 3, 7, 0, tzinfo=TZ)
    slots = compute_free_slots(
        events, date="2026-09-03", timezone_name="Asia/Jerusalem", now=reference
    )
    tasks = [
        {
            "id": 1,
            "title": "Write report",
            "priority": "high",
            "due_date": "2026-09-03",
            "estimated_minutes": 60,
        }
    ]
    schedule = build_schedule(tasks, slots, events, timezone_name="Asia/Jerusalem")

    task_blocks = [item for item in schedule if item["kind"] == "task"]
    assert task_blocks[0]["time"] == "09:30-10:30"  # after the standup, not during
    assert any(item["kind"] == "event" and item["title"] == "Standup" for item in schedule)


def test_schedule_orders_by_deadline_then_priority():
    reference = datetime(2026, 9, 3, 7, 0, tzinfo=TZ)
    slots = compute_free_slots([], date="2026-09-03", timezone_name="Asia/Jerusalem", now=reference)
    tasks = [
        {
            "id": 1,
            "title": "Later low",
            "priority": "low",
            "due_date": "2026-09-30",
            "estimated_minutes": 30,
        },
        {
            "id": 2,
            "title": "Today medium",
            "priority": "medium",
            "due_date": "today",
            "estimated_minutes": 30,
        },
        {
            "id": 3,
            "title": "Today high",
            "priority": "high",
            "due_date": "today",
            "estimated_minutes": 30,
        },
    ]
    titles = [
        item["title"]
        for item in build_schedule(tasks, slots, [], timezone_name="Asia/Jerusalem")
        if item["kind"] == "task"
    ]
    assert titles[:2] == ["Today high", "Today medium"]
    assert titles[-1] == "Later low"


def test_tasks_that_do_not_fit_are_reported_as_overflow():
    reference = datetime(2026, 9, 3, 17, 30, tzinfo=TZ)  # 30 minutes of working day left
    slots = compute_free_slots(
        [], date="2026-09-03", timezone_name="Asia/Jerusalem", min_minutes=15, now=reference
    )
    tasks = [
        {"id": index, "title": f"T{index}", "priority": "medium", "estimated_minutes": 60}
        for index in range(3)
    ]
    schedule = build_schedule(tasks, slots, [], timezone_name="Asia/Jerusalem")
    assert any(item["kind"] == "overflow" for item in schedule)


# ---------------------------------------------------------------- timeutils
def test_day_bounds_handle_dst_offsets():
    winter = timeutils.day_bounds_utc("2026-01-15", TZ)
    summer = timeutils.day_bounds_utc("2026-07-15", TZ)
    assert winter[0].endswith("22:00:00+00:00")  # UTC+2
    assert summer[0].endswith("21:00:00+00:00")  # UTC+3


def test_relative_dates_resolve_in_user_timezone():
    today = timeutils.today_in_tz(TZ)
    assert timeutils.resolve_date("today", TZ) == today
    assert timeutils.resolve_date("tomorrow", TZ) == today + timedelta(days=1)
    assert timeutils.resolve_date("מחר", TZ) == today + timedelta(days=1)
    assert timeutils.resolve_date("2026-03-01", TZ).isoformat() == "2026-03-01"
