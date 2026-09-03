"""Gmail MIME parsing, pagination, and read-only guarantees."""

from __future__ import annotations

import pytest

from backend.app.core.errors import (
    GoogleAPIError,
    GoogleNotConnectedError,
    GoogleReauthRequiredError,
)
from backend.app.providers.gmail_client import GmailClient
from backend.app.providers.mime import html_to_text, parse_gmail_message, walk_parts
from tests.fakes import FakeExecutable, FakeGmailService, gmail_message


def _client(user_id, service):
    """Inject the fake service directly: no credentials, no network."""
    return GmailClient(user_id, service=service)


# ------------------------------------------------------------------ parsing
def test_plain_text_body_is_extracted():
    message = gmail_message(
        "m1",
        "Signed form",
        "Daniel <daniel@example.com>",
        body_text="Please send the signed form before Friday.",
    )
    parsed = parse_gmail_message(message)
    assert parsed["provider_message_id"] == "m1"
    assert parsed["provider_thread_id"] == "thread-m1"
    assert parsed["sender"] == "Daniel <daniel@example.com>"
    assert parsed["recipients"] == "me@example.com"
    assert parsed["subject"] == "Signed form"
    assert "signed form before Friday" in parsed["body"]
    assert parsed["is_unread"] is True
    assert parsed["provider"] == "google"


def test_plain_text_is_preferred_over_html():
    message = gmail_message(
        "m2",
        "Both",
        "a@example.com",
        body_text="PLAIN VERSION",
        body_html="<html><body><p>HTML VERSION</p></body></html>",
    )
    parsed = parse_gmail_message(message)
    assert "PLAIN VERSION" in parsed["body"]
    assert "HTML VERSION" not in parsed["body"]


def test_html_only_message_is_converted_to_clean_text():
    html = (
        "<html><head><style>p{color:red}</style><title>x</title></head>"
        "<body><p>Hello&nbsp;Omer</p><script>alert(1)</script>"
        "<div>Pay the <b>invoice</b> &amp; reply.</div></body></html>"
    )
    parsed = parse_gmail_message(gmail_message("m3", "HTML", "b@example.com", body_html=html))
    body = parsed["body"]
    assert "Hello Omer" in body
    assert "Pay the invoice & reply." in body
    assert "alert(1)" not in body  # script stripped
    assert "color:red" not in body  # style stripped
    assert "<" not in body


def test_nested_multipart_is_walked():
    leaf = gmail_message("x", "s", "a@b.c", body_text="deep text")["payload"]
    payload = {
        "mimeType": "multipart/mixed",
        "headers": [],
        "parts": [{"mimeType": "multipart/alternative", "headers": [], "parts": [leaf]}],
    }
    plain, _html, attachments = walk_parts(payload)
    assert "deep text" in plain
    assert attachments == []


def test_attachments_are_metadata_only_and_never_downloaded():
    message = gmail_message(
        "m4",
        "Invoice",
        "billing@example.com",
        body_text="See attached.",
        attachments=[
            {
                "filename": "invoice.pdf",
                "mime_type": "application/pdf",
                "size_bytes": 84213,
                "attachment_id": "ANGjdJ_xyz",
            }
        ],
    )
    parsed = parse_gmail_message(message)
    assert parsed["has_attachments"] is True
    assert len(parsed["attachments"]) == 1
    attachment = parsed["attachments"][0]
    assert attachment == {
        "filename": "invoice.pdf",
        "mime_type": "application/pdf",
        "size_bytes": 84213,
        "attachment_id": "ANGjdJ_xyz",
        "downloaded": False,
    }
    # The attachment body is a reference; nothing of its content is in the message body.
    assert "invoice.pdf" not in parsed["body"]


def test_attached_text_file_is_not_used_as_the_body():
    message = gmail_message(
        "m5",
        "With text attachment",
        "a@example.com",
        body_text="Real body.",
        attachments=[
            {
                "filename": "notes.txt",
                "mime_type": "text/plain",
                "size_bytes": 10,
                "attachment_id": "att-2",
            }
        ],
    )
    parsed = parse_gmail_message(message)
    assert parsed["body"].strip() == "Real body."
    assert parsed["attachments"][0]["filename"] == "notes.txt"


def test_internal_date_becomes_utc_iso():
    parsed = parse_gmail_message(
        gmail_message("m6", "s", "a@b.c", body_text="x", internal_date_ms=1_756_368_000_000)
    )
    assert parsed["received_at"].startswith("2025-08-28")
    assert parsed["received_at"].endswith("+00:00")


def test_malformed_base64_yields_snippet_instead_of_crashing():
    message = gmail_message("m7", "Broken", "a@b.c", body_text="ignored")
    message["payload"]["body"] = {"data": "!!!not-base64!!!"}
    message["snippet"] = "fallback snippet"
    parsed = parse_gmail_message(message)
    assert parsed["body"] == "fallback snippet"


def test_html_to_text_handles_broken_markup():
    assert "hello" in html_to_text("<div><p>hello</div").lower()
    assert html_to_text("") == ""


# --------------------------------------------------------------- api client
def test_search_respects_the_supplied_query_and_limit(user_id):
    service = FakeGmailService(
        [
            gmail_message(
                f"m{index}", f"Subject {index}", "a@example.com", body_text=f"Body {index}"
            )
            for index in range(5)
        ]
    )
    result = _client(user_id, service).search_messages(query="from:daniel newer_than:7d", limit=3)

    assert result["count"] == 3
    assert result["query"] == "from:daniel newer_than:7d"
    # The query goes to Gmail verbatim; we do not rewrite it.
    assert service.messages_api.list_calls[0]["q"] == "from:daniel newer_than:7d"
    assert service.messages_api.list_calls[0]["maxResults"] == 3
    assert all(call["format"] == "full" for call in service.messages_api.get_calls)


def test_pagination_follows_next_page_token(user_id):
    messages = [gmail_message(f"m{i}", f"S{i}", "a@example.com", body_text="b") for i in range(4)]
    service = FakeGmailService(messages)
    first_page = {"messages": [{"id": "m0"}, {"id": "m1"}], "nextPageToken": "PAGE2"}
    second_page = {"messages": [{"id": "m2"}, {"id": "m3"}]}

    calls = {"n": 0}

    def fake_list(userId=None, q=None, maxResults=None, pageToken=None):
        calls["n"] += 1
        return FakeExecutable(second_page if pageToken == "PAGE2" else first_page)

    service.messages_api.list = fake_list
    result = _client(user_id, service).search_messages(query="x", limit=4)
    assert result["count"] == 4
    assert calls["n"] == 2


def test_unread_and_recent_helpers_build_the_right_queries(user_id):
    service = FakeGmailService([gmail_message("m1", "S", "a@example.com", body_text="b")])
    client = _client(user_id, service)
    client.get_unread_messages(limit=5)
    client.get_recent_messages(limit=5, days=2)
    queries = [call["q"] for call in service.messages_api.list_calls]
    assert "is:unread" in queries
    assert "newer_than:2d" in queries


def test_http_401_maps_to_reauth_required(user_id):
    class Resp:
        status = 401

    class Failing(FakeGmailService):
        def users(self):
            raise type("HttpError", (Exception,), {"resp": Resp()})()

    with pytest.raises(GoogleReauthRequiredError):
        _client(user_id, Failing([])).search_messages(query="x")


def test_http_403_maps_to_google_api_error(user_id):
    class Resp:
        status = 403

    class Failing(FakeGmailService):
        def users(self):
            raise type("HttpError", (Exception,), {"resp": Resp()})()

    with pytest.raises(GoogleAPIError) as excinfo:
        _client(user_id, Failing([])).search_messages(query="x")
    assert "scope" in str(excinfo.value).lower() or "not enabled" in str(excinfo.value).lower()


def test_client_without_credentials_raises_not_connected(user_id, google_mode):
    with pytest.raises(GoogleNotConnectedError):
        GmailClient(user_id).search_messages(query="x")
