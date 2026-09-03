"""The single entry point for every tool call in LifeOS.

Responsibilities:
  * enforce an explicit allowlist (a caller declares what it may use);
  * validate arguments against the registry schema;
  * execute in the configured mode (internal / mcp / http);
  * apply a timeout and bounded retries for *transient* failures only;
  * emit a trace entry with the real tool name, arguments and duration;
  * return structured errors.

What it deliberately does NOT do: fall back to another mode or to demo data.
A failure is reported as a failure. `data_mode` and `execution_mode` are in
every result so a caller can always tell what actually ran.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Dict, List, Optional

import requests

from backend.app.core.config import get_settings
from backend.app.core.errors import (
    GoogleAPIError,
    GoogleNotConnectedError,
    GoogleReauthRequiredError,
    LifeOSError,
    ToolExecutionError,
    ToolNotAllowedError,
    ToolTimeoutError,
    ValidationError,
)
from backend.app.core.logging import get_logger, redact_value
from backend.app.providers.factory import resolve_data_mode
from backend.app.tools.registry import (
    ALL_TOOL_NAMES,
    ToolContext,
    describe_tools,
    get_spec,
    validate_arguments,
)

logger = get_logger(__name__)

# Errors worth retrying: the world might be different a moment later.
TRANSIENT_ERRORS = (ToolTimeoutError,)
TRANSIENT_HTTP_STATUS = {429, 500, 502, 503, 504}

# Errors that must never be retried, because retrying cannot help.
FATAL_ERRORS = (
    GoogleNotConnectedError,
    GoogleReauthRequiredError,
    ToolNotAllowedError,
    ValidationError,
)

_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="lifeos-tool")


class ToolHub:
    def __init__(
        self,
        user_id: str,
        *,
        data_mode: Optional[str] = None,
        execution_mode: Optional[str] = None,
        settings: Optional[Any] = None,
    ):
        self.settings = settings or get_settings()
        self.user_id = user_id
        self.data_mode = resolve_data_mode(data_mode)
        self.execution_mode = (execution_mode or self.settings.tool_mode or "internal").lower()
        self.trace: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ catalog
    def list_tools(self, allowed: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        return describe_tools(allowed or ALL_TOOL_NAMES)

    # --------------------------------------------------------------------- call
    def call(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        allowed_tools: Optional[List[str]] = None,
        agent: str = "system",
    ) -> Dict[str, Any]:
        arguments = dict(arguments or {})
        started = time.perf_counter()

        allowlist = set(allowed_tools) if allowed_tools is not None else set(ALL_TOOL_NAMES)
        try:
            # Existence first, so an unknown name reads as a validation error
            # rather than an allowlist violation.
            spec = get_spec(name)
            if name not in allowlist:
                raise ToolNotAllowedError(
                    f"Tool '{name}' is not in the allowlist for this workflow.",
                    details={"allowed": sorted(allowlist)},
                )
            arguments = validate_arguments(spec, arguments)
        except LifeOSError as error:
            return self._record_failure(name, arguments, agent, error, started, attempts=0)

        attempts = 0
        last_error: Optional[LifeOSError] = None
        max_attempts = max(1, self.settings.tool_max_retries + 1)

        while attempts < max_attempts:
            attempts += 1
            try:
                payload = self._dispatch(spec.name, arguments)
                return self._record_success(spec.name, arguments, agent, payload, started, attempts)
            except FATAL_ERRORS as error:
                return self._record_failure(spec.name, arguments, agent, error, started, attempts)
            except LifeOSError as error:
                last_error = error
                if not self._is_transient(error) or attempts >= max_attempts:
                    return self._record_failure(
                        spec.name, arguments, agent, error, started, attempts
                    )
                time.sleep(min(0.4 * attempts, 1.5))
            except Exception as exc:  # unexpected handler bug
                error = ToolExecutionError(
                    f"Tool '{spec.name}' failed unexpectedly.",
                    details={"type": exc.__class__.__name__},
                )
                logger.exception("tool handler crashed", extra={"tool": spec.name})
                return self._record_failure(spec.name, arguments, agent, error, started, attempts)

        return self._record_failure(
            spec.name,
            arguments,
            agent,
            last_error or ToolExecutionError("Tool failed after retries."),
            started,
            attempts,
        )

    def _is_transient(self, error: LifeOSError) -> bool:
        if isinstance(error, TRANSIENT_ERRORS):
            return True
        if isinstance(error, GoogleAPIError):
            return error.details.get("status") in TRANSIENT_HTTP_STATUS
        return False

    # ----------------------------------------------------------------- dispatch
    def _dispatch(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        timeout = self.settings.tool_timeout_seconds
        if self.execution_mode == "mcp":
            return self._call_mcp(name, arguments, timeout)
        if self.execution_mode == "http":
            return self._call_http(name, arguments, timeout)
        if self.execution_mode != "internal":
            raise ValidationError(
                f"LIFEOS_TOOL_MODE must be internal, mcp or http (got '{self.execution_mode}')."
            )
        return self._call_internal(name, arguments, timeout)

    def _call_internal(
        self, name: str, arguments: Dict[str, Any], timeout: float
    ) -> Dict[str, Any]:
        spec = get_spec(name)
        context = ToolContext(user_id=self.user_id, data_mode=self.data_mode)
        future = _EXECUTOR.submit(spec.handler, context, **arguments)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            # The worker thread keeps running; the caller is unblocked. Handlers
            # are I/O bound with their own HTTP timeouts, so it does drain.
            raise ToolTimeoutError(f"Tool '{name}' exceeded {timeout}s.") from exc

    def _call_mcp(self, name: str, arguments: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        from backend.app.tools.mcp_client import get_mcp_client

        return get_mcp_client(self.user_id).call_tool(name, arguments, timeout=timeout)

    def _call_http(self, name: str, arguments: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        spec = get_spec(name)
        urls = {
            "gmail": self.settings.http_tools_gmail_url,
            "calendar": self.settings.http_tools_calendar_url,
            "tasks": self.settings.http_tools_tasks_url,
            "documents": self.settings.http_tools_documents_url,
        }
        base = urls.get(spec.service)
        if not base:
            raise ValidationError(f"No HTTP tool server configured for service '{spec.service}'.")
        try:
            response = requests.post(
                f"{base.rstrip('/')}/tools/call",
                json={
                    "name": name,
                    "arguments": arguments,
                    "user_id": self.user_id,
                    "data_mode": self.data_mode,
                },
                timeout=timeout,
            )
        except requests.Timeout as exc:
            raise ToolTimeoutError(f"HTTP tool server for '{spec.service}' timed out.") from exc
        except requests.RequestException as exc:
            raise ToolExecutionError(
                f"HTTP tool server for '{spec.service}' is unreachable at {base}.",
                details={"type": exc.__class__.__name__},
            ) from exc

        if response.status_code >= 400:
            detail: Dict[str, Any] = {}
            try:
                detail = response.json()
            except ValueError:
                pass
            error_block = detail.get("error") if isinstance(detail, dict) else None
            raise ToolExecutionError(
                (error_block or {}).get(
                    "message", f"HTTP tool server returned {response.status_code}."
                ),
                details={"status": response.status_code, "code": (error_block or {}).get("code")},
            )
        body = response.json()
        result = body.get("result", body)
        if isinstance(result, dict):
            result.setdefault("server", body.get("server", base))
        return result

    # -------------------------------------------------------------- trace/wrap
    def _record_success(
        self,
        name: str,
        arguments: Dict[str, Any],
        agent: str,
        payload: Dict[str, Any],
        started: float,
        attempts: int,
    ) -> Dict[str, Any]:
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        items = payload.get("items") if isinstance(payload, dict) else None
        count = payload.get("count") if isinstance(payload, dict) else None
        if count is None:
            count = len(items) if isinstance(items, list) else 0

        result = {
            "tool": name,
            "ok": True,
            "agent": agent,
            "count": count,
            "items": items if isinstance(items, list) else [],
            "data": payload if isinstance(payload, dict) else {"value": payload},
            "execution_mode": self.execution_mode,
            "data_mode": self.data_mode,
            "duration_ms": duration_ms,
            "attempts": attempts,
        }
        self._append_trace(name, arguments, agent, result)
        return result

    def _record_failure(
        self,
        name: str,
        arguments: Dict[str, Any],
        agent: str,
        error: LifeOSError,
        started: float,
        attempts: int,
    ) -> Dict[str, Any]:
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        result = {
            "tool": name,
            "ok": False,
            "agent": agent,
            "count": 0,
            "items": [],
            "data": {},
            "error": {"code": error.code, "message": error.message, "details": error.details},
            "execution_mode": self.execution_mode,
            "data_mode": self.data_mode,
            "duration_ms": duration_ms,
            "attempts": attempts,
        }
        self._append_trace(name, arguments, agent, result)
        logger.warning(
            "tool call failed",
            extra={"tool": name, "code": error.code, "agent": agent, "attempts": attempts},
        )
        return result

    def _append_trace(
        self, name: str, arguments: Dict[str, Any], agent: str, result: Dict[str, Any]
    ) -> None:
        """Trace entries record the *actual* call, not just an agent name."""
        self.trace.append(
            {
                "agent": agent,
                "tool": name,
                "arguments": redact_value(_truncate_arguments(arguments)),
                "ok": result["ok"],
                "result_count": result["count"],
                "execution_mode": result["execution_mode"],
                "data_mode": result["data_mode"],
                "duration_ms": result["duration_ms"],
                "attempts": result["attempts"],
                "error_code": (result.get("error") or {}).get("code"),
            }
        )

    def health(self) -> Dict[str, Any]:
        """Reachability of whatever the current execution mode depends on."""
        report: Dict[str, Any] = {
            "execution_mode": self.execution_mode,
            "data_mode": self.data_mode,
            "tools": len(ALL_TOOL_NAMES),
        }
        if self.execution_mode == "http":
            servers = {}
            for service, url in [
                ("gmail", self.settings.http_tools_gmail_url),
                ("calendar", self.settings.http_tools_calendar_url),
                ("tasks", self.settings.http_tools_tasks_url),
                ("documents", self.settings.http_tools_documents_url),
            ]:
                try:
                    response = requests.get(f"{url.rstrip('/')}/health", timeout=3)
                    servers[service] = {"url": url, "ok": response.status_code < 400}
                except requests.RequestException as exc:
                    servers[service] = {"url": url, "ok": False, "error": exc.__class__.__name__}
            report["servers"] = servers
        elif self.execution_mode == "mcp":
            try:
                from backend.app.tools.mcp_client import get_mcp_client

                report["mcp_tools"] = [
                    tool["name"] for tool in get_mcp_client(self.user_id).list_tools()
                ]
                report["ok"] = True
            except LifeOSError as error:
                report["ok"] = False
                report["error"] = {"code": error.code, "message": error.message}
        else:
            report["ok"] = True
        return report


def _truncate_arguments(arguments: Dict[str, Any]) -> Dict[str, Any]:
    trimmed: Dict[str, Any] = {}
    for key, value in arguments.items():
        if isinstance(value, str) and len(value) > 200:
            trimmed[key] = value[:200] + "…"
        else:
            trimmed[key] = value
    return trimmed
