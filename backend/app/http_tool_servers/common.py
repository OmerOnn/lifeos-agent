"""LifeOS HTTP tool bridge - a plain JSON-over-HTTP wrapper, NOT MCP.

This exists so the tool layer can be split across processes without requiring
the MCP SDK. It exposes `/health`, `/tools/list` and `POST /tools/call`, which
*resemble* MCP method names but are not the Model Context Protocol: there is no
JSON-RPC framing, no initialize handshake, no capability negotiation and no
notifications. Do not point an MCP client at it.

For real MCP, run `backend/app/mcp_servers/lifeos_server.py` (stdio) and set
LIFEOS_TOOL_MODE=mcp.

Every server built here serves tools straight out of `tools/registry.py`, so
the three surfaces cannot drift apart.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.app.core.config import get_settings
from backend.app.core.database import init_db
from backend.app.core.errors import LifeOSError, NotFoundError
from backend.app.core.logging import configure_logging, get_logger
from backend.app.providers.factory import resolve_data_mode
from backend.app.tools.registry import (
    ToolContext,
    describe_tools,
    get_spec,
    tools_for_service,
    validate_arguments,
)

PROTOCOL = "lifeos-http-tools/1"
logger = get_logger(__name__)


class ToolCallRequest(BaseModel):
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    user_id: Optional[str] = None
    data_mode: Optional[str] = None


def _resolve_user(requested: Optional[str]) -> str:
    """Trust boundary: these servers are meant to run on a private network.

    A caller may name the user it acts for; if it does not, we fall back to the
    local single-user identity. Bind them to 127.0.0.1 in any real deployment.
    """
    from backend.app.services.user_store import LOCAL_USER_ID, UserStore

    if requested:
        return requested
    UserStore().ensure_local_user()
    return LOCAL_USER_ID


def create_tool_server(name: str, service: str) -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title=f"LifeOS HTTP tool bridge - {service}",
        version="1.0.0",
        description=(
            "Plain JSON-over-HTTP tool endpoints. This is NOT the Model Context "
            "Protocol; see backend/app/mcp_servers/lifeos_server.py for real MCP."
        ),
    )
    init_db()
    specs = tools_for_service(service)

    @app.exception_handler(LifeOSError)
    async def _lifeos_error(_request: Request, exc: LifeOSError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "server": name,
            "service": service,
            "protocol": PROTOCOL,
            "is_mcp": False,
            "data_mode": settings.data_mode,
            "tools": sorted(specs),
        }

    @app.get("/tools/list")
    def list_tools() -> Dict[str, Any]:
        return {
            "server": name,
            "protocol": PROTOCOL,
            "is_mcp": False,
            "tools": describe_tools(sorted(specs)),
        }

    @app.post("/tools/call")
    def call_tool(payload: ToolCallRequest) -> Dict[str, Any]:
        if payload.name not in specs:
            raise NotFoundError(
                f"Unknown tool '{payload.name}' on the {service} server.",
                details={"available": sorted(specs)},
            )
        spec = get_spec(payload.name)
        arguments = validate_arguments(spec, dict(payload.arguments))
        context = ToolContext(
            user_id=_resolve_user(payload.user_id),
            data_mode=resolve_data_mode(payload.data_mode),
        )
        result = spec.handler(context, **arguments)
        logger.info("http tool call", extra={"tool": spec.name, "service": service})
        return {"server": name, "protocol": PROTOCOL, "tool": spec.name, "result": result}

    return app


def tool_names(service: str) -> List[str]:
    return sorted(tools_for_service(service))
