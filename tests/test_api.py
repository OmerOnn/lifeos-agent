"""API contracts: schemas, errors, hardening, proposals and data deletion."""

from __future__ import annotations

from backend.app.models.schemas import DailyBrief
from backend.app.services.proposals import ProposalService
from backend.app.services.sql_store import SQLStore


# ------------------------------------------------------------------- health
def test_health_reports_modes_and_schema_version(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["data_mode"] == "demo"
    assert body["tool_mode"] == "internal"
    assert body["schema_version"] == body["schema_latest"]


def test_status_exposes_no_secrets(client):
    body = client.get("/status").json()
    serialised = str(body)
    assert "ya29." not in serialised and "1//" not in serialised
    assert body["privacy"]["token_encryption_configured"] is True
    assert body["google"]["connected"] is False


def test_tools_endpoint_labels_the_execution_mode_honestly(client):
    body = client.get("/tools").json()
    assert "NOT the MCP protocol" in body["note"]
    names = {tool["name"] for tool in body["tools"]}
    assert {
        "gmail.search_emails",
        "calendar.get_today_events",
        "tasks.get_open_tasks",
        "documents.search_documents",
    } <= names


# -------------------------------------------------------------- brief schema
def test_brief_response_includes_the_privacy_report(client, demo_mode):
    body = client.post("/brief").json()
    assert "privacy_report" in body, "privacy_report must not be stripped by FastAPI"
    assert body["privacy_report"]["limits"]["max_email_chars"] > 0
    assert body["privacy_report"]["planner_use_summaries_only"] is True


def test_brief_matches_its_declared_schema(client, demo_mode):
    body = client.post("/brief").json()
    model = DailyBrief.model_validate(body)
    assert model.headline
    assert model.data_mode == "demo"
    assert model.agent_trace
    assert set(DailyBrief.model_fields) <= set(body)


def test_agentic_alias_still_works(client, demo_mode):
    assert client.post("/brief/agentic").status_code == 200


def test_latest_brief_is_stored_and_retrievable(client, demo_mode):
    generated = client.post("/brief").json()
    latest = client.get("/brief/latest").json()
    assert latest["id"] == generated["id"]
    assert latest["headline"] == generated["headline"]
    assert "privacy_report" in latest

    history = client.get("/brief/history").json()
    assert history and history[0]["trigger"] == "manual"


def test_latest_brief_404s_before_any_brief_exists(client):
    response = client.get("/brief/latest")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# -------------------------------------------------------------- error shape
def test_errors_use_the_structured_envelope(client):
    body = client.get("/brief/latest").json()
    assert set(body["error"]) == {"code", "message", "details"}


def test_validation_errors_do_not_leak_internals(client):
    body = client.post("/chat", json={}).json()
    assert body["error"]["code"] == "validation_error"
    assert "Traceback" not in str(body)


# --------------------------------------------------------------- hardening
def test_cors_is_not_a_wildcard(client, settings):
    assert "*" not in settings.cors_origin_list
    response = client.get("/health", headers={"Origin": "https://evil.example"})
    assert response.headers.get("access-control-allow-origin") != "https://evil.example"


def test_upload_rejects_unsupported_types(client):
    response = client.post(
        "/upload/document", files={"file": ("payload.exe", b"MZ\x00", "application/octet-stream")}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_upload_rejects_oversized_files(client, settings, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_bytes", 32)
    response = client.post(
        "/upload/document", files={"file": ("big.txt", b"x" * 200, "text/plain")}
    )
    assert response.status_code == 422
    assert "larger than" in response.json()["error"]["message"]


def test_upload_strips_path_traversal_from_the_filename(client):
    body = client.post(
        "/upload/document", files={"file": ("../../etc/passwd.txt", b"hello", "text/plain")}
    ).json()
    assert body["file_name"] == "passwd.txt"


def test_accepted_upload_is_indexed(client, user_id):
    body = client.post(
        "/upload/document", files={"file": ("note.txt", b"meeting notes", "text/plain")}
    ).json()
    assert body["chunks"] >= 1
    assert body["indexed"] is True
    assert SQLStore().list_documents(user_id)


def test_sample_ingestion_is_blocked_in_google_mode(client, google_mode):
    response = client.post("/ingest/sample")
    assert response.status_code == 422
    assert "demo mode" in response.json()["error"]["message"]


# --------------------------------------------------------------- proposals
def test_approving_an_internal_action_executes_it(client, user_id):
    created = client.post(
        "/proposals",
        json={
            "action_type": "create_task",
            "payload": {"title": "Pay the electricity bill", "priority": "high"},
            "explanation": "Detected from an invoice email.",
        },
    )
    assert created.status_code == 201
    proposal = created.json()
    assert proposal["status"] == "pending"

    approved = client.post(f"/proposals/{proposal['id']}/approve").json()
    assert approved["status"] == "executed"
    assert approved["result"]["executed"] is True
    assert [task["title"] for task in SQLStore().list_tasks(user_id)] == [
        "Pay the electricity bill"
    ]


def test_rejecting_a_proposal_does_not_execute_it(client, user_id):
    proposal = client.post(
        "/proposals", json={"action_type": "create_task", "payload": {"title": "Never happens"}}
    ).json()
    rejected = client.post(
        f"/proposals/{proposal['id']}/reject", json={"note": "not needed"}
    ).json()
    assert rejected["status"] == "rejected"
    assert SQLStore().list_tasks(user_id) == []


def test_email_actions_are_never_executed(client, user_id):
    proposal = client.post(
        "/proposals",
        json={
            "action_type": "prepare_email_draft",
            "payload": {"to": "daniel@example.com", "subject": "Re: form", "body": "On it."},
            "explanation": "Daniel asked for the form.",
        },
    ).json()
    approved = client.post(f"/proposals/{proposal['id']}/approve").json()

    assert approved["status"] == "approved"  # approved, but NOT executed
    assert approved["result"]["executed"] is False
    assert (
        "read-only" in approved["result"]["reason"] or "write scope" in approved["result"]["reason"]
    )
    # The draft is stored locally and clearly marked as not sent.
    drafts = SQLStore().list_draft_replies(user_id)
    assert len(drafts) == 1
    assert "NOT sent" in approved["result"]["note"]


def test_calendar_actions_are_never_executed(client):
    proposal = client.post(
        "/proposals",
        json={
            "action_type": "suggest_calendar_event",
            "payload": {"title": "Focus block", "start": "2026-09-03T10:00:00+03:00"},
        },
    ).json()
    approved = client.post(f"/proposals/{proposal['id']}/approve").json()
    assert approved["status"] == "approved"
    assert approved["result"]["executed"] is False


def test_proposal_types_document_the_read_only_boundary(client):
    body = client.get("/proposals/types").json()
    assert set(body["executable_on_approval"]) == {"create_task", "update_task_status"}
    assert set(body["blocked_by_read_only_scopes"]) == {
        "prepare_email_draft",
        "suggest_calendar_event",
    }


def test_proposals_are_deduplicated(user_id):
    service = ProposalService()
    payload = {"title": "Pay bill", "source_id": "gmail-1"}
    first, created_first = service.propose(
        user_id=user_id, action_type="create_task", payload=payload
    )
    second, created_second = service.propose(
        user_id=user_id, action_type="create_task", payload=payload
    )
    assert created_first is True and created_second is False
    assert first["id"] == second["id"]


def test_proposals_are_user_scoped(client, user_id, second_user_id):
    proposal = client.post(
        "/proposals", json={"action_type": "create_task", "payload": {"title": "mine"}}
    ).json()
    assert ProposalService().list_proposals(second_user_id) == []
    import pytest

    from backend.app.core.errors import NotFoundError

    with pytest.raises(NotFoundError):
        ProposalService().get(second_user_id, proposal["id"])


def test_unknown_action_type_is_rejected(client):
    response = client.post("/proposals", json={"action_type": "delete_all_email", "payload": {}})
    assert response.status_code == 422


# ---------------------------------------------------------------- deletion
def test_data_deletion_requires_confirmation(client):
    assert client.delete("/me/data").status_code == 422


def test_data_deletion_removes_everything_for_the_user(client, user_id, demo_mode):
    client.post("/sync/today")
    client.post("/brief")
    client.post("/chat", json={"message": "hello"})

    body = client.delete("/me/data", params={"confirm": True}).json()
    assert body["deleted"]["emails"] > 0
    assert body["vector_chunks_removed"] is True

    assert SQLStore().list_tasks(user_id, status=None) == []
    assert SQLStore().latest_brief(user_id) is None
    from backend.app.services.vector_store import VectorStore

    assert VectorStore().count(user_id) == 0


def test_privacy_disclosure_is_honest_about_limits(client):
    body = client.get("/privacy").json()
    assert body["sent_to_google"]["writes"] == "none - LifeOS cannot send mail or modify a calendar"
    assert any("not a security guarantee" in item for item in body["limitations"])
    assert "raw email bodies" in body["sent_to_openai"]["never"]


# ------------------------------------------------------------------- legacy
def test_ask_endpoint_applies_privacy_and_returns_sources(client, demo_mode):
    client.post("/sync/today")
    body = client.post("/ask", json={"question": "What do I need to send Daniel?"}).json()
    assert body["answer"]
    assert body["privacy_report"], "/ask must report its privacy handling too"
    assert isinstance(body["sources"], list)
    assert body["data_mode"] == "demo"
