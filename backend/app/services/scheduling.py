"""Calendar-aware scheduling.

Free slots come from the user's real events, inside configured working hours,
in the user's timezone. Tasks are then placed into those gaps by deadline,
then priority, then estimated duration.

LifeOS only ever *proposes* a schedule. Calendar scope is read-only, so
nothing here writes to Google.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.services import timeutils

PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
MIN_SLOT_MINUTES = 15


def _iso(value: datetime) -> str:
    return value.astimezone(timeutils.UTC).isoformat()


def compute_free_slots(
    events: List[Dict[str, Any]],
    *,
    date: Optional[str] = None,
    timezone_name: Optional[str] = None,
    working_start: Optional[str] = None,
    working_end: Optional[str] = None,
    min_minutes: int = 30,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Gaps between events inside working hours, for one day."""
    settings = get_settings()
    tz = timeutils.user_timezone(timezone_name)
    day = timeutils.resolve_date(date, tz)

    start_time = timeutils.parse_hhmm(working_start or settings.working_hours_start, "09:00")
    end_time = timeutils.parse_hhmm(working_end or settings.working_hours_end, "18:00")
    window_start = datetime.combine(day, start_time, tzinfo=tz)
    window_end = datetime.combine(day, end_time, tzinfo=tz)
    if window_end <= window_start:
        return []

    # Never propose a slot in the past.
    reference = (now or datetime.now(tz)).astimezone(tz)
    if reference.date() == day and reference > window_start:
        window_start = _ceil_to_quarter(reference)
    if window_start >= window_end:
        return []

    busy: List[tuple] = []
    for event in events:
        if str(event.get("status")) == "cancelled":
            continue
        start = timeutils.parse_datetime(event.get("start"))
        end = timeutils.parse_datetime(event.get("end"))
        if not start or not end:
            continue
        if event.get("is_all_day"):
            # An all-day event blocks the whole working window.
            busy.append((window_start, window_end))
            continue
        busy.append((start.astimezone(tz), end.astimezone(tz)))

    merged: List[List[datetime]] = []
    for start, end in sorted(busy, key=lambda pair: pair[0]):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    slots: List[Dict[str, Any]] = []
    cursor = window_start
    for start, end in merged:
        if end <= cursor or start >= window_end:
            continue
        if start > cursor:
            _append_slot(slots, cursor, min(start, window_end), tz, min_minutes)
        cursor = max(cursor, end)
        if cursor >= window_end:
            break
    if cursor < window_end:
        _append_slot(slots, cursor, window_end, tz, min_minutes)
    return slots


def _ceil_to_quarter(moment: datetime) -> datetime:
    minutes = (15 - moment.minute % 15) % 15
    return (moment + timedelta(minutes=minutes)).replace(second=0, microsecond=0)


def _append_slot(
    slots: List[Dict[str, Any]], start: datetime, end: datetime, tz, min_minutes: int
) -> None:
    minutes = int((end - start).total_seconds() // 60)
    if minutes < max(MIN_SLOT_MINUTES, min_minutes):
        return
    slots.append(
        {
            "start": _iso(start),
            "end": _iso(end),
            "start_local": start.astimezone(tz).isoformat(),
            "end_local": end.astimezone(tz).isoformat(),
            "label": f"{start.astimezone(tz).strftime('%H:%M')}-{end.astimezone(tz).strftime('%H:%M')}",
            "minutes": minutes,
        }
    )


def _due_rank(task: Dict[str, Any], tz) -> str:
    """Sortable deadline key. Soft hints ('today', 'מחר') become real dates."""
    raw = str(task.get("due_date") or "").strip().lower()
    if not raw:
        return "9999-12-31"
    today = timeutils.today_in_tz(tz)
    if raw in {"today", "היום"}:
        return today.isoformat()
    if raw in {"tomorrow", "מחר"}:
        return (today + timedelta(days=1)).isoformat()
    if raw in {"overdue", "באיחור"}:
        return "0000-01-01"
    parsed = timeutils.parse_datetime(raw, assume_tz=tz)
    if parsed:
        return parsed.astimezone(tz).date().isoformat()
    return (today + timedelta(days=2)).isoformat()


def build_schedule(
    tasks: List[Dict[str, Any]],
    free_slots: List[Dict[str, Any]],
    events: Optional[List[Dict[str, Any]]] = None,
    *,
    timezone_name: Optional[str] = None,
    default_minutes: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Fit tasks into free slots. Never overlaps an existing event, because
    the slots themselves were derived by subtracting events."""
    settings = get_settings()
    tz = timeutils.user_timezone(timezone_name)
    default_minutes = default_minutes or settings.default_task_minutes

    ordered = sorted(
        tasks,
        key=lambda task: (
            _due_rank(task, tz),
            PRIORITY_RANK.get(str(task.get("priority", "medium")).lower(), 1),
            -int(task.get("estimated_minutes") or default_minutes),
        ),
    )

    remaining = [dict(slot) for slot in free_slots]
    schedule: List[Dict[str, Any]] = []
    unscheduled: List[Dict[str, Any]] = []

    for task in ordered:
        duration = int(task.get("estimated_minutes") or default_minutes)
        placed = False
        for slot in remaining:
            if slot["minutes"] < min(duration, MIN_SLOT_MINUTES):
                continue
            block = min(duration, slot["minutes"])
            start = timeutils.parse_datetime(slot["start"])
            if start is None:
                continue
            end = start + timedelta(minutes=block)
            schedule.append(
                {
                    "time": f"{start.astimezone(tz).strftime('%H:%M')}-{end.astimezone(tz).strftime('%H:%M')}",
                    "start": _iso(start),
                    "end": _iso(end),
                    "title": task.get("title"),
                    "reason": task.get("reason")
                    or "Scheduled into a free window before its deadline",
                    "task_id": task.get("id"),
                    "priority": task.get("priority", "medium"),
                    "due_date": task.get("due_date"),
                    "kind": "task",
                }
            )
            slot["start"] = _iso(end)
            slot["start_local"] = end.astimezone(tz).isoformat()
            slot["minutes"] -= block
            placed = True
            break
        if not placed:
            unscheduled.append(task)

    for event in events or []:
        start = timeutils.parse_datetime(event.get("start"))
        end = timeutils.parse_datetime(event.get("end"))
        if not start:
            continue
        label = (
            "all day"
            if event.get("is_all_day")
            else (
                f"{start.astimezone(tz).strftime('%H:%M')}-{end.astimezone(tz).strftime('%H:%M')}"
                if end
                else start.astimezone(tz).strftime("%H:%M")
            )
        )
        schedule.append(
            {
                "time": label,
                "start": event.get("start"),
                "end": event.get("end"),
                "title": event.get("title"),
                "reason": "Existing calendar event (LifeOS will not schedule over it)",
                "kind": "event",
                "location": event.get("location"),
            }
        )

    schedule.sort(key=lambda item: str(item.get("start") or ""))
    for task in unscheduled[:5]:
        schedule.append(
            {
                "time": "unscheduled",
                "title": task.get("title"),
                "reason": "No free working-hours window left today",
                "task_id": task.get("id"),
                "kind": "overflow",
            }
        )
    return schedule
