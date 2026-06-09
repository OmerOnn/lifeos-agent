from __future__ import annotations

from typing import Optional
from functools import lru_cache
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    openai_api_key: Optional[str] = Field(default=None, alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")
    sqlite_path: str = Field(default="./data/lifeos.db", alias="SQLITE_PATH")
    chroma_path: str = Field(default="./data/chroma", alias="CHROMA_PATH")
    chroma_collection: str = Field(default="lifeos_knowledge", alias="CHROMA_COLLECTION")

    # Tool execution mode:
    # - internal: agents call local Python functions
    # - http: agents call separate MCP-style HTTP tool servers
    mcp_mode: str = Field(default="internal", alias="LIFEOS_MCP_MODE")
    mcp_gmail_url: str = Field(default="http://127.0.0.1:8101", alias="LIFEOS_MCP_GMAIL_URL")
    mcp_calendar_url: str = Field(default="http://127.0.0.1:8102", alias="LIFEOS_MCP_CALENDAR_URL")
    mcp_tasks_url: str = Field(default="http://127.0.0.1:8103", alias="LIFEOS_MCP_TASKS_URL")
    mcp_documents_url: str = Field(default="http://127.0.0.1:8104", alias="LIFEOS_MCP_DOCUMENTS_URL")

    # Privacy/token-saving defaults for the agentic planner.
    privacy_max_email_chars: int = Field(default=1600, alias="PRIVACY_MAX_EMAIL_CHARS")
    planner_use_summaries_only: bool = Field(default=True, alias="PLANNER_USE_SUMMARIES_ONLY")

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def ensure_dirs(self) -> None:
        Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.chroma_path).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
