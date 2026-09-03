"""LifeOS MCP server - the real Model Context Protocol, over stdio.

This is a genuine MCP server built on the official SDK's low-level `Server`:
it speaks the protocol (initialize / tools/list / tools/call) and is usable by
any MCP client, including Claude Desktop (see mcp_config/claude_desktop_example.json)
and LifeOS itself when LIFEOS_TOOL_MODE=mcp.

Tools come straight from `backend.app.tools.registry`, so there is exactly one
tool definition shared by the in-process path, this server, and the HTTP bridge.

Identity: the process acts for exactly ONE user, taken from LIFEOS_MCP_USER_ID
(default: the local single-user identity). A `user_id` supplied in tool
arguments is ignored - a client must not be able to pick whose mail it reads.

Run it:
    LIFEOS_MCP_USER_ID=local-user python -m backend.app.mcp_servers.lifeos_server
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from backend.app.core.database import init_db
from backend.app.core.errors import LifeOSError
from backend.app.providers.factory import resolve_data_mode
from backend.app.tools.registry import TOOL_SPECS, ToolContext, get_spec, validate_arguments

SERVER_NAME = "lifeos"
SERVER_VERSION = "1.0.0"

INSTRUCTIONS = (
    "LifeOS personal-assistant tools: read Gmail and Google Calendar (read-only), "
    "search indexed documents, and manage LifeOS-internal tasks. "
    "Nothing here can send mail or modify a Google Calendar."
)


def _user_id() -> str:
    from backend.app.services.user_store import LOCAL_USER_ID, UserStore

    configured = os.environ.get("LIFEOS_MCP_USER_ID", "").strip()
    if configured:
        return configured
    UserStore().ensure_local_user()
    return LOCAL_USER_ID


async def _on_list_tools(_context: Any, _params: Any) -> types.ListToolsResult:
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name=spec.name,
                description=spec.description,
                input_schema=spec.input_schema,
                annotations=types.ToolAnnotations(
                    read_only_hint=spec.read_only,
                    destructive_hint=False,
                    open_world_hint=spec.requires_google,
                ),
            )
            for spec in TOOL_SPECS.values()
        ]
    )


def _error_result(code: str, message: str, details: Any = None) -> types.CallToolResult:
    payload = {"error": {"code": code, "message": message, "details": details or {}}}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structured_content=payload,
        is_error=True,
    )


async def _on_call_tool(_context: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
    arguments = dict(params.arguments or {})
    # Identity is server-side only.
    arguments.pop("user_id", None)
    arguments.pop("data_mode", None)
    try:
        spec = get_spec(params.name)
        cleaned = validate_arguments(spec, arguments)
        context = ToolContext(user_id=_user_id(), data_mode=resolve_data_mode())
        # Registry handlers are sync and I/O bound; keep the event loop free.
        payload = await asyncio.to_thread(spec.handler, context, **cleaned)
    except LifeOSError as error:
        return _error_result(error.code, error.message, error.details)
    except Exception as exc:  # pragma: no cover - defensive
        return _error_result(
            "tool_execution_error", f"{params.name} failed: {exc.__class__.__name__}"
        )

    text = json.dumps(payload, ensure_ascii=False, default=str)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=payload if isinstance(payload, dict) else {"result": payload},
    )


def build_server() -> Server:
    return Server(
        SERVER_NAME,
        version=SERVER_VERSION,
        instructions=INSTRUCTIONS,
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
    )


async def _main() -> None:
    init_db()
    server = build_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
