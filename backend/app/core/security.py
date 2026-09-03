"""Request-scoped identity plus a few small API-hardening helpers.

Identity model
--------------
LifeOS is a personal assistant, so there is exactly one identity per session:

  * LIFEOS_REQUIRE_AUTH=false (default, localhost): unauthenticated requests are
    bound to a single local user row. Convenient, and still user-scoped in
    storage so nothing has to change when auth is turned on.
  * LIFEOS_REQUIRE_AUTH=true: a valid session cookie/header is mandatory and
    requests without one get 401. Sessions are created by the Google OAuth
    callback.

There are no passwords anywhere in LifeOS - Google is the only identity
provider.
"""

from __future__ import annotations

import time
from collections import deque
from threading import Lock
from typing import Any, Deque, Dict, Optional

from fastapi import Request

from backend.app.core.config import get_settings
from backend.app.core.errors import AuthenticationRequiredError, RateLimitedError
from backend.app.services.user_store import UserStore

SESSION_HEADER = "X-LifeOS-Session"


def read_session_token(request: Request) -> Optional[str]:
    settings = get_settings()
    header = request.headers.get(SESSION_HEADER)
    if header:
        return header.strip()
    cookie = request.cookies.get(settings.session_cookie_name)
    return cookie.strip() if cookie else None


def resolve_user(request: Request) -> Dict[str, Any]:
    """FastAPI dependency: the user this request acts for."""
    settings = get_settings()
    users = UserStore()
    token = read_session_token(request)
    if token:
        user = users.resolve_session(token)
        if user:
            return user
        if settings.require_auth:
            raise AuthenticationRequiredError("Session is invalid or expired. Sign in again.")
    if settings.require_auth:
        raise AuthenticationRequiredError(
            "Authentication required. Connect Google at /auth/google/start."
        )
    return users.ensure_local_user()


def current_user_id(request: Request) -> str:
    return str(resolve_user(request)["id"])


class InMemoryRateLimiter:
    """Fixed-window-free sliding limiter, per (client, route-group).

    Deliberately simple and *per process*: with several uvicorn workers the
    effective limit is `rate_limit_per_minute * workers`. For a real
    deployment put a shared limiter (Redis / API gateway) in front; this class
    is the documented hook for that.
    """

    def __init__(self, max_per_minute: int):
        self.max_per_minute = max_per_minute
        self._hits: Dict[str, Deque[float]] = {}
        self._lock = Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        window_start = now - 60.0
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] < window_start:
                bucket.popleft()
            if len(bucket) >= self.max_per_minute:
                raise RateLimitedError(
                    "Too many requests. Slow down and try again in a minute.",
                    details={"limit_per_minute": self.max_per_minute},
                )
            bucket.append(now)
            if len(self._hits) > 5000:  # cheap unbounded-growth guard
                for stale_key in [k for k, v in self._hits.items() if not v]:
                    self._hits.pop(stale_key, None)
