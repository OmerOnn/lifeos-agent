"""Real MCP client: the backend talking to a real MCP server over stdio.

The official SDK is async and LifeOS's request path is sync, so this owns a
dedicated event loop on a background thread and keeps one initialized session
alive for the process. Calls are marshalled onto that loop with
`run_coroutine_threadsafe`.

Only used when LIFEOS_TOOL_MODE=mcp. If the SDK is not installed (it needs
Python 3.10+ and `pip install -r requirements-mcp.txt`) starting the client
raises a clear ConfigurationError - it does not quietly fall back.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
import threading
from typing import Any, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.core.errors import ConfigurationError, ToolExecutionError, ToolTimeoutError
from backend.app.core.logging import get_logger

logger = get_logger(__name__)

DEFAULT_SERVER_ARGS = ["-m", "backend.app.mcp_servers.lifeos_server"]


def _require_sdk():
    try:
        from mcp import ClientSession, StdioServerParameters  # noqa: F401
        from mcp.client.stdio import stdio_client  # noqa: F401
    except ImportError as exc:
        raise ConfigurationError(
            "LIFEOS_TOOL_MODE=mcp requires the official MCP SDK. "
            "Install it with: pip install -r requirements-mcp.txt (Python 3.10+)."
        ) from exc


class MCPStdioClient:
    """One long-lived MCP session over stdio, usable from sync code."""

    def __init__(
        self,
        user_id: str,
        command: Optional[str] = None,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        timeout: float = 30.0,
    ):
        settings = get_settings()
        self.user_id = user_id
        configured = (command or settings.mcp_server_command or "").strip()
        if configured:
            parts = shlex.split(configured)
            self.command, self.args = parts[0], parts[1:]
        else:
            self.command, self.args = sys.executable, list(args or DEFAULT_SERVER_ARGS)
        # The server acts for exactly this user; it ignores any user_id in arguments.
        self.env = {**os.environ, "LIFEOS_MCP_USER_ID": user_id, **(env or {})}
        self.timeout = timeout

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._session = None
        self._stack = None
        self._ready = threading.Event()
        self._start_error: Optional[BaseException] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            _require_sdk()
            self._ready.clear()
            self._start_error = None
            self._thread = threading.Thread(target=self._run_loop, name="lifeos-mcp", daemon=True)
            self._thread.start()
            if not self._ready.wait(timeout=self.timeout):
                raise ToolTimeoutError("Timed out starting the MCP stdio server.")
            if self._start_error is not None:
                raise ConfigurationError(
                    f"Could not start the MCP server "
                    f"({self._start_error.__class__.__name__}: {self._start_error})."
                )

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        except BaseException as exc:
            self._start_error = exc
            self._ready.set()
        finally:
            try:
                loop.close()
            except Exception:
                pass

    async def _serve(self) -> None:
        from contextlib import AsyncExitStack

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self._closing = asyncio.Event()
        async with AsyncExitStack() as stack:
            params = StdioServerParameters(command=self.command, args=self.args, env=self.env)
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._session = session
            self._stack = stack
            logger.info(
                "mcp session initialized", extra={"command": self.command, "args": self.args}
            )
            self._ready.set()
            await self._closing.wait()
        self._session = None

    def close(self) -> None:
        if self._loop and self._session is not None:
            try:
                self._loop.call_soon_threadsafe(self._closing.set)
            except RuntimeError:
                pass
        if self._thread:
            self._thread.join(timeout=5)
        self._session = None

    # ------------------------------------------------------------------ calls
    def _run(self, coro, timeout: float):
        if self._loop is None or self._session is None:
            raise ToolExecutionError("MCP session is not running.")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout)
        except TimeoutError as exc:
            future.cancel()
            raise ToolTimeoutError(f"MCP call exceeded {timeout}s.") from exc

    def list_tools(self, timeout: Optional[float] = None) -> List[Dict[str, Any]]:
        self.start()
        result = self._run(self._session.list_tools(), timeout or self.timeout)
        return [
            {
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": getattr(tool, "inputSchema", None) or {},
            }
            for tool in result.tools
        ]

    def call_tool(
        self, name: str, arguments: Dict[str, Any], timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        self.start()
        effective = timeout or self.timeout
        result = self._run(self._session.call_tool(name, arguments or {}), effective)
        return _unwrap_result(name, result)


def _unwrap_result(name: str, result: Any) -> Dict[str, Any]:
    if getattr(result, "is_error", False):
        raise ToolExecutionError(
            f"MCP tool {name} reported an error.",
            details={"content": _content_text(result)[:400]},
        )
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        # MCPServer wraps non-dict returns under "result".
        return structured.get("result", structured) if set(structured) == {"result"} else structured
    text = _content_text(result)
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ToolExecutionError(
            f"MCP tool {name} returned non-JSON content.", details={"preview": text[:200]}
        ) from exc
    return parsed if isinstance(parsed, dict) else {"items": parsed, "count": len(parsed)}


def _content_text(result: Any) -> str:
    pieces = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            pieces.append(text)
    return "\n".join(pieces)


_CLIENTS: Dict[str, MCPStdioClient] = {}
_CLIENT_LOCK = threading.Lock()


def get_mcp_client(user_id: str) -> MCPStdioClient:
    """One long-lived stdio server *per user*.

    Keyed by user because the server derives identity from its environment, so
    sharing a single process between users would break isolation.
    """
    with _CLIENT_LOCK:
        client = _CLIENTS.get(user_id)
        if client is None:
            client = MCPStdioClient(user_id, timeout=get_settings().tool_timeout_seconds + 10)
            _CLIENTS[user_id] = client
        return client


def shutdown_mcp_clients() -> None:
    with _CLIENT_LOCK:
        for client in list(_CLIENTS.values()):
            try:
                client.close()
            except Exception:
                pass
        _CLIENTS.clear()
