"""Synchronisation: idempotency, mode separation, and no silent fallback."""

from __future__ import annotations

from backend.app.core.database import get_connection
from backend.app.services.ingestion import IngestionService
from backend.app.services.sql_store import SQLStore
from backend.app.services.sync import SyncService
from backend.app.services.vector_store import VectorStore
from backend.app.tools.tool_hub import ToolHub


def _count(table, user_id):
    with get_connection() as conn:
        return conn.execute(
            f"SELECT COUNT(*) c FROM {table} WHERE user_id = ?", (user_id,)
        ).fetchone()["c"]


# ------------------------------------------------------------- idempotency
def test_repeated_email_sync_updates_instead_of_duplicating(user_id, demo_mode):
    service = SyncService(user_id)
    first = service.sync_emails()
    assert first["ok"] is True
    assert first["count"] > 0
    after_first = _count("emails", user_id)

    second = SyncService(user_id).sync_emails()
    assert second["count"] == first["count"]
    assert _count("emails", user_id) == after_first


def test_repeated_calendar_sync_does_not_duplicate(user_id, demo_mode):
    SyncService(user_id).sync_calendar(days=30)
    after_first = _count("calendar_events", user_id)
    assert after_first > 0
    SyncService(user_id).sync_calendar(days=30)
    assert _count("calendar_events", user_id) == after_first


def test_full_sync_today_is_idempotent(user_id, demo_mode):
    first = SyncService(user_id).sync_today()
    counts = (
        _count("emails", user_id),
        _count("calendar_events", user_id),
        _count("documents", user_id),
    )
    assert first["ok"] is True
    assert all(value > 0 for value in counts)

    SyncService(user_id).sync_today()
    assert (
        _count("emails", user_id),
        _count("calendar_events", user_id),
        _count("documents", user_id),
    ) == counts


def test_changed_message_updates_the_existing_row(user_id):
    ingestion = IngestionService()
    base = {
        "provider": "google",
        "provider_message_id": "gmail-1",
        "sender": "a@example.com",
        "subject": "Original",
        "body": "first version",
        "received_at": "2026-09-03T06:00:00+00:00",
    }
    first = ingestion.index_email(user_id, base)
    assert first["created"] is True

    updated = ingestion.index_email(
        user_id, {**base, "subject": "Edited", "body": "second version"}
    )
    assert updated["created"] is False
    assert updated["id"] == first["id"]

    stored = SQLStore().get_email(user_id, provider_message_id="gmail-1")
    assert stored["subject"] == "Edited"
    assert _count("emails", user_id) == 1


def test_vector_chunks_are_not_duplicated_on_reindex(user_id):
    ingestion = IngestionService()
    email = {
        "provider": "google",
        "provider_message_id": "gmail-2",
        "sender": "a@example.com",
        "subject": "Report",
        "body": "quarterly report about revenue " * 20,
    }
    ingestion.index_email(user_id, email)
    first = VectorStore().count(user_id)
    ingestion.index_email(user_id, email)
    assert VectorStore().count(user_id) == first


def test_document_reindex_is_skipped_when_content_is_unchanged(user_id):
    ingestion = IngestionService()
    first = ingestion.index_document(user_id, "note.txt", "hello world", source_type="note")
    second = ingestion.index_document(user_id, "note.txt", "hello world", source_type="note")
    third = ingestion.index_document(
        user_id, "note.txt", "hello different world", source_type="note"
    )
    assert first["changed"] is True
    assert second["changed"] is False
    assert third["changed"] is True
    assert _count("documents", user_id) == 1


# ------------------------------------------------------------ mode handling
def test_demo_results_are_labelled_demo(user_id, demo_mode):
    result = ToolHub(user_id).call("gmail.search_emails", {"query": "newer_than:30d", "limit": 5})
    assert result["ok"] is True
    assert result["data_mode"] == "demo"
    assert all(item["provider"] == "demo" for item in result["items"])


def test_google_mode_without_credentials_errors_and_returns_no_data(user_id, google_mode):
    """The core no-silent-fallback guarantee."""
    result = ToolHub(user_id).call("gmail.search_emails", {"query": "x", "limit": 5})
    assert result["ok"] is False
    assert result["items"] == []
    assert result["error"]["code"] == "google_not_connected"
    assert result["data_mode"] == "google"
    assert _count("emails", user_id) == 0  # nothing was written either


def test_google_mode_calendar_failure_does_not_return_sample_events(user_id, google_mode):
    result = ToolHub(user_id).call("calendar.get_today_events", {"date": "today"})
    assert result["ok"] is False
    assert result["items"] == []
    assert result["error"]["code"] == "google_not_connected"


def test_failed_sync_is_recorded_as_an_error(user_id, google_mode):
    outcome = SyncService(user_id).sync_emails()
    assert outcome["ok"] is False
    state = {row["source"]: row for row in SQLStore().get_sync_state(user_id)}
    assert state["gmail"]["last_status"] == "error"
    assert "google_not_connected" in state["gmail"]["last_error"]


def test_documents_are_not_faked_in_google_mode(user_id, google_mode):
    outcome = SyncService(user_id).sync_local_documents()
    assert outcome["skipped"] is True
    assert _count("documents", user_id) == 0


def test_successful_sync_is_recorded(user_id, demo_mode):
    SyncService(user_id).sync_emails()
    state = {row["source"]: row for row in SQLStore().get_sync_state(user_id)}
    assert state["gmail"]["last_status"] == "ok"
    assert state["gmail"]["items_written"] > 0
    assert state["gmail"]["data_mode"] == "demo"


# --------------------------------------------------------------- isolation
def test_reset_only_clears_the_requesting_user(user_id, second_user_id, demo_mode):
    IngestionService().index_email(
        second_user_id,
        {
            "provider": "google",
            "provider_message_id": "other-1",
            "sender": "x@y.z",
            "subject": "Other user",
            "body": "private",
        },
    )
    SyncService(user_id).sync_today(reset=True)

    assert _count("emails", second_user_id) == 1
    assert _count("emails", user_id) > 0


def test_reset_does_not_delete_google_credentials(connected_google, demo_mode):
    from backend.app.services.user_store import UserStore

    SyncService(connected_google).sync_today(reset=True)
    assert UserStore().get_google_credentials_row(connected_google) is not None


def test_required_arguments_are_enforced(user_id, demo_mode):
    """Schema validation is a security control, not just hygiene."""
    hub = ToolHub(user_id)
    missing = hub.call("gmail.search_emails", {"limit": 5})
    assert missing["ok"] is False
    assert missing["error"]["code"] == "validation_error"

    unknown = hub.call("tasks.get_open_tasks", {"limit": 5, "sql": "DROP TABLE tasks"})
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "validation_error"
