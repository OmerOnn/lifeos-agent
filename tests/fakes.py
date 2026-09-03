"""Fake Google API services and message builders. No network, ever."""

from __future__ import annotations


class FakeExecutable:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class FakeGmailMessages:
    def __init__(self, messages, page_map=None):
        self.messages = messages
        self.page_map = page_map or {}
        self.list_calls = []
        self.get_calls = []

    def list(self, userId=None, q=None, maxResults=None, pageToken=None):
        self.list_calls.append({"q": q, "maxResults": maxResults, "pageToken": pageToken})
        if pageToken and pageToken in self.page_map:
            return FakeExecutable(self.page_map[pageToken])
        stubs = [
            {"id": message["id"], "threadId": message.get("threadId")} for message in self.messages
        ]
        return FakeExecutable({"messages": stubs[: maxResults or len(stubs)]})

    def get(self, userId=None, id=None, format=None):
        self.get_calls.append({"id": id, "format": format})
        for message in self.messages:
            if message["id"] == id:
                return FakeExecutable(message)
        raise AssertionError(f"unexpected message id {id}")


class FakeGmailUsers:
    def __init__(self, messages_api):
        self._messages = messages_api

    def messages(self):
        return self._messages

    def getProfile(self, userId=None):
        return FakeExecutable(
            {"emailAddress": "user@example.com", "messagesTotal": 3, "threadsTotal": 2}
        )


class FakeGmailService:
    def __init__(self, messages, page_map=None):
        self.messages_api = FakeGmailMessages(messages, page_map)
        self._users = FakeGmailUsers(self.messages_api)

    def users(self):
        return self._users


class FakeCalendarEvents:
    def __init__(self, events):
        self.events = events
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        return FakeExecutable({"items": self.events})


class FakeCalendarService:
    def __init__(self, events):
        self.events_api = FakeCalendarEvents(events)

    def events(self):
        return self.events_api

    def calendarList(self):
        class _List:
            def list(self_inner):
                return FakeExecutable(
                    {
                        "items": [
                            {
                                "id": "primary",
                                "summary": "Primary",
                                "primary": True,
                                "timeZone": "Asia/Jerusalem",
                            }
                        ]
                    }
                )

        return _List()


def gmail_message(
    message_id: str,
    subject: str,
    sender: str,
    body_text: str = "",
    body_html: str = "",
    internal_date_ms: int = 1_756_000_000_000,
    labels=None,
    attachments=None,
    thread_id=None,
):
    """Build a Gmail API `messages.get(format='full')` payload."""
    import base64

    def b64(text: str) -> str:
        return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")

    parts = []
    if body_text:
        parts.append(
            {
                "mimeType": "text/plain",
                "filename": "",
                "body": {"data": b64(body_text)},
                "headers": [{"name": "Content-Type", "value": "text/plain; charset=UTF-8"}],
            }
        )
    if body_html:
        parts.append(
            {
                "mimeType": "text/html",
                "filename": "",
                "body": {"data": b64(body_html)},
                "headers": [{"name": "Content-Type", "value": "text/html; charset=UTF-8"}],
            }
        )
    for attachment in attachments or []:
        parts.append(
            {
                "mimeType": attachment.get("mime_type", "application/pdf"),
                "filename": attachment["filename"],
                "body": {
                    "attachmentId": attachment.get("attachment_id", "att-1"),
                    "size": attachment.get("size_bytes", 1024),
                },
            }
        )
    payload = {
        "mimeType": (
            "multipart/alternative"
            if len(parts) > 1
            else (parts[0]["mimeType"] if parts else "text/plain")
        ),
        "headers": [
            {"name": "From", "value": sender},
            {"name": "To", "value": "me@example.com"},
            {"name": "Subject", "value": subject},
            {"name": "Date", "value": "Wed, 03 Sep 2025 09:00:00 +0300"},
        ],
        "parts": parts,
    }
    if len(parts) == 1 and not (attachments or []):
        # Gmail returns a flat payload (no `parts`) for a simple single-part message.
        payload = {
            "mimeType": parts[0]["mimeType"],
            "headers": payload["headers"],
            "body": parts[0]["body"],
        }
    return {
        "id": message_id,
        "threadId": thread_id or f"thread-{message_id}",
        "labelIds": labels if labels is not None else ["INBOX", "UNREAD"],
        "snippet": (body_text or body_html)[:80],
        "internalDate": str(internal_date_ms),
        "payload": payload,
    }
