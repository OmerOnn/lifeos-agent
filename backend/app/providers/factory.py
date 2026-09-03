"""Chooses the data provider for a request.

The choice is made *once*, from LIFEOS_DATA_MODE, and is reported in every
tool result as `data_mode`. There is no path where a Google failure silently
turns into demo data: `google` mode raises, it does not degrade.
"""

from __future__ import annotations

from typing import Any, Optional

from backend.app.core.config import get_settings
from backend.app.core.errors import ConfigurationError
from backend.app.providers.demo_provider import DemoCalendarProvider, DemoEmailProvider

VALID_MODES = {"demo", "google"}


def resolve_data_mode(override: Optional[str] = None) -> str:
    mode = (override or get_settings().data_mode or "demo").strip().lower()
    if mode not in VALID_MODES:
        raise ConfigurationError(
            f"LIFEOS_DATA_MODE must be one of {sorted(VALID_MODES)}, got '{mode}'."
        )
    return mode


def get_email_provider(user_id: str, mode: Optional[str] = None) -> Any:
    if resolve_data_mode(mode) == "demo":
        return DemoEmailProvider()
    from backend.app.providers.gmail_client import GmailClient

    return GmailClient(user_id)


def get_calendar_provider(user_id: str, mode: Optional[str] = None) -> Any:
    if resolve_data_mode(mode) == "demo":
        return DemoCalendarProvider()
    from backend.app.providers.calendar_client import CalendarClient

    return CalendarClient(user_id)
