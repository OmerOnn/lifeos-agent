"""Users, sessions, OAuth state and encrypted Google credentials.

Security notes:
  * Session tokens are stored as SHA-256 hashes; the raw token exists only in
    the user's cookie.
  * Google refresh/access tokens are encrypted with Fernet before they touch
    SQLite and are never returned to any HTTP response.
  * OAuth `state` values are single-use and expire.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.core.crypto import get_token_cipher
from backend.app.core.database import get_connection
from backend.app.core.errors import OAuthStateError

LOCAL_USER_ID = "local-user"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class UserStore:
    # ------------------------------------------------------------------ users
    def get_user(self, user_id: str) -> Optional[Dict[str, Any]]:
        with get_connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def get_user_by_google_sub(self, google_sub: str) -> Optional[Dict[str, Any]]:
        with get_connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE google_sub = ?", (google_sub,)).fetchone()
        return dict(row) if row else None

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        with get_connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        return dict(row) if row else None

    def list_users(self) -> List[Dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY created_at").fetchall()
        return [dict(row) for row in rows]

    def ensure_local_user(self) -> Dict[str, Any]:
        """The single-user local identity used when LIFEOS_REQUIRE_AUTH=false."""
        settings = get_settings()
        existing = self.get_user(LOCAL_USER_ID)
        if existing:
            return existing
        now = _iso(_now())
        with get_connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO users(id, email, google_sub, display_name, timezone,
                                            is_local, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    LOCAL_USER_ID,
                    settings.local_user_email,
                    None,
                    "Local user",
                    settings.user_timezone,
                    1,
                    now,
                    now,
                ),
            )
        return self.get_user(LOCAL_USER_ID) or {"id": LOCAL_USER_ID}

    def upsert_google_user(
        self,
        *,
        google_sub: str,
        email: Optional[str],
        display_name: Optional[str],
        picture_url: Optional[str] = None,
        timezone_name: Optional[str] = None,
        merge_into_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Attach a Google identity to a user row.

        `merge_into_user_id` lets the local single-user identity adopt the
        Google account instead of creating a second user, so data synced before
        connecting Google stays reachable.
        """
        now = _iso(_now())
        settings = get_settings()
        existing = self.get_user_by_google_sub(google_sub)
        if existing:
            user_id = existing["id"]
        elif merge_into_user_id and self.get_user(merge_into_user_id):
            user_id = merge_into_user_id
        else:
            user_id = str(uuid.uuid4())

        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO users(id, email, google_sub, display_name, picture_url, timezone,
                                  is_local, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    email=excluded.email, google_sub=excluded.google_sub,
                    display_name=excluded.display_name, picture_url=excluded.picture_url,
                    timezone=COALESCE(excluded.timezone, users.timezone),
                    updated_at=excluded.updated_at
                """,
                (
                    user_id,
                    email,
                    google_sub,
                    display_name,
                    picture_url,
                    timezone_name or settings.user_timezone,
                    0,
                    now,
                    now,
                ),
            )
        return self.get_user(user_id) or {"id": user_id}

    # --------------------------------------------------------------- sessions
    def create_session(self, user_id: str) -> str:
        """Returns the raw session token. Only its hash is persisted."""
        settings = get_settings()
        token = secrets.token_urlsafe(48)
        now = _now()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO sessions(id, user_id, token_hash, created_at, expires_at, last_seen_at)
                VALUES (?,?,?,?,?,?)
                """,
                (
                    str(uuid.uuid4()),
                    user_id,
                    hash_token(token),
                    _iso(now),
                    _iso(now + timedelta(hours=settings.session_ttl_hours)),
                    _iso(now),
                ),
            )
        return token

    def resolve_session(self, token: str) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        now = _now()
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE token_hash = ? AND revoked_at IS NULL",
                (hash_token(token),),
            ).fetchone()
            if row is None:
                return None
            try:
                expires = datetime.fromisoformat(row["expires_at"])
            except (TypeError, ValueError):
                return None
            if expires <= now:
                return None
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE id = ?", (_iso(now), row["id"])
            )
            user = conn.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
        return dict(user) if user else None

    def revoke_session(self, token: str) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE token_hash = ?",
                (_iso(_now()), hash_token(token)),
            )

    def revoke_all_sessions(self, user_id: str) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (_iso(_now()), user_id),
            )

    # ----------------------------------------------------------- oauth states
    def create_oauth_state(
        self, *, code_verifier: str, user_id: Optional[str], redirect_after: Optional[str] = None
    ) -> str:
        settings = get_settings()
        state = secrets.token_urlsafe(32)
        now = _now()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO oauth_states(state, code_verifier, user_id, redirect_after,
                                         created_at, expires_at)
                VALUES (?,?,?,?,?,?)
                """,
                (
                    state,
                    code_verifier,
                    user_id,
                    redirect_after,
                    _iso(now),
                    _iso(now + timedelta(seconds=settings.google_oauth_state_ttl_seconds)),
                ),
            )
        return state

    def consume_oauth_state(self, state: str) -> Dict[str, Any]:
        """Validate + single-use consume. Raises OAuthStateError on any problem."""
        if not state:
            raise OAuthStateError("Missing OAuth state parameter.")
        now = _now()
        with get_connection() as conn:
            row = conn.execute("SELECT * FROM oauth_states WHERE state = ?", (state,)).fetchone()
            if row is None:
                raise OAuthStateError("Unknown or already-cleaned OAuth state.")
            if row["used_at"] is not None:
                raise OAuthStateError("OAuth state has already been used.")
            try:
                expires = datetime.fromisoformat(row["expires_at"])
            except (TypeError, ValueError) as exc:
                raise OAuthStateError("OAuth state has an invalid expiry.") from exc
            if expires <= now:
                raise OAuthStateError("OAuth state expired. Start the connection again.")
            conn.execute("UPDATE oauth_states SET used_at = ? WHERE state = ?", (_iso(now), state))
            result = dict(row)
        return result

    def purge_expired_oauth_states(self) -> int:
        with get_connection() as conn:
            cursor = conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (_iso(_now()),))
            return cursor.rowcount or 0

    # ------------------------------------------------------ google credentials
    def save_google_credentials(
        self,
        *,
        user_id: str,
        refresh_token: Optional[str],
        access_token: Optional[str],
        access_token_expires_at: Optional[str],
        scopes: str,
        token_uri: str,
        google_email: Optional[str],
    ) -> None:
        """Encrypts before writing. A missing refresh_token keeps the previous
        one (Google only returns it on the first consent)."""
        cipher = get_token_cipher()
        now = _iso(_now())
        existing = self.get_google_credentials_row(user_id)
        encrypted_refresh = (
            cipher.encrypt(refresh_token)
            if refresh_token
            else (existing or {}).get("encrypted_refresh_token")
        )
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO google_credentials(user_id, encrypted_refresh_token,
                    encrypted_access_token, access_token_expires_at, scopes, token_uri,
                    google_email, status, last_error, connected_at, updated_at, last_refresh_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET
                    encrypted_refresh_token=excluded.encrypted_refresh_token,
                    encrypted_access_token=excluded.encrypted_access_token,
                    access_token_expires_at=excluded.access_token_expires_at,
                    scopes=excluded.scopes, token_uri=excluded.token_uri,
                    google_email=excluded.google_email, status='connected', last_error=NULL,
                    updated_at=excluded.updated_at
                """,
                (
                    user_id,
                    encrypted_refresh,
                    cipher.encrypt(access_token),
                    access_token_expires_at,
                    scopes,
                    token_uri,
                    google_email,
                    "connected",
                    None,
                    now,
                    now,
                    now,
                ),
            )

    def update_google_access_token(
        self, *, user_id: str, access_token: str, access_token_expires_at: str
    ) -> None:
        cipher = get_token_cipher()
        now = _iso(_now())
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE google_credentials
                SET encrypted_access_token=?, access_token_expires_at=?, status='connected',
                    last_error=NULL, updated_at=?, last_refresh_at=?
                WHERE user_id=?
                """,
                (cipher.encrypt(access_token), access_token_expires_at, now, now, user_id),
            )

    def mark_google_reauth_required(self, user_id: str, reason: str) -> None:
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE google_credentials
                SET status='reauth_required', last_error=?, encrypted_access_token=NULL,
                    updated_at=?
                WHERE user_id=?
                """,
                (reason[:400], _iso(_now()), user_id),
            )

    def get_google_credentials_row(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Raw row, still encrypted. Never serialise this to a response."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM google_credentials WHERE user_id = ?", (user_id,)
            ).fetchone()
        return dict(row) if row else None

    def delete_google_credentials(self, user_id: str) -> bool:
        with get_connection() as conn:
            cursor = conn.execute("DELETE FROM google_credentials WHERE user_id = ?", (user_id,))
            return bool(cursor.rowcount)
