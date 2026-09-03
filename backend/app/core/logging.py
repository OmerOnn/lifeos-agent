"""Structured JSON logging with hard redaction.

Everything LifeOS logs goes through here. The formatter redacts anything that
looks like a bearer token, OAuth code, Fernet-encrypted blob, or Google
refresh token before the record reaches a handler, so a careless
`logger.info(payload)` somewhere else cannot leak a credential.

Email/document *content* is never logged at all: log record extras carry
counts, ids and durations only.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any, Dict

_SENSITIVE_KEYS = {
    "access_token",
    "refresh_token",
    "id_token",
    "client_secret",
    "token_encryption_key",
    "code",
    "authorization",
    "cookie",
    "set-cookie",
    "password",
    "body",
    "raw_body",
    "snippet",
    "session_token",
}

_PATTERNS = [
    (re.compile(r"(ya29\.[A-Za-z0-9._\-]+)"), "[REDACTED_GOOGLE_TOKEN]"),
    (re.compile(r"(1//[A-Za-z0-9._\-]{10,})"), "[REDACTED_REFRESH_TOKEN]"),
    (re.compile(r"(4/[A-Za-z0-9._\-]{15,})"), "[REDACTED_OAUTH_CODE]"),
    (re.compile(r"(gAAAAA[A-Za-z0-9._\-=]{10,})"), "[REDACTED_CIPHERTEXT]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(sk-[A-Za-z0-9]{16,})"), "[REDACTED_API_KEY]"),
]


def redact_text(value: str) -> str:
    out = value
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def redact_value(value: Any, _depth: int = 0) -> Any:
    if _depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            key: (
                "[REDACTED]"
                if str(key).lower() in _SENSITIVE_KEYS
                else redact_value(val, _depth + 1)
            )
            for key, val in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact_value(item, _depth + 1) for item in value]
    return value


_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "asctime",
    "message",
    "taskName",
}


class RedactingJSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        extras = {key: value for key, value in record.__dict__.items() if key not in _RESERVED}
        if extras:
            payload["context"] = redact_value(extras)
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


class SafeLoggerAdapter(logging.LoggerAdapter):
    """Makes `extra=` impossible to get wrong.

    `logging.Logger.makeRecord` raises KeyError if an `extra` key collides with
    a reserved LogRecord attribute ("name", "module", "message", ...). That
    turns a harmless log line into a crash, so every reserved key is renamed
    here instead of blowing up at the call site.
    """

    def process(self, msg, kwargs):
        extra = kwargs.get("extra")
        if extra:
            kwargs["extra"] = {
                (f"{key}_" if key in _RESERVED else key): value for key, value in extra.items()
            }
        return msg, kwargs


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(RedactingJSONFormatter())
    root.addHandler(handler)
    # Chroma and googleapiclient are chatty and occasionally echo payloads.
    logging.getLogger("chromadb").setLevel(logging.WARNING)
    logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def get_logger(name: str) -> SafeLoggerAdapter:
    return SafeLoggerAdapter(logging.getLogger(name), {})
