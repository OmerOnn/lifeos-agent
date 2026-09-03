from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven configuration.

    NOTE: this object is @lru_cache'd. Any .env change requires a full process
    restart, not just uvicorn's file-watch reload.
    """

    # ---------------------------------------------------------------- general
    app_env: str = Field(default="local", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # ---------------------------------------------------------------- storage
    sqlite_path: str = Field(default="./data/lifeos.db", alias="SQLITE_PATH")
    chroma_path: str = Field(default="./data/chroma", alias="CHROMA_PATH")
    chroma_collection: str = Field(default="lifeos_knowledge", alias="CHROMA_COLLECTION")

    # ------------------------------------------------------------------- llm
    openai_api_key: Optional[str] = Field(default=None, alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")
    openai_embedding_model: str = Field(
        default="text-embedding-3-small", alias="OPENAI_EMBEDDING_MODEL"
    )
    # local | openai. "local" is the deterministic hashing embedder.
    embedding_provider: str = Field(default="local", alias="EMBEDDING_PROVIDER")

    # ------------------------------------------------------------- data mode
    # demo   -> sample_data/*.json (explicit, labelled, never a fallback)
    # google -> the connected user's real Gmail / Google Calendar
    data_mode: str = Field(default="demo", alias="LIFEOS_DATA_MODE")

    # --------------------------------------------------------- tool execution
    # internal -> in-process python tool registry
    # mcp      -> official MCP SDK client -> backend.app.mcp_servers.lifeos_server (stdio)
    # http     -> LifeOS HTTP tool bridge (ports 8101-8104). NOT the MCP protocol.
    tool_mode: str = Field(default="internal", alias="LIFEOS_TOOL_MODE")
    tool_timeout_seconds: float = Field(default=20.0, alias="LIFEOS_TOOL_TIMEOUT_SECONDS")
    tool_max_retries: int = Field(default=2, alias="LIFEOS_TOOL_MAX_RETRIES")

    http_tools_gmail_url: str = Field(
        default="http://127.0.0.1:8101", alias="LIFEOS_HTTP_TOOLS_GMAIL_URL"
    )
    http_tools_calendar_url: str = Field(
        default="http://127.0.0.1:8102", alias="LIFEOS_HTTP_TOOLS_CALENDAR_URL"
    )
    http_tools_tasks_url: str = Field(
        default="http://127.0.0.1:8103", alias="LIFEOS_HTTP_TOOLS_TASKS_URL"
    )
    http_tools_documents_url: str = Field(
        default="http://127.0.0.1:8104", alias="LIFEOS_HTTP_TOOLS_DOCUMENTS_URL"
    )

    mcp_server_command: str = Field(default="", alias="LIFEOS_MCP_SERVER_COMMAND")

    # ---------------------------------------------------------- google oauth
    google_client_id: Optional[str] = Field(default=None, alias="GOOGLE_CLIENT_ID")
    google_client_secret: Optional[str] = Field(default=None, alias="GOOGLE_CLIENT_SECRET")
    google_redirect_uri: str = Field(
        default="http://localhost:8000/auth/google/callback", alias="GOOGLE_REDIRECT_URI"
    )
    google_oauth_state_ttl_seconds: int = Field(default=600, alias="GOOGLE_OAUTH_STATE_TTL_SECONDS")
    # Where /auth/google/callback sends the browser once the flow finished.
    post_login_redirect_url: Optional[str] = Field(default=None, alias="POST_LOGIN_REDIRECT_URL")

    token_encryption_key: Optional[str] = Field(default=None, alias="TOKEN_ENCRYPTION_KEY")

    # -------------------------------------------------------------- sessions
    session_cookie_name: str = Field(default="lifeos_session", alias="SESSION_COOKIE_NAME")
    session_ttl_hours: int = Field(default=720, alias="SESSION_TTL_HOURS")
    session_cookie_secure: bool = Field(default=False, alias="SESSION_COOKIE_SECURE")
    # When false, unauthenticated requests are bound to a single local user.
    # Set to true for any deployment that is not "localhost, one human".
    require_auth: bool = Field(default=False, alias="LIFEOS_REQUIRE_AUTH")
    local_user_email: str = Field(default="local@lifeos.invalid", alias="LIFEOS_LOCAL_USER_EMAIL")

    # ------------------------------------------------------------------- api
    cors_allow_origins: str = Field(default="http://localhost:8501", alias="CORS_ALLOW_ORIGINS")
    max_upload_bytes: int = Field(default=2_000_000, alias="MAX_UPLOAD_BYTES")
    rate_limit_per_minute: int = Field(default=120, alias="RATE_LIMIT_PER_MINUTE")
    rate_limit_enabled: bool = Field(default=True, alias="RATE_LIMIT_ENABLED")

    # --------------------------------------------------------------- privacy
    privacy_max_email_chars: int = Field(default=1600, alias="PRIVACY_MAX_EMAIL_CHARS")
    privacy_max_subject_chars: int = Field(default=220, alias="PRIVACY_MAX_SUBJECT_CHARS")
    privacy_max_document_chars: int = Field(default=1200, alias="PRIVACY_MAX_DOCUMENT_CHARS")
    privacy_max_context_chars: int = Field(default=12000, alias="PRIVACY_MAX_CONTEXT_CHARS")
    planner_use_summaries_only: bool = Field(default=True, alias="PLANNER_USE_SUMMARIES_ONLY")

    # ------------------------------------------------------------------ chat
    chat_recent_message_window: int = Field(default=12, alias="CHAT_RECENT_MESSAGE_WINDOW")
    chat_summary_trigger: int = Field(default=20, alias="CHAT_SUMMARY_TRIGGER")
    agent_max_tool_calls: int = Field(default=6, alias="AGENT_MAX_TOOL_CALLS")
    agent_max_steps: int = Field(default=3, alias="AGENT_MAX_STEPS")

    # ------------------------------------------------------- time/scheduling
    user_timezone: str = Field(default="Asia/Jerusalem", alias="USER_TIMEZONE")
    working_hours_start: str = Field(default="09:00", alias="WORKING_HOURS_START")
    working_hours_end: str = Field(default="18:00", alias="WORKING_HOURS_END")
    default_task_minutes: int = Field(default=45, alias="DEFAULT_TASK_MINUTES")

    enable_scheduler: bool = Field(default=False, alias="ENABLE_SCHEDULER")
    daily_brief_time: str = Field(default="08:00", alias="DAILY_BRIEF_TIME")
    gmail_sync_interval_minutes: int = Field(default=15, alias="GMAIL_SYNC_INTERVAL_MINUTES")
    calendar_sync_interval_minutes: int = Field(default=15, alias="CALENDAR_SYNC_INTERVAL_MINUTES")
    gmail_sync_query: str = Field(default="newer_than:3d", alias="GMAIL_SYNC_QUERY")
    gmail_sync_limit: int = Field(default=25, alias="GMAIL_SYNC_LIMIT")

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    @field_validator("data_mode", "tool_mode", "embedding_provider")
    @classmethod
    def _lower(cls, value: str) -> str:
        return (value or "").strip().lower()

    # ------------------------------------------------------------- helpers
    @property
    def cors_origin_list(self) -> List[str]:
        raw = (self.cors_allow_origins or "").strip()
        if not raw:
            return []
        return [origin.strip() for origin in raw.split(",") if origin.strip()]

    @property
    def google_oauth_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def is_demo_mode(self) -> bool:
        return self.data_mode == "demo"

    def ensure_dirs(self) -> None:
        Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.chroma_path).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings


def reset_settings_cache() -> None:
    """Test/CLI helper. Production code must not call this per-request."""
    get_settings.cache_clear()
