"""Conversation persistence, follow-ups, user isolation and channel independence."""

from __future__ import annotations

import pytest

from backend.app.agents.chat_workflow import ChatService
from backend.app.core.errors import NotFoundError, ValidationError
from backend.app.services.conversation_store import ConversationStore


# --------------------------------------------------------------- persistence
def test_a_turn_stores_both_messages(user_id, demo_mode):
    result = ChatService(user_id).handle_message("What meetings do I have today?")
    assert result["conversation_id"]
    assert result["answer"]

    messages = ConversationStore().list_messages(user_id, result["conversation_id"])
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "What meetings do I have today?"
    assert messages[1]["tool_trace"], "the assistant turn records the tools it used"


def test_follow_up_reuses_the_conversation_and_sees_history(user_id, demo_mode):
    service = ChatService(user_id)
    first = service.handle_message("What meetings do I have today?")
    second = ChatService(user_id).handle_message(
        "And what about tomorrow?", conversation_id=first["conversation_id"]
    )
    assert second["conversation_id"] == first["conversation_id"]

    messages = ConversationStore().list_messages(user_id, first["conversation_id"])
    assert len(messages) == 4
    assert [message["role"] for message in messages] == ["user", "assistant", "user", "assistant"]


def test_history_is_passed_to_the_model(user_id, demo_mode, monkeypatch):
    service = ChatService(user_id)
    first = service.handle_message("What meetings do I have today?")

    captured = {}
    follow_up = ChatService(user_id)
    original = follow_up.llm.generate_grounded

    def spy(**kwargs):
        captured.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(follow_up.llm, "generate_grounded", spy)
    follow_up.handle_message("And tomorrow?", conversation_id=first["conversation_id"])

    history = captured["history"]
    assert [turn["role"] for turn in history] == ["user", "assistant"]
    assert history[0]["content"] == "What meetings do I have today?"


def test_older_turns_are_summarized_once_the_thread_is_long(user_id, demo_mode, monkeypatch):
    from backend.app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "chat_summary_trigger", 6)
    monkeypatch.setattr(settings, "chat_recent_message_window", 2)

    store = ConversationStore()
    conversation_id = None
    for index in range(4):
        result = ChatService(user_id, settings=settings).handle_message(
            f"Question {index}", conversation_id=conversation_id
        )
        conversation_id = result["conversation_id"]

    conversation = store.get_conversation(user_id, conversation_id)
    assert conversation["message_count"] >= 6
    assert conversation["summary"], "older turns should be rolled into a summary"


def test_empty_message_is_rejected(user_id):
    with pytest.raises(ValidationError):
        ChatService(user_id).handle_message("   ")


def test_stateless_turn_persists_nothing(user_id, demo_mode):
    result = ChatService(user_id).handle_message("What are my tasks?", persist=False)
    assert result["conversation_id"] is None
    assert result["message_id"] is None
    assert ConversationStore().list_conversations(user_id) == []


# ---------------------------------------------------------------- isolation
def test_a_user_cannot_read_another_users_conversation(user_id, second_user_id, demo_mode):
    result = ChatService(user_id).handle_message("My private question")
    store = ConversationStore()

    assert store.get_conversation(second_user_id, result["conversation_id"]) is None
    assert store.list_messages(second_user_id, result["conversation_id"]) == []
    with pytest.raises(NotFoundError):
        store.require_conversation(second_user_id, result["conversation_id"])


def test_conversation_lists_are_user_scoped(user_id, second_user_id, demo_mode):
    ChatService(user_id).handle_message("mine")
    ChatService(second_user_id).handle_message("theirs")
    store = ConversationStore()
    assert len(store.list_conversations(user_id)) == 1
    assert len(store.list_conversations(second_user_id)) == 1
    assert (
        store.list_conversations(user_id)[0]["id"]
        != store.list_conversations(second_user_id)[0]["id"]
    )


def test_retrieval_cannot_cross_users(user_id, second_user_id):
    from backend.app.services.ingestion import IngestionService
    from backend.app.services.vector_store import VectorStore

    IngestionService().index_email(
        second_user_id,
        {
            "provider": "google",
            "provider_message_id": "secret-1",
            "sender": "hr@example.com",
            "subject": "Confidential salary review",
            "body": "The confidential salary figure is here.",
        },
    )

    mine = VectorStore().search("confidential salary", user_id=user_id, top_k=10)
    theirs = VectorStore().search("confidential salary", user_id=second_user_id, top_k=10)
    assert mine == []
    assert theirs and "salary" in theirs[0]["text"].lower()


# ----------------------------------------------------------------- routing
def test_chat_selects_calendar_tools_for_a_calendar_question(user_id, demo_mode):
    result = ChatService(user_id).handle_message("What meetings do I have today?")
    assert any(tool.startswith("calendar.") for tool in result["tools_used"])
    assert not any(tool.startswith("gmail.") for tool in result["tools_used"])
    assert result["intent"] == "calendar_question"


def test_chat_selects_gmail_for_a_person_question(user_id, demo_mode):
    result = ChatService(user_id).handle_message("Did I receive anything important from Daniel?")
    assert any(tool.startswith("gmail.") for tool in result["tools_used"])


def test_chat_returns_sources_and_a_privacy_report(user_id, demo_mode):
    result = ChatService(user_id).handle_message("What should I focus on today?")
    assert result["sources"]
    assert result["privacy_report"]["limits"]["max_email_chars"] > 0
    assert result["data_mode"] == "demo"
    assert result["llm_mode"] in {"demo", "demo_fallback", "openai"}


def test_chat_surfaces_tool_failures_rather_than_inventing_data(user_id, google_mode):
    result = ChatService(user_id).handle_message("What meetings do I have today?")
    assert result["errors"]
    assert result["errors"][0]["code"] == "google_not_connected"
    assert "unavailable" in result["answer"].lower() or "⚠️" in result["answer"]


def test_hebrew_question_is_handled(user_id, demo_mode):
    result = ChatService(user_id).handle_message("מה המשימות הפתוחות שלי?")
    assert result["answer"]
    assert "tasks.get_open_tasks" in result["tools_used"]


# --------------------------------------------------------------- API layer
def test_chat_endpoint_round_trip(client, demo_mode):
    first = client.post("/chat", json={"message": "What meetings do I have today?"})
    assert first.status_code == 200
    body = first.json()
    assert body["answer"]
    assert body["conversation_id"]

    second = client.post(
        "/chat", json={"message": "And tomorrow?", "conversation_id": body["conversation_id"]}
    )
    assert second.json()["conversation_id"] == body["conversation_id"]

    messages = client.get(f"/conversations/{body['conversation_id']}/messages").json()
    assert len(messages) == 4


def test_chat_endpoint_rejects_an_empty_message(client):
    assert client.post("/chat", json={"message": ""}).status_code == 422


def test_chat_endpoint_rejects_an_unknown_channel(client):
    response = client.post("/chat", json={"message": "hi", "channel": "whatsapp"})
    assert response.status_code == 422  # no WhatsApp channel exists


def test_unknown_conversation_returns_404(client):
    assert client.get("/conversations/does-not-exist/messages").status_code == 404


def test_chat_tools_endpoint_lists_only_read_only_tools(client):
    body = client.get("/chat/tools").json()
    assert body["allowlist"]
    assert all(tool["read_only"] for tool in body["allowlist"])
