"""Task extraction, deduplication, status filtering and lifecycle."""

from __future__ import annotations

from backend.app.services.sql_store import SQLStore, build_task_dedupe_key
from backend.app.services.task_extraction import TaskExtractor

SUMMARIES = [
    {
        "source_id": "1",
        "provider_message_id": "gmail-1",
        "sender": "daniel@example.com",
        "subject": "Signed form before Friday",
        "summary": "Daniel needs the signed form.",
        "requires_action": True,
        "priority": "high",
        "detected_deadline": "friday",
        "suggested_action": "Send the requested document: Signed form before Friday",
        "category": "document",
    },
    {
        "source_id": "2",
        "provider_message_id": "gmail-2",
        "sender": "news@example.com",
        "subject": "Newsletter",
        "summary": "Weekly tips.",
        "requires_action": False,
        "priority": "low",
        "detected_deadline": None,
        "suggested_action": "",
        "category": "fyi",
    },
]


# ------------------------------------------------------------------- dedupe
def test_dedupe_key_is_deterministic_and_title_normalised():
    first = build_task_dedupe_key("email", "gmail-1", "Send  the   Form")
    second = build_task_dedupe_key("email", "gmail-1", "send the form")
    assert first == second
    assert build_task_dedupe_key("email", "gmail-2", "send the form") != first


def test_extraction_persists_tasks(user_id):
    result = TaskExtractor().extract_from_summaries(user_id, SUMMARIES)
    assert len(result["created"]) == 1
    assert result["skipped_no_action"] == 1

    tasks = SQLStore().list_tasks(user_id)
    assert len(tasks) == 1
    assert tasks[0]["source_type"] == "email"
    assert tasks[0]["source_id"] == "gmail-1"
    assert tasks[0]["priority"] == "high"
    assert tasks[0]["estimated_minutes"] == 45


def test_running_extraction_twice_creates_no_duplicates(user_id):
    extractor = TaskExtractor()
    extractor.extract_from_summaries(user_id, SUMMARIES)
    second = extractor.extract_from_summaries(user_id, SUMMARIES)

    assert second["created"] == []
    assert len(second["already_existed"]) == 1
    assert len(SQLStore().list_tasks(user_id, status=None)) == 1


def test_completed_task_is_not_resurrected_by_re_extraction(user_id):
    extractor = TaskExtractor()
    extractor.extract_from_summaries(user_id, SUMMARIES)
    store = SQLStore()
    task_id = store.list_tasks(user_id)[0]["id"]
    store.update_task(user_id, task_id, status="completed")

    extractor.extract_from_summaries(user_id, SUMMARIES)
    assert store.list_tasks(user_id, status="open") == []
    assert len(store.list_tasks(user_id, status="completed")) == 1


# ------------------------------------------------------------ status filter
def test_get_open_tasks_returns_only_open(user_id):
    store = SQLStore()
    for title, status in [("open one", "open"), ("done", "completed"), ("gone", "dismissed")]:
        task_id, _ = store.upsert_task(
            user_id=user_id, title=title, source_type="manual", source_id=title
        )
        if status != "open":
            store.update_task(user_id, task_id, status=status)

    open_tasks = store.list_tasks(user_id, status="open")
    assert [task["title"] for task in open_tasks] == ["open one"]
    assert len(store.list_tasks(user_id, status=None)) == 3


def test_tool_get_open_tasks_filters_status(user_id):
    from backend.app.tools.tool_hub import ToolHub

    store = SQLStore()
    task_id, _ = store.upsert_task(
        user_id=user_id, title="done", source_type="manual", source_id="d"
    )
    store.update_task(user_id, task_id, status="completed")
    store.upsert_task(user_id=user_id, title="still open", source_type="manual", source_id="o")

    result = ToolHub(user_id).call("tasks.get_open_tasks", {"limit": 50})
    assert result["ok"] is True
    assert [item["title"] for item in result["items"]] == ["still open"]


# --------------------------------------------------------------- lifecycle
def test_completion_sets_a_timestamp(user_id):
    store = SQLStore()
    task_id, _ = store.upsert_task(
        user_id=user_id, title="finish", source_type="manual", source_id="f"
    )
    updated = store.update_task(user_id, task_id, status="completed")
    assert updated["status"] == "completed"
    assert updated["completed_at"] is not None


def test_tasks_are_user_scoped(user_id, second_user_id):
    store = SQLStore()
    task_id, _ = store.upsert_task(
        user_id=user_id, title="mine", source_type="manual", source_id="m"
    )
    assert store.get_task(second_user_id, task_id) is None
    assert store.update_task(second_user_id, task_id, status="completed") is None
    assert store.get_task(user_id, task_id)["status"] == "open"


def test_same_title_from_different_users_does_not_collide(user_id, second_user_id):
    store = SQLStore()
    first, created_a = store.upsert_task(
        user_id=user_id, title="Pay bill", source_type="email", source_id="m1"
    )
    second, created_b = store.upsert_task(
        user_id=second_user_id, title="Pay bill", source_type="email", source_id="m1"
    )
    assert created_a and created_b
    assert first != second


def test_upsert_preserves_a_manually_edited_status(user_id):
    store = SQLStore()
    task_id, _ = store.upsert_task(
        user_id=user_id, title="Review", source_type="email", source_id="m9", priority="low"
    )
    store.update_task(user_id, task_id, status="dismissed")
    store.upsert_task(
        user_id=user_id, title="Review", source_type="email", source_id="m9", priority="high"
    )
    task = store.get_task(user_id, task_id)
    assert task["status"] == "dismissed"
    assert task["priority"] == "high"  # metadata still refreshes


# --------------------------------------------------------------- api routes
def test_task_endpoints_cover_the_lifecycle(client, user_id):
    created = client.post(
        "/tasks", json={"title": "Write report", "priority": "high", "estimated_minutes": 60}
    )
    assert created.status_code == 201
    task_id = created.json()["id"]

    assert [task["id"] for task in client.get("/tasks").json()] == [task_id]

    completed = client.post(f"/tasks/{task_id}/complete").json()
    assert completed["status"] == "completed"
    assert client.get("/tasks").json() == []
    assert len(client.get("/tasks", params={"status": "completed"}).json()) == 1

    reopened = client.post(f"/tasks/{task_id}/reopen").json()
    assert reopened["status"] == "open"

    dismissed = client.post(f"/tasks/{task_id}/dismiss").json()
    assert dismissed["status"] == "dismissed"

    patched = client.patch(f"/tasks/{task_id}", json={"priority": "low"}).json()
    assert patched["priority"] == "low"


def test_invalid_task_status_is_rejected(client):
    response = client.get("/tasks", params={"status": "nonsense"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_task_source_links_back_to_the_email(client, user_id, demo_mode):
    from backend.app.services.ingestion import IngestionService

    IngestionService().index_email(
        user_id,
        {
            "provider": "google",
            "provider_message_id": "gmail-1",
            "sender": "daniel@example.com",
            "subject": "Signed form before Friday",
            "body": "Please send it.",
            "received_at": "2026-09-03T06:00:00+00:00",
        },
    )
    TaskExtractor().extract_from_summaries(user_id, SUMMARIES)
    task_id = SQLStore().list_tasks(user_id)[0]["id"]

    source = client.get(f"/tasks/{task_id}/source").json()
    assert source["provider_message_id"] == "gmail-1"
    assert source["subject"] == "Signed form before Friday"
    assert "body" not in source  # the link never re-exposes the body
