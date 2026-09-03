"""Versioned SQLite migrations.

Rules:
  * Every migration is additive and idempotent where possible.
  * Existing v0.2 demo databases (emails/calendar_events/tasks/documents/
    draft_replies with no user column) upgrade in place: new columns are added
    with ALTER TABLE, and uniqueness is enforced with *partial* unique indexes
    so legacy rows with NULL provider ids do not collide.
  * `run_migrations()` is safe to call from several processes: it takes an
    IMMEDIATE transaction per migration and re-checks the applied version.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Callable, List, Tuple

from backend.app.core.database import get_connection
from backend.app.core.logging import get_logger

logger = get_logger(__name__)

Migration = Tuple[int, str, Callable[[sqlite3.Connection], None]]


# --------------------------------------------------------------------- helpers
def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set:
    if not _table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    if not _table_exists(conn, table):
        return
    if column in _columns(conn, table):
        return
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


# ------------------------------------------------------------------ migration 1
def _m001_base_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS emails (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender TEXT NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            received_at TEXT,
            summary TEXT,
            category TEXT,
            urgency TEXT,
            requires_action INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS calendar_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            start TEXT NOT NULL,
            end TEXT NOT NULL,
            location TEXT,
            description TEXT
        );

        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            file_name TEXT NOT NULL,
            source_type TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            due_date TEXT,
            priority TEXT DEFAULT 'medium',
            status TEXT DEFAULT 'open',
            source_type TEXT,
            source_id TEXT,
            reason TEXT
        );

        CREATE TABLE IF NOT EXISTS draft_replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_email_id INTEGER,
            recipient TEXT,
            subject TEXT,
            body TEXT,
            status TEXT DEFAULT 'draft',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )


# ------------------------------------------------------------------ migration 2
def _m002_users_and_google(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE,
            google_sub TEXT UNIQUE,
            display_name TEXT,
            picture_url TEXT,
            timezone TEXT,
            is_local INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        -- Refresh/access tokens are stored ENCRYPTED (Fernet, TOKEN_ENCRYPTION_KEY).
        -- Plaintext tokens never touch this table or the logs.
        CREATE TABLE IF NOT EXISTS google_credentials (
            user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            encrypted_refresh_token TEXT,
            encrypted_access_token TEXT,
            access_token_expires_at TEXT,
            scopes TEXT,
            token_uri TEXT,
            google_email TEXT,
            status TEXT NOT NULL DEFAULT 'connected',
            last_error TEXT,
            connected_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_refresh_at TEXT
        );

        CREATE TABLE IF NOT EXISTS oauth_states (
            state TEXT PRIMARY KEY,
            code_verifier TEXT NOT NULL,
            user_id TEXT,
            redirect_after TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_seen_at TEXT,
            revoked_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
        CREATE INDEX IF NOT EXISTS idx_oauth_states_expiry ON oauth_states(expires_at);
        """
    )


# ------------------------------------------------------------------ migration 3
def _m003_provider_ids_and_user_scoping(conn: sqlite3.Connection) -> None:
    # ---- emails
    for column, ddl in [
        ("user_id", "TEXT"),
        ("provider", "TEXT DEFAULT 'demo'"),
        ("provider_message_id", "TEXT"),
        ("provider_thread_id", "TEXT"),
        ("recipients", "TEXT"),
        ("cc", "TEXT"),
        ("snippet", "TEXT"),
        ("labels", "TEXT"),
        ("has_attachments", "INTEGER DEFAULT 0"),
        ("attachments", "TEXT"),
        ("is_unread", "INTEGER DEFAULT 0"),
        ("created_at", "TEXT"),
        ("updated_at", "TEXT"),
    ]:
        _add_column(conn, "emails", column, ddl)

    # ---- calendar events
    for column, ddl in [
        ("user_id", "TEXT"),
        ("provider", "TEXT DEFAULT 'demo'"),
        ("provider_event_id", "TEXT"),
        ("calendar_id", "TEXT"),
        ("is_all_day", "INTEGER DEFAULT 0"),
        ("timezone", "TEXT"),
        ("status", "TEXT"),
        ("recurring_event_id", "TEXT"),
        ("html_link", "TEXT"),
        ("created_at", "TEXT"),
        ("updated_at", "TEXT"),
    ]:
        _add_column(conn, "calendar_events", column, ddl)

    # ---- documents
    for column, ddl in [
        ("user_id", "TEXT"),
        ("content_hash", "TEXT"),
        ("chunk_count", "INTEGER DEFAULT 0"),
        ("byte_size", "INTEGER DEFAULT 0"),
        ("updated_at", "TEXT"),
    ]:
        _add_column(conn, "documents", column, ddl)

    # ---- tasks
    for column, ddl in [
        ("user_id", "TEXT"),
        ("description", "TEXT"),
        ("dedupe_key", "TEXT"),
        ("source_provider_id", "TEXT"),
        ("estimated_minutes", "INTEGER"),
        ("created_at", "TEXT"),
        ("updated_at", "TEXT"),
        ("completed_at", "TEXT"),
    ]:
        _add_column(conn, "tasks", column, ddl)

    # ---- draft replies
    for column, ddl in [
        ("user_id", "TEXT"),
        ("proposal_id", "TEXT"),
        ("source_provider_message_id", "TEXT"),
        ("dedupe_key", "TEXT"),
        ("updated_at", "TEXT"),
    ]:
        _add_column(conn, "draft_replies", column, ddl)

    # Partial unique indexes: legacy rows (NULL provider ids) never collide, and
    # every synced row is upsert-addressable by its provider identifier.
    conn.executescript(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_emails_provider_unique
            ON emails(user_id, provider, provider_message_id)
            WHERE provider_message_id IS NOT NULL AND user_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_emails_user_received ON emails(user_id, received_at DESC);

        CREATE UNIQUE INDEX IF NOT EXISTS idx_events_provider_unique
            ON calendar_events(user_id, provider, provider_event_id)
            WHERE provider_event_id IS NOT NULL AND user_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_events_user_start ON calendar_events(user_id, start);

        CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_dedupe_unique
            ON tasks(user_id, dedupe_key)
            WHERE dedupe_key IS NOT NULL AND user_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_tasks_user_status ON tasks(user_id, status);

        CREATE UNIQUE INDEX IF NOT EXISTS idx_drafts_dedupe_unique
            ON draft_replies(user_id, dedupe_key)
            WHERE dedupe_key IS NOT NULL AND user_id IS NOT NULL;

        CREATE INDEX IF NOT EXISTS idx_documents_user ON documents(user_id);
        """
    )


# ------------------------------------------------------------------ migration 4
def _m004_conversations(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT,
            summary TEXT,
            channel TEXT NOT NULL DEFAULT 'web',
            message_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chat_messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            tool_trace TEXT,
            sources TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_messages_conversation
            ON chat_messages(conversation_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_conversations_user
            ON conversations(user_id, updated_at DESC);
        """
    )


# ------------------------------------------------------------------ migration 5
def _m005_proposals_briefs_sync(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS action_proposals (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            action_type TEXT NOT NULL,
            payload TEXT NOT NULL,
            explanation TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            dedupe_key TEXT,
            source_type TEXT,
            source_id TEXT,
            created_at TEXT NOT NULL,
            decided_at TEXT,
            executed_at TEXT,
            result TEXT
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_proposals_dedupe_unique
            ON action_proposals(user_id, dedupe_key)
            WHERE dedupe_key IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_proposals_user_status
            ON action_proposals(user_id, status, created_at DESC);

        CREATE TABLE IF NOT EXISTS daily_briefs (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            brief_date TEXT NOT NULL,
            generated_at TEXT NOT NULL,
            data_mode TEXT NOT NULL,
            llm_mode TEXT NOT NULL,
            trigger TEXT NOT NULL DEFAULT 'manual',
            payload TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_briefs_user_date
            ON daily_briefs(user_id, brief_date DESC, generated_at DESC);

        CREATE TABLE IF NOT EXISTS sync_state (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            source TEXT NOT NULL,
            data_mode TEXT,
            last_sync_at TEXT,
            last_status TEXT,
            last_error TEXT,
            cursor TEXT,
            items_seen INTEGER DEFAULT 0,
            items_written INTEGER DEFAULT 0
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_sync_state_unique
            ON sync_state(user_id, source);

        -- Cross-process guard so only one scheduler owns a job at a time.
        CREATE TABLE IF NOT EXISTS scheduler_locks (
            name TEXT PRIMARY KEY,
            owner TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            heartbeat_at TEXT NOT NULL
        );
        """
    )


MIGRATIONS: List[Migration] = [
    (1, "base_tables", _m001_base_tables),
    (2, "users_and_google", _m002_users_and_google),
    (3, "provider_ids_and_user_scoping", _m003_provider_ids_and_user_scoping),
    (4, "conversations", _m004_conversations),
    (5, "proposals_briefs_sync", _m005_proposals_briefs_sync),
]

LATEST_VERSION = max(version for version, _, _ in MIGRATIONS)


def current_version() -> int:
    with get_connection() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        return int(row["v"] or 0)


def run_migrations() -> int:
    version = current_version()
    for target, name, fn in MIGRATIONS:
        if target <= version:
            continue
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = ?", (target,)
            ).fetchone()
            if row is not None:  # another process won the race
                continue
            fn(conn)
            conn.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                (target, name, datetime.now(timezone.utc).isoformat()),
            )
        logger.info("migration applied", extra={"version": target, "migration": name})
        version = target
    return version
