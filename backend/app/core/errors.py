from __future__ import annotations

from typing import Any, Dict, Optional


class LifeOSError(Exception):
    """Base class for every error LifeOS reports as structured JSON.

    `code` is a stable machine-readable identifier. `message` is safe to show a
    user: it must never contain email bodies, tokens, or credentials.
    """

    code = "lifeos_error"
    http_status = 500

    def __init__(self, message: str, *, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }


class ConfigurationError(LifeOSError):
    code = "configuration_error"
    http_status = 500


class GoogleNotConfiguredError(ConfigurationError):
    code = "google_not_configured"
    http_status = 503


class GoogleNotConnectedError(LifeOSError):
    """The user never connected Google, or disconnected it."""

    code = "google_not_connected"
    http_status = 409


class GoogleReauthRequiredError(LifeOSError):
    """Stored refresh token was revoked/expired. The user must reconnect."""

    code = "google_reauth_required"
    http_status = 409


class GoogleAPIError(LifeOSError):
    """Google answered with an error. Never silently degrades to sample data."""

    code = "google_api_error"
    http_status = 502


class OAuthStateError(LifeOSError):
    code = "oauth_state_invalid"
    http_status = 400


class ToolExecutionError(LifeOSError):
    code = "tool_execution_error"
    http_status = 502


class ToolNotAllowedError(LifeOSError):
    code = "tool_not_allowed"
    http_status = 403


class ToolTimeoutError(ToolExecutionError):
    code = "tool_timeout"
    http_status = 504


class ValidationError(LifeOSError):
    code = "validation_error"
    http_status = 422


class NotFoundError(LifeOSError):
    code = "not_found"
    http_status = 404


class AuthenticationRequiredError(LifeOSError):
    code = "authentication_required"
    http_status = 401


class RateLimitedError(LifeOSError):
    code = "rate_limited"
    http_status = 429
