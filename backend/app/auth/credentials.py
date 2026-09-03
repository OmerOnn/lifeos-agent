"""Lifecycle of a connected Google account: status, refresh, disconnect.

The rest of the app asks this module for a *usable access token*. It either
returns one or raises a typed error - it never returns "no token, use demo
data instead".
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from backend.app.auth import google_oauth
from backend.app.core.crypto import get_token_cipher, token_encryption_available
from backend.app.core.errors import (
    ConfigurationError,
    GoogleAPIError,
    GoogleNotConnectedError,
    GoogleReauthRequiredError,
)
from backend.app.core.logging import get_logger
from backend.app.services.user_store import UserStore

logger = get_logger(__name__)

REFRESH_MARGIN = timedelta(seconds=120)


class GoogleCredentialManager:
    def __init__(self, users: Optional[UserStore] = None):
        self.users = users or UserStore()

    # ------------------------------------------------------------------ status
    def status(self, user_id: str) -> Dict[str, Any]:
        """Safe-to-serialise connection status. Contains no token material."""
        from backend.app.core.config import get_settings

        settings = get_settings()
        row = self.users.get_google_credentials_row(user_id)
        base: Dict[str, Any] = {
            "connected": False,
            "status": "disconnected",
            "google_email": None,
            "scopes": [],
            "connected_at": None,
            "last_refresh_at": None,
            "access_token_expires_at": None,
            "needs_reauth": False,
            "oauth_configured": settings.google_oauth_configured,
            "encryption_configured": token_encryption_available(),
            "data_mode": settings.data_mode,
            "message": "No Google account is connected.",
        }
        if not settings.google_oauth_configured:
            base["message"] = (
                "Google OAuth is not configured. Set GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET."
            )
            return base
        if not row:
            base["message"] = "Not connected yet. Start at GET /auth/google/start."
            return base

        needs_reauth = row["status"] == "reauth_required" or not row["encrypted_refresh_token"]
        base.update(
            {
                "connected": not needs_reauth,
                "status": row["status"],
                "google_email": row["google_email"],
                "scopes": (row["scopes"] or "").split() if row["scopes"] else [],
                "connected_at": row["connected_at"],
                "last_refresh_at": row["last_refresh_at"],
                "access_token_expires_at": row["access_token_expires_at"],
                "needs_reauth": needs_reauth,
                "message": (
                    "Google access was revoked or expired. Reconnect at GET /auth/google/start."
                    if needs_reauth
                    else "Google account connected (Gmail + Calendar, read-only)."
                ),
            }
        )
        return base

    def is_connected(self, user_id: str) -> bool:
        return bool(self.status(user_id)["connected"])

    # ------------------------------------------------------------ access token
    def get_access_token(self, user_id: str) -> str:
        """Return a valid access token, refreshing it when needed.

        Raises GoogleNotConnectedError / GoogleReauthRequiredError instead of
        degrading to demo data.
        """
        if not token_encryption_available():
            raise ConfigurationError(
                "TOKEN_ENCRYPTION_KEY is not set, so stored Google credentials cannot be read."
            )
        row = self.users.get_google_credentials_row(user_id)
        if not row:
            raise GoogleNotConnectedError(
                "No Google account is connected. Visit /auth/google/start to connect."
            )
        if row["status"] == "reauth_required":
            raise GoogleReauthRequiredError(
                "Google access needs to be re-authorized. Visit /auth/google/start.",
                details={"reason": row["last_error"] or "revoked_or_expired"},
            )

        cipher = get_token_cipher()
        access_token = cipher.decrypt(row["encrypted_access_token"])
        expires_at = _parse_iso(row["access_token_expires_at"])
        if access_token and expires_at and expires_at - REFRESH_MARGIN > datetime.now(timezone.utc):
            return access_token
        return self._refresh(user_id, row)

    def _refresh(self, user_id: str, row: Dict[str, Any]) -> str:
        cipher = get_token_cipher()
        refresh_token = cipher.decrypt(row["encrypted_refresh_token"])
        if not refresh_token:
            self.users.mark_google_reauth_required(user_id, "missing_refresh_token")
            raise GoogleReauthRequiredError(
                "No refresh token is stored for this account. Reconnect Google at /auth/google/start."
            )
        try:
            tokens = google_oauth.refresh_access_token(refresh_token)
        except GoogleAPIError as exc:
            google_error = str(exc.details.get("google_error", ""))
            if google_error in {"invalid_grant", "unauthorized_client", "invalid_client"}:
                self.users.mark_google_reauth_required(user_id, google_error)
                raise GoogleReauthRequiredError(
                    "Google refused the stored refresh token (it was revoked, expired, or the "
                    "consent screen is in Testing mode where refresh tokens last 7 days). "
                    "Reconnect at /auth/google/start.",
                    details={"google_error": google_error},
                ) from exc
            raise

        access_token = tokens.get("access_token")
        if not access_token:
            self.users.mark_google_reauth_required(user_id, "no_access_token_in_refresh")
            raise GoogleReauthRequiredError("Google did not return an access token on refresh.")

        self.users.update_google_access_token(
            user_id=user_id,
            access_token=access_token,
            access_token_expires_at=google_oauth.expiry_from_response(tokens),
        )
        logger.info("google access token refreshed", extra={"user_id": user_id})
        return access_token

    # ------------------------------------------------------------- disconnect
    def disconnect(self, user_id: str) -> Dict[str, Any]:
        """Revoke at Google (best effort) and delete the local credentials."""
        row = self.users.get_google_credentials_row(user_id)
        revoked = False
        if row and token_encryption_available():
            try:
                cipher = get_token_cipher()
                token = cipher.decrypt(row["encrypted_refresh_token"]) or cipher.decrypt(
                    row["encrypted_access_token"]
                )
                if token:
                    revoked = google_oauth.revoke_token(token)
            except ConfigurationError:
                revoked = False
        deleted = self.users.delete_google_credentials(user_id)
        logger.info("google disconnected", extra={"user_id": user_id, "revoked": revoked})
        return {
            "disconnected": True,
            "credentials_deleted": deleted,
            "revoked_at_google": revoked,
            "message": (
                "Google credentials deleted locally."
                + (
                    ""
                    if revoked
                    else " Revocation at Google could not be confirmed; you can also "
                    "remove access at https://myaccount.google.com/permissions."
                )
            ),
        }


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
