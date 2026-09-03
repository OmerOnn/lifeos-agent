"""Timezone-correct time handling.

Storage rule: every timestamp LifeOS persists is UTC ISO-8601 with an explicit
offset, so lexicographic string comparison in SQLite equals chronological
order. Anything shown to the user is converted back to their timezone.
"""

from __future__ import annotations

from datetime import date as date_cls
from datetime import datetime, time, timedelta, timezone
from typing import Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.app.core.config import get_settings

UTC = timezone.utc


def user_timezone(name: Optional[str] = None) -> ZoneInfo:
    candidate = name or get_settings().user_timezone
    try:
        return ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return ZoneInfo("UTC")


def parse_datetime(
    value: Optional[str], *, assume_tz: Optional[ZoneInfo] = None
) -> Optional[datetime]:
    """Parse an ISO-8601 string. Naive values are read in `assume_tz`."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:  # bare date, e.g. an all-day Google event
            parsed = datetime.combine(date_cls.fromisoformat(text[:10]), time.min)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=assume_tz or UTC)
    return parsed


def to_utc_iso(value: Optional[str], *, assume_tz: Optional[ZoneInfo] = None) -> Optional[str]:
    parsed = parse_datetime(value, assume_tz=assume_tz)
    return parsed.astimezone(UTC).isoformat() if parsed else None


def to_local_iso(value: Optional[str], tz: Optional[ZoneInfo] = None) -> Optional[str]:
    parsed = parse_datetime(value)
    return parsed.astimezone(tz or user_timezone()).isoformat() if parsed else None


def today_in_tz(tz: Optional[ZoneInfo] = None) -> date_cls:
    return datetime.now(tz or user_timezone()).date()


def resolve_date(date_str: Optional[str], tz: Optional[ZoneInfo] = None) -> date_cls:
    """Accepts YYYY-MM-DD plus the words today / tomorrow / yesterday."""
    zone = tz or user_timezone()
    if not date_str:
        return today_in_tz(zone)
    text = str(date_str).strip().lower()
    if text in {"today", "היום"}:
        return today_in_tz(zone)
    if text in {"tomorrow", "מחר"}:
        return today_in_tz(zone) + timedelta(days=1)
    if text in {"yesterday", "אתמול"}:
        return today_in_tz(zone) - timedelta(days=1)
    try:
        return date_cls.fromisoformat(text[:10])
    except ValueError:
        return today_in_tz(zone)


def day_bounds_utc(
    date_str: Optional[str] = None, tz: Optional[ZoneInfo] = None
) -> Tuple[str, str, str]:
    """Start/end of a calendar day *in the user's timezone*, expressed in UTC.

    Returns (start_utc_iso, end_utc_iso, local_date_iso). This is what makes
    "today" mean the user's today rather than the server's.
    """
    zone = tz or user_timezone()
    day = resolve_date(date_str, zone)
    start_local = datetime.combine(day, time.min, tzinfo=zone)
    end_local = start_local + timedelta(days=1)
    return (
        start_local.astimezone(UTC).isoformat(),
        end_local.astimezone(UTC).isoformat(),
        day.isoformat(),
    )


def range_bounds_utc(
    start_date: Optional[str], end_date: Optional[str], tz: Optional[ZoneInfo] = None
) -> Tuple[str, str]:
    zone = tz or user_timezone()
    start_iso, _, _ = day_bounds_utc(start_date, zone)
    _, end_iso, _ = day_bounds_utc(end_date or start_date, zone)
    return start_iso, end_iso


def parse_hhmm(value: str, fallback: str = "09:00") -> time:
    try:
        hour, _, minute = value.partition(":")
        return time(hour=int(hour), minute=int(minute or 0))
    except (ValueError, TypeError):
        hour, _, minute = fallback.partition(":")
        return time(hour=int(hour), minute=int(minute or 0))


def humanize_range(
    start_iso: Optional[str], end_iso: Optional[str], tz: Optional[ZoneInfo] = None
) -> str:
    zone = tz or user_timezone()
    start = parse_datetime(start_iso)
    end = parse_datetime(end_iso)
    if not start:
        return ""
    start_local = start.astimezone(zone)
    if not end:
        return start_local.strftime("%H:%M")
    return f"{start_local.strftime('%H:%M')}-{end.astimezone(zone).strftime('%H:%M')}"


def datetime_now_iso(tz: Optional[ZoneInfo] = None) -> str:
    return datetime.now(tz or user_timezone()).isoformat()
