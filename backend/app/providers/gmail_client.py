"""Read-only Gmail access for a connected Google account.

Guarantees:
  * Scope is gmail.readonly. Nothing here can send, modify, or delete mail.
  * Attachments are never downloaded - metadata only.
  * Failures raise typed errors. This module NEVER returns sample data.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.app.auth.credentials import GoogleCredentialManager
from backend.app.core.errors import GoogleAPIError, GoogleReauthRequiredError, LifeOSError
from backend.app.core.logging import get_logger
from backend.app.providers.mime import parse_gmail_message

logger = get_logger(__name__)

MAX_PAGE_SIZE = 100
HARD_LIMIT = 200

ACTION_QUERY = (
    "(please OR review OR send OR submit OR sign OR confirm OR pay OR deadline "
    'OR urgent OR "as soon as possible") -category:promotions -category:social'
)


def _build_service(access_token: str):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    credentials = Credentials(token=access_token)
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def _translate_http_error(exc: Exception) -> Exception:
    """Map googleapiclient errors onto LifeOS error types."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status is None:
        status = getattr(exc, "status_code", None)
    if status in (401,):
        return GoogleReauthRequiredError(
            "Gmail rejected the access token. Reconnect Google at /auth/google/start."
        )
    if status == 403:
        return GoogleAPIError(
            "Gmail refused the request (missing scope, or the Gmail API is not enabled "
            "for this Google Cloud project).",
            details={"status": 403},
        )
    if status == 429:
        return GoogleAPIError(
            "Gmail rate limit reached. Try again shortly.", details={"status": 429}
        )
    return GoogleAPIError(
        "Gmail request failed.", details={"status": status, "type": exc.__class__.__name__}
    )


class GmailClient:
    """Thin, testable wrapper. `service_factory` is swapped out in tests."""

    provider = "google"

    def __init__(
        self,
        user_id: str,
        credentials: Optional[GoogleCredentialManager] = None,
        service_factory=None,
        service=None,
    ):
        self.user_id = user_id
        self.credentials = credentials or GoogleCredentialManager()
        self._service_factory = service_factory or _build_service
        # An injected service skips credential lookup entirely (tests, adapters).
        self._service = service

    def service(self):
        if self._service is None:
            self._service = self._service_factory(self.credentials.get_access_token(self.user_id))
        return self._service

    # ------------------------------------------------------------------ search
    def search_messages(
        self, query: str = "newer_than:3d", limit: int = 20, page_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """Run a Gmail search query and return fully parsed messages.

        `query` is passed to Gmail verbatim, so the caller controls the search
        (`from:daniel`, `is:unread`, `newer_than:2d`, ...). Paginates until
        `limit` messages are collected or Gmail runs out.
        """
        limit = max(1, min(int(limit), HARD_LIMIT))
        collected: List[Dict[str, str]] = []
        next_token = page_token
        try:
            messages_api = self.service().users().messages()
            while len(collected) < limit:
                response = messages_api.list(
                    userId="me",
                    q=query or None,
                    maxResults=min(MAX_PAGE_SIZE, limit - len(collected)),
                    pageToken=next_token,
                ).execute()
                collected.extend(response.get("messages", []) or [])
                next_token = response.get("nextPageToken")
                if not next_token:
                    break

            items: List[Dict[str, Any]] = []
            for stub in collected[:limit]:
                # format="full" returns body parts but only *references* for
                # attachments, so no attachment bytes cross the wire.
                raw = messages_api.get(userId="me", id=stub["id"], format="full").execute()
                items.append(parse_gmail_message(raw))
        except LifeOSError:
            raise
        except Exception as exc:
            raise _translate_http_error(exc) from exc

        logger.info(
            "gmail search complete",
            extra={"user_id": self.user_id, "count": len(items), "has_more": bool(next_token)},
        )
        return {
            "items": items,
            "count": len(items),
            "query": query,
            "next_page_token": next_token,
            "provider": self.provider,
        }

    def get_recent_messages(self, limit: int = 20, days: int = 3) -> Dict[str, Any]:
        return self.search_messages(query=f"newer_than:{max(1, int(days))}d", limit=limit)

    def get_unread_messages(self, limit: int = 20) -> Dict[str, Any]:
        return self.search_messages(query="is:unread", limit=limit)

    def find_action_messages(self, limit: int = 20, days: int = 5) -> Dict[str, Any]:
        query = f"newer_than:{max(1, int(days))}d {ACTION_QUERY}"
        return self.search_messages(query=query, limit=limit)

    # --------------------------------------------------------------- single get
    def get_message(self, message_id: str) -> Dict[str, Any]:
        try:
            raw = (
                self.service()
                .users()
                .messages()
                .get(userId="me", id=message_id, format="full")
                .execute()
            )
        except LifeOSError:
            raise
        except Exception as exc:
            raise _translate_http_error(exc) from exc
        return parse_gmail_message(raw)

    def get_profile(self) -> Dict[str, Any]:
        try:
            profile = self.service().users().getProfile(userId="me").execute()
        except LifeOSError:
            raise
        except Exception as exc:
            raise _translate_http_error(exc) from exc
        return {
            "email_address": profile.get("emailAddress"),
            "messages_total": profile.get("messagesTotal"),
            "threads_total": profile.get("threadsTotal"),
        }
