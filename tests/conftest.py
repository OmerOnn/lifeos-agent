"""Test configuration.

Environment is set BEFORE any backend import because `get_settings()` is
`@lru_cache`d and several modules read it at import time.

No test may touch the network: `requests` and the Google API clients are
either patched per-test or unreachable by construction (demo mode).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

# Stable across re-imports: importing this module twice must not point the
# settings at a second, un-migrated database.
_TMP = Path(os.environ.setdefault("LIFEOS_TEST_ROOT", tempfile.mkdtemp(prefix="lifeos-tests-")))

os.environ.update(
    {
        "APP_ENV": "test",
        "LOG_LEVEL": "WARNING",
        "SQLITE_PATH": str(_TMP / "lifeos.db"),
        "CHROMA_PATH": str(_TMP / "chroma"),
        "CHROMA_COLLECTION": "lifeos_test",
        "LIFEOS_DATA_MODE": "demo",
        "LIFEOS_TOOL_MODE": "internal",
        "EMBEDDING_PROVIDER": "local",
        "OPENAI_API_KEY": "",
        "USER_TIMEZONE": "Asia/Jerusalem",
        "WORKING_HOURS_START": "09:00",
        "WORKING_HOURS_END": "18:00",
        "ENABLE_SCHEDULER": "false",
        "RATE_LIMIT_ENABLED": "false",
        "LIFEOS_REQUIRE_AUTH": "false",
        "GOOGLE_CLIENT_ID": "test-client-id.apps.googleusercontent.com",
        "GOOGLE_CLIENT_SECRET": "test-client-secret",
        "GOOGLE_REDIRECT_URI": "http://localhost:8000/auth/google/callback",
        "CORS_ALLOW_ORIGINS": "http://localhost:8501",
    }
)

from cryptography.fernet import Fernet

os.environ.setdefault("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())

from backend.app.core.config import get_settings
from backend.app.core.database import get_connection, init_db

TABLES = [
    "chat_messages",
    "conversations",
    "action_proposals",
    "daily_briefs",
    "sync_state",
    "draft_replies",
    "tasks",
    "documents",
    "calendar_events",
    "emails",
    "google_credentials",
    "sessions",
    "oauth_states",
    "users",
    "scheduler_locks",
]


def pytest_sessionstart(session):
    init_db()


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def clean_database():
    """Every test starts from an empty, migrated database and vector store."""
    init_db()
    with get_connection() as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("PRAGMA foreign_keys = ON")
    from backend.app.services.vector_store import VectorStore

    VectorStore().reset()
    yield


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def user_id() -> str:
    from backend.app.services.user_store import UserStore

    return str(UserStore().ensure_local_user()["id"])


@pytest.fixture
def second_user_id() -> str:
    from backend.app.services.user_store import UserStore

    user = UserStore().upsert_google_user(
        google_sub="other-google-sub", email="other@example.com", display_name="Other"
    )
    return str(user["id"])


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from backend.app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def demo_mode(monkeypatch):
    monkeypatch.setenv("LIFEOS_DATA_MODE", "demo")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def google_mode(monkeypatch):
    """Switch to real-Google mode WITHOUT any credentials stored.

    Used to prove that failures surface as errors instead of demo data.
    """
    monkeypatch.setenv("LIFEOS_DATA_MODE", "google")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def connected_google(user_id, monkeypatch):
    """A user with stored (encrypted) credentials and a live access token."""
    from datetime import datetime, timedelta, timezone

    from backend.app.services.user_store import UserStore

    UserStore().save_google_credentials(
        user_id=user_id,
        refresh_token="1//test-refresh-token",
        access_token="ya29.test-access-token",
        access_token_expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        scopes="openid email profile https://www.googleapis.com/auth/gmail.readonly",
        token_uri="https://oauth2.googleapis.com/token",
        google_email="user@example.com",
    )
    monkeypatch.setenv("LIFEOS_DATA_MODE", "google")
    get_settings.cache_clear()
    yield user_id
    get_settings.cache_clear()
