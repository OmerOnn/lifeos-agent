"""Google OAuth endpoints.

Flow:
  GET  /auth/google/start      -> 307 to Google's consent screen (state + PKCE stored)
  GET  /auth/google/callback   -> validates state, exchanges the code, stores encrypted
                                  tokens, opens a LifeOS session cookie
  GET  /auth/google/status     -> connection status (never any token material)
  POST /auth/google/disconnect -> revoke at Google + delete local credentials

Tokens are never returned to the browser and never logged.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from backend.app.api.deps import current_user
from backend.app.auth import google_oauth
from backend.app.auth.credentials import GoogleCredentialManager
from backend.app.core.config import get_settings
from backend.app.core.crypto import token_encryption_available
from backend.app.core.errors import ConfigurationError, GoogleNotConfiguredError, OAuthStateError
from backend.app.core.logging import get_logger
from backend.app.core.security import read_session_token
from backend.app.models.schemas import DisconnectResponse, GoogleStatusResponse
from backend.app.services.user_store import UserStore

router = APIRouter(prefix="/auth/google", tags=["auth"])
logger = get_logger(__name__)


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        httponly=True,  # not readable from JavaScript
        secure=settings.session_cookie_secure,
        samesite="lax",
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )


@router.get("/start")
def start(request: Request, redirect_after: Optional[str] = Query(default=None, max_length=500)):
    settings = get_settings()
    if not settings.google_oauth_configured:
        raise GoogleNotConfiguredError(
            "Google OAuth is not configured. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET "
            "in .env (see README > Google Cloud setup) and restart the backend."
        )
    if not token_encryption_available():
        raise ConfigurationError(
            "TOKEN_ENCRYPTION_KEY is missing, so refresh tokens could not be stored securely. "
            'Generate one: python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"'
        )

    users = UserStore()
    users.purge_expired_oauth_states()
    # Connect onto the current identity so data synced before login stays reachable.
    existing_user = None
    token = read_session_token(request)
    if token:
        existing_user = users.resolve_session(token)
    if existing_user is None and not settings.require_auth:
        existing_user = users.ensure_local_user()

    pkce = google_oauth.generate_pkce_pair()
    state = users.create_oauth_state(
        code_verifier=pkce["code_verifier"],
        user_id=str(existing_user["id"]) if existing_user else None,
        redirect_after=redirect_after,
    )
    url = google_oauth.build_authorization_url(state=state, code_challenge=pkce["code_challenge"])
    logger.info("google oauth started")
    return RedirectResponse(url, status_code=307)


@router.get("/callback")
def callback(
    request: Request,
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
):
    settings = get_settings()
    users = UserStore()

    if error:
        # Consume the state anyway so it cannot be replayed.
        try:
            users.consume_oauth_state(state or "")
        except OAuthStateError:
            pass
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "google_oauth_denied",
                    "message": f"Google returned '{error}'. Nothing was connected.",
                    "details": {},
                }
            },
        )
    if not code:
        raise OAuthStateError("Google did not return an authorization code.")

    stored_state = users.consume_oauth_state(state or "")
    tokens = google_oauth.exchange_code_for_tokens(
        code=code, code_verifier=str(stored_state["code_verifier"])
    )
    identity = google_oauth.resolve_identity(tokens)

    user = users.upsert_google_user(
        google_sub=identity["sub"],
        email=identity.get("email"),
        display_name=identity.get("name"),
        picture_url=identity.get("picture"),
        timezone_name=settings.user_timezone,
        merge_into_user_id=stored_state.get("user_id"),
    )
    users.save_google_credentials(
        user_id=str(user["id"]),
        refresh_token=tokens.get("refresh_token"),
        access_token=tokens.get("access_token"),
        access_token_expires_at=google_oauth.expiry_from_response(tokens),
        scopes=str(tokens.get("scope") or " ".join(google_oauth.SCOPES)),
        token_uri=google_oauth.TOKEN_ENDPOINT,
        google_email=identity.get("email"),
    )
    session_token = users.create_session(str(user["id"]))
    logger.info("google connected", extra={"user_id": user["id"]})

    target = stored_state.get("redirect_after") or settings.post_login_redirect_url
    if target:
        response: Response = RedirectResponse(target, status_code=303)
    else:
        response = JSONResponse(
            content={
                "connected": True,
                "google_email": identity.get("email"),
                "message": "Google connected (Gmail + Calendar, read-only). "
                "Set LIFEOS_DATA_MODE=google and restart the backend to use real data.",
                "note": "No token was returned to this page; credentials are encrypted at rest.",
            }
        )
    _set_session_cookie(response, session_token)
    return response


@router.get("/status", response_model=GoogleStatusResponse)
def status(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    return GoogleCredentialManager().status(str(user["id"]))


@router.post("/disconnect", response_model=DisconnectResponse)
def disconnect(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    return GoogleCredentialManager().disconnect(str(user["id"]))
