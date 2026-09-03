"""Google OAuth 2.0 authorization-code flow with PKCE.

LifeOS never sees the user's Google password: the browser authenticates at
accounts.google.com and we only ever handle the resulting authorization code.

Scopes are read-only on purpose (see SCOPES). Adding a write scope is a
deliberate, documented change - not something an agent can do at runtime.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests

from backend.app.core.config import Settings, get_settings
from backend.app.core.errors import GoogleAPIError, GoogleNotConfiguredError
from backend.app.core.logging import get_logger

logger = get_logger(__name__)

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
USERINFO_ENDPOINT = "https://www.googleapis.com/oauth2/v3/userinfo"

SCOPES: List[str] = [
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
]

HTTP_TIMEOUT = 20


def _require_config(settings: Settings) -> None:
    if not settings.google_oauth_configured:
        raise GoogleNotConfiguredError(
            "Google OAuth is not configured. Set GOOGLE_CLIENT_ID and "
            "GOOGLE_CLIENT_SECRET in .env, then restart the backend."
        )


def generate_pkce_pair() -> Dict[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return {"code_verifier": verifier, "code_challenge": challenge}


def build_authorization_url(
    *, state: str, code_challenge: str, login_hint: Optional[str] = None
) -> str:
    settings = get_settings()
    _require_config(settings)
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        # offline + consent is what makes Google return a refresh token.
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_ENDPOINT}?{urlencode(params)}"


def _post_token(payload: Dict[str, str]) -> Dict[str, Any]:
    try:
        response = requests.post(TOKEN_ENDPOINT, data=payload, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        raise GoogleAPIError(
            f"Could not reach Google's token endpoint: {exc.__class__.__name__}"
        ) from exc
    if response.status_code >= 400:
        detail: Dict[str, Any]
        try:
            detail = response.json()
        except ValueError:
            detail = {"error": "invalid_response"}
        # Never log or echo the response body verbatim - it can carry tokens.
        raise GoogleAPIError(
            "Google rejected the token request.",
            details={
                "google_error": str(detail.get("error", "unknown"))[:120],
                "status": response.status_code,
            },
        )
    return response.json()


def exchange_code_for_tokens(*, code: str, code_verifier: str) -> Dict[str, Any]:
    settings = get_settings()
    _require_config(settings)
    data = _post_token(
        {
            "code": code,
            "client_id": settings.google_client_id or "",
            "client_secret": settings.google_client_secret or "",
            "redirect_uri": settings.google_redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        }
    )
    logger.info(
        "google token exchange succeeded", extra={"has_refresh": bool(data.get("refresh_token"))}
    )
    return data


def refresh_access_token(refresh_token: str) -> Dict[str, Any]:
    settings = get_settings()
    _require_config(settings)
    return _post_token(
        {
            "refresh_token": refresh_token,
            "client_id": settings.google_client_id or "",
            "client_secret": settings.google_client_secret or "",
            "grant_type": "refresh_token",
        }
    )


def revoke_token(token: str) -> bool:
    """Best effort. Local deletion happens regardless of the outcome."""
    try:
        response = requests.post(
            REVOKE_ENDPOINT,
            data={"token": token},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=HTTP_TIMEOUT,
        )
        return response.status_code < 400
    except requests.RequestException:
        return False


def fetch_userinfo(access_token: str) -> Dict[str, Any]:
    try:
        response = requests.get(
            USERINFO_ENDPOINT,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=HTTP_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GoogleAPIError(f"Could not reach Google userinfo: {exc.__class__.__name__}") from exc
    if response.status_code >= 400:
        raise GoogleAPIError(
            "Google userinfo request failed.", details={"status": response.status_code}
        )
    return response.json()


def verify_id_token(id_token_value: str) -> Optional[Dict[str, Any]]:
    """Verify the ID token signature/audience with google-auth.

    Returns None when verification is not possible (offline, clock skew,
    library missing) so the caller can fall back to the userinfo endpoint.
    """
    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token

        settings = get_settings()
        return google_id_token.verify_oauth2_token(
            id_token_value, google_requests.Request(), settings.google_client_id
        )
    except Exception as exc:
        logger.warning(
            "id_token verification unavailable", extra={"reason": exc.__class__.__name__}
        )
        return None


def resolve_identity(tokens: Dict[str, Any]) -> Dict[str, Any]:
    """Best available identity for the freshly issued tokens."""
    claims = verify_id_token(tokens["id_token"]) if tokens.get("id_token") else None
    if not claims and tokens.get("access_token"):
        claims = fetch_userinfo(tokens["access_token"])
    claims = claims or {}
    if not claims.get("sub"):
        raise GoogleAPIError("Google did not return an account identifier (sub).")
    return {
        "sub": str(claims["sub"]),
        "email": claims.get("email"),
        "name": claims.get("name") or claims.get("given_name"),
        "picture": claims.get("picture"),
    }


def expiry_from_response(tokens: Dict[str, Any]) -> str:
    seconds = int(tokens.get("expires_in") or 3600)
    # 60s safety margin so a token never expires mid-request.
    return (datetime.now(timezone.utc) + timedelta(seconds=max(seconds - 60, 60))).isoformat()
