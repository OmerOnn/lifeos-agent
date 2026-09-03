"""Scheduler locking, migrations, logging redaction and session handling."""

from __future__ import annotations

import logging

from backend.app.core.database import get_connection
from backend.app.core.logging import RedactingJSONFormatter, redact_text, redact_value
from backend.app.core.migrations import LATEST_VERSION, current_version, run_migrations
from backend.app.services.scheduler import LifeOSScheduler, SchedulerLock, target_users
from backend.app.services.user_store import UserStore


# ------------------------------------------------------------------ scheduler
def test_only_one_process_can_hold_the_scheduler_lock():
    first = SchedulerLock("test-lock")
    second = SchedulerLock("test-lock")
    try:
        assert first.acquire() is True
        assert second.acquire() is False, "a second process must not start a duplicate scheduler"
    finally:
        first.release()


def test_the_lock_is_reclaimable_after_release():
    first = SchedulerLock("test-lock")
    assert first.acquire() is True
    first.release()
    second = SchedulerLock("test-lock")
    try:
        assert second.acquire() is True
    finally:
        second.release()


def test_a_stale_lock_is_reclaimed():
    from datetime import datetime, timedelta, timezone

    owner = SchedulerLock("test-lock")
    owner.acquire()
    owner._timer.cancel()  # simulate a crashed owner: no more heartbeats
    stale = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
    with get_connection() as conn:
        conn.execute(
            "UPDATE scheduler_locks SET heartbeat_at = ? WHERE name = ?", (stale, "test-lock")
        )

    successor = SchedulerLock("test-lock")
    try:
        assert successor.acquire() is True
    finally:
        successor.release()


def test_scheduler_does_not_start_when_disabled(settings, monkeypatch):
    monkeypatch.setattr(settings, "enable_scheduler", False)
    status = LifeOSScheduler(settings).start()
    assert status["running"] is False
    assert "ENABLE_SCHEDULER" in status["reason"]


def test_scheduler_registers_all_three_jobs(settings, monkeypatch):
    monkeypatch.setattr(settings, "enable_scheduler", True)
    scheduler = LifeOSScheduler(settings)
    try:
        status = scheduler.start()
        assert status["running"] is True
        assert {job["id"] for job in status["jobs"]} == {
            "gmail_sync",
            "calendar_sync",
            "daily_brief",
        }
        assert all(job["next_run"] for job in status["jobs"])
    finally:
        scheduler.shutdown()


def test_demo_mode_targets_the_local_user(demo_mode):
    assert "local-user" in target_users()


def test_google_mode_targets_only_connected_users(connected_google):
    assert target_users() == [connected_google]


def test_scheduled_brief_job_stores_a_brief(user_id, demo_mode):
    from backend.app.services.scheduler import job_daily_brief
    from backend.app.services.sql_store import SQLStore

    outcome = job_daily_brief()
    assert outcome[user_id]["ok"] is True
    stored = SQLStore().latest_brief(user_id)
    assert stored is not None
    assert stored["trigger"] == "scheduled"


def test_scheduled_sync_job_is_idempotent(user_id, demo_mode):
    from backend.app.services.scheduler import job_sync_gmail

    first = job_sync_gmail()
    assert first[user_id]["ok"] is True
    with get_connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) c FROM emails WHERE user_id = ?", (user_id,)
        ).fetchone()["c"]
    job_sync_gmail()
    with get_connection() as conn:
        assert (
            conn.execute("SELECT COUNT(*) c FROM emails WHERE user_id = ?", (user_id,)).fetchone()[
                "c"
            ]
            == count
        )


# ----------------------------------------------------------------- migrations
def test_migrations_are_applied_and_idempotent():
    assert current_version() == LATEST_VERSION
    assert run_migrations() == LATEST_VERSION
    assert run_migrations() == LATEST_VERSION


def test_partial_unique_indexes_exist():
    with get_connection() as conn:
        indexes = {
            row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
    assert {
        "idx_emails_provider_unique",
        "idx_events_provider_unique",
        "idx_tasks_dedupe_unique",
        "idx_proposals_dedupe_unique",
    } <= indexes


def test_legacy_v02_database_upgrades_in_place(tmp_path, monkeypatch):
    """A pre-existing demo DB must survive the upgrade with its rows intact."""
    import sqlite3

    from backend.app.core.config import get_settings

    legacy = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE emails (id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL,
            subject TEXT NOT NULL, body TEXT NOT NULL, received_at TEXT, summary TEXT,
            category TEXT, urgency TEXT, requires_action INTEGER DEFAULT 0);
        CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            due_date TEXT, priority TEXT DEFAULT 'medium', status TEXT DEFAULT 'open',
            source_type TEXT, source_id TEXT, reason TEXT);
        INSERT INTO emails(sender, subject, body) VALUES ('a@b.c', 'Old email', 'legacy body');
        INSERT INTO tasks(title) VALUES ('Legacy task');
        """
    )
    conn.commit()
    conn.close()

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(legacy))
    assert run_migrations() == LATEST_VERSION

    conn = sqlite3.connect(legacy)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT COUNT(*) c FROM emails").fetchone()["c"] == 1
    assert conn.execute("SELECT COUNT(*) c FROM tasks").fetchone()["c"] == 1
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(emails)")}
    assert {"user_id", "provider_message_id", "provider_thread_id"} <= columns
    # Legacy rows have NULL provider ids and must not collide under the partial index.
    conn.execute("INSERT INTO emails(sender, subject, body) VALUES ('x@y.z', 'Another', 'b')")
    conn.commit()
    conn.close()


# -------------------------------------------------------------------- logging
def test_secrets_are_redacted_from_log_text():
    assert "ya29.secretaccesstoken" not in redact_text("token=ya29.secretaccesstoken")
    assert "1//0gLongRefreshToken" not in redact_text("refresh 1//0gLongRefreshToken")
    assert "4/0AeanS0abcdefghijklmnop" not in redact_text("code=4/0AeanS0abcdefghijklmnop")
    assert "sk-abcdefghijklmnopqrst" not in redact_text("key sk-abcdefghijklmnopqrst")
    assert redact_text("Bearer abc.def-ghi").endswith("[REDACTED]")


def test_sensitive_keys_are_redacted_from_structured_context():
    payload = redact_value(
        {
            "refresh_token": "1//x",
            "body": "raw email body",
            "nested": {"access_token": "ya29.x", "count": 3},
        }
    )
    assert payload["refresh_token"] == "[REDACTED]"
    assert payload["body"] == "[REDACTED]"
    assert payload["nested"]["access_token"] == "[REDACTED]"
    assert payload["nested"]["count"] == 3


def test_formatter_emits_redacted_json():
    import json

    record = logging.LogRecord(
        "test", logging.INFO, __file__, 1, "connected with ya29.leakedtoken", (), None
    )
    record.refresh_token = "1//alsoleaked"
    payload = json.loads(RedactingJSONFormatter().format(record))
    assert "ya29.leakedtoken" not in payload["message"]
    assert payload["context"]["refresh_token"] == "[REDACTED]"


# ------------------------------------------------------------------- sessions
def test_session_tokens_are_stored_hashed(user_id):
    store = UserStore()
    token = store.create_session(user_id)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT token_hash FROM sessions WHERE user_id = ?", (user_id,)
        ).fetchone()
    assert row["token_hash"] != token
    assert store.resolve_session(token)["id"] == user_id


def test_revoked_and_expired_sessions_stop_resolving(user_id):
    from datetime import datetime, timedelta, timezone

    store = UserStore()
    token = store.create_session(user_id)
    store.revoke_session(token)
    assert store.resolve_session(token) is None

    other = store.create_session(user_id)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    with get_connection() as conn:
        conn.execute("UPDATE sessions SET expires_at = ? WHERE revoked_at IS NULL", (past,))
    assert store.resolve_session(other) is None


def test_require_auth_rejects_anonymous_requests(client, settings, monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    response = client.get("/tasks")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"


def test_a_valid_session_header_authenticates(client, user_id, settings, monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    token = UserStore().create_session(user_id)
    response = client.get("/tasks", headers={"X-LifeOS-Session": token})
    assert response.status_code == 200


def test_google_users_are_merged_onto_the_existing_local_identity():
    store = UserStore()
    local = store.ensure_local_user()
    merged = store.upsert_google_user(
        google_sub="sub-123",
        email="me@example.com",
        display_name="Me",
        merge_into_user_id=local["id"],
    )
    assert merged["id"] == local["id"], "data synced before login must stay reachable"
    assert merged["email"] == "me@example.com"


# ------------------------------------------------------------- no WhatsApp
def test_repository_contains_no_whatsapp_integration():
    """Explicitly asserted: WhatsApp is a future goal, not an implementation."""
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[1]
    banned = re.compile(
        r"twilio|whatsapp_?(webhook|client|api)|graph\.facebook\.com|wa\.me/", re.IGNORECASE
    )
    offenders = []
    for path in list(root.glob("backend/**/*.py")) + list(root.glob("frontend/**/*.py")):
        if banned.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []

    combined = "\n".join(
        path.read_text(encoding="utf-8") for path in list(root.glob("requirements*.txt"))
    ).lower()
    assert "twilio" not in combined and "whatsapp" not in combined


def test_reserved_log_keys_never_crash_a_log_call(caplog):
    """`extra={"name": ...}` used to raise KeyError and kill startup."""
    from backend.app.core.logging import get_logger

    logger = get_logger("lifeos.test")
    with caplog.at_level(logging.INFO, logger="lifeos.test"):
        logger.info("migration applied", extra={"name": "users", "module": "x", "version": 2})
        logger.info("plain message")

    record = next(r for r in caplog.records if r.getMessage() == "migration applied")
    assert record.name_ == "users"  # renamed, not dropped
    assert record.name == "lifeos.test"  # the reserved attribute survives


def test_migrations_log_cleanly_on_a_fresh_database(tmp_path, monkeypatch):
    from backend.app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "fresh.db"))
    assert run_migrations() == LATEST_VERSION
