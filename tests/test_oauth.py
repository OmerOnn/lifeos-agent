"""OAuth state validation, token encryption, and automatic refresh."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.app.auth import google_oauth
from backend.app.auth.credentials import GoogleCredentialManager
from backend.app.core.crypto import get_token_cipher
from backend.app.core.errors import (
    GoogleAPIError,
    GoogleNotConnectedError,
    GoogleReauthRequiredError,
    OAuthStateError,
)
from backend.app.services.user_store import UserStore


# ------------------------------------------------------------------ pkce/url
def test_pkce_pair_is_valid_s256():
    import base64
    import hashlib

    pair = google_oauth.generate_pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(pair["code_verifier"].encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    assert pair["code_challenge"] == expected
    assert 43 <= len(pair["code_verifier"]) <= 128


def test_authorization_url_requests_offline_access_and_readonly_scopes():
    url = google_oauth.build_authorization_url(state="abc", code_challenge="xyz")
    assert "access_type=offline" in url
    assert "prompt=consent" in url  # needed for a refresh token
    assert "code_challenge_method=S256" in url
    assert "gmail.readonly" in url
    assert "calendar.readonly" in url
    # No write scopes may ever be requested.
    assert "gmail.send" not in url and "calendar.events" not in url


# ------------------------------------------------------------------- state
def test_oauth_state_is_single_use():
    store = UserStore()
    state = store.create_oauth_state(code_verifier="verifier", user_id=None)
    consumed = store.consume_oauth_state(state)
    assert consumed["code_verifier"] == "verifier"
    with pytest.raises(OAuthStateError):
        store.consume_oauth_state(state)


def test_unknown_or_missing_state_is_rejected():
    store = UserStore()
    with pytest.raises(OAuthStateError):
        store.consume_oauth_state("never-issued")
    with pytest.raises(OAuthStateError):
        store.consume_oauth_state("")


def test_expired_state_is_rejected(monkeypatch):
    from backend.app.core.config import get_settings
    from backend.app.core.database import get_connection

    store = UserStore()
    state = store.create_oauth_state(code_verifier="verifier", user_id=None)
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    with get_connection() as conn:
        conn.execute("UPDATE oauth_states SET expires_at = ? WHERE state = ?", (past, state))
    with pytest.raises(OAuthStateError):
        store.consume_oauth_state(state)
    assert get_settings().google_oauth_state_ttl_seconds > 0


def test_callback_rejects_forged_state(client):
    response = client.get("/auth/google/callback", params={"code": "4/fake", "state": "forged"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "oauth_state_invalid"


# -------------------------------------------------------------- encryption
def test_tokens_are_encrypted_at_rest(user_id):
    store = UserStore()
    store.save_google_credentials(
        user_id=user_id,
        refresh_token="1//super-secret-refresh",
        access_token="ya29.super-secret-access",
        access_token_expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        scopes="openid email",
        token_uri=google_oauth.TOKEN_ENDPOINT,
        google_email="user@example.com",
    )
    row = store.get_google_credentials_row(user_id)
    assert "super-secret-refresh" not in row["encrypted_refresh_token"]
    assert "super-secret-access" not in row["encrypted_access_token"]
    cipher = get_token_cipher()
    assert cipher.decrypt(row["encrypted_refresh_token"]) == "1//super-secret-refresh"
    assert cipher.decrypt(row["encrypted_access_token"]) == "ya29.super-secret-access"


def test_status_never_exposes_tokens(connected_google):
    status = GoogleCredentialManager().status(connected_google)
    serialised = str(status)
    assert "ya29." not in serialised and "1//" not in serialised
    assert status["connected"] is True
    assert status["google_email"] == "user@example.com"


def test_missing_refresh_token_keeps_the_previous_one(user_id):
    store = UserStore()
    now = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    store.save_google_credentials(
        user_id=user_id,
        refresh_token="1//first",
        access_token="ya29.a",
        access_token_expires_at=now,
        scopes="openid",
        token_uri="t",
        google_email="a@b.c",
    )
    # Google only returns refresh_token on the first consent.
    store.save_google_credentials(
        user_id=user_id,
        refresh_token=None,
        access_token="ya29.b",
        access_token_expires_at=now,
        scopes="openid",
        token_uri="t",
        google_email="a@b.c",
    )
    row = store.get_google_credentials_row(user_id)
    assert get_token_cipher().decrypt(row["encrypted_refresh_token"]) == "1//first"


# ------------------------------------------------------------------ refresh
def test_expired_access_token_is_refreshed_automatically(user_id, monkeypatch):
    store = UserStore()
    store.save_google_credentials(
        user_id=user_id,
        refresh_token="1//refresh",
        access_token="ya29.expired",
        access_token_expires_at=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
        scopes="openid",
        token_uri=google_oauth.TOKEN_ENDPOINT,
        google_email="a@b.c",
    )
    calls = []

    def fake_refresh(refresh_token):
        calls.append(refresh_token)
        return {"access_token": "ya29.fresh", "expires_in": 3600, "token_type": "Bearer"}

    monkeypatch.setattr(google_oauth, "refresh_access_token", fake_refresh)
    token = GoogleCredentialManager().get_access_token(user_id)

    assert token == "ya29.fresh"
    assert calls == ["1//refresh"]
    row = store.get_google_credentials_row(user_id)
    assert get_token_cipher().decrypt(row["encrypted_access_token"]) == "ya29.fresh"
    assert row["last_refresh_at"] is not None


def test_valid_access_token_is_reused_without_refreshing(connected_google, monkeypatch):
    def explode(_refresh_token):
        raise AssertionError("refresh must not be called while the token is still valid")

    monkeypatch.setattr(google_oauth, "refresh_access_token", explode)
    assert GoogleCredentialManager().get_access_token(connected_google) == "ya29.test-access-token"


def test_revoked_refresh_token_requires_reauth(user_id, monkeypatch):
    store = UserStore()
    store.save_google_credentials(
        user_id=user_id,
        refresh_token="1//revoked",
        access_token=None,
        access_token_expires_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        scopes="openid",
        token_uri=google_oauth.TOKEN_ENDPOINT,
        google_email="a@b.c",
    )

    def fake_refresh(_refresh_token):
        raise GoogleAPIError("rejected", details={"google_error": "invalid_grant"})

    monkeypatch.setattr(google_oauth, "refresh_access_token", fake_refresh)
    manager = GoogleCredentialManager()
    with pytest.raises(GoogleReauthRequiredError) as excinfo:
        manager.get_access_token(user_id)
    assert "reconnect" in str(excinfo.value).lower()

    status = manager.status(user_id)
    assert status["needs_reauth"] is True
    assert status["connected"] is False
    assert status["status"] == "reauth_required"


def test_no_credentials_raises_not_connected(user_id):
    with pytest.raises(GoogleNotConnectedError):
        GoogleCredentialManager().get_access_token(user_id)


# --------------------------------------------------------------- disconnect
def test_disconnect_deletes_credentials(connected_google, monkeypatch):
    monkeypatch.setattr(google_oauth, "revoke_token", lambda _token: True)
    result = GoogleCredentialManager().disconnect(connected_google)
    assert result["disconnected"] is True
    assert result["credentials_deleted"] is True
    assert result["revoked_at_google"] is True
    assert UserStore().get_google_credentials_row(connected_google) is None


def test_disconnect_still_deletes_locally_when_revocation_fails(connected_google, monkeypatch):
    monkeypatch.setattr(google_oauth, "revoke_token", lambda _token: False)
    result = GoogleCredentialManager().disconnect(connected_google)
    assert result["credentials_deleted"] is True
    assert result["revoked_at_google"] is False
    assert "myaccount.google.com" in result["message"]


def test_status_endpoint_reports_disconnected(client):
    body = client.get("/auth/google/status").json()
    assert body["connected"] is False
    assert body["oauth_configured"] is True
    assert body["encryption_configured"] is True
