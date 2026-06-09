from __future__ import annotations

from typing import Any, Callable, Dict, List
from pydantic import BaseModel, Field
from fastapi import FastAPI, HTTPException


class ToolCallRequest(BaseModel):
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)


def create_tool_server(name: str, tools: Dict[str, Callable[..., Any]], descriptions: Dict[str, str]) -> FastAPI:
    app = FastAPI(title=f"LifeOS MCP HTTP Server - {name}", version="0.3.0")

    @app.get("/health")
    def health() -> Dict[str, str]:
        return {"status": "ok", "server": name}

    @app.get("/tools/list")
    def list_tools() -> Dict[str, List[Dict[str, str]]]:
        return {
            "server": name,
            "tools": [
                {"name": tool_name, "description": descriptions.get(tool_name, "")}
                for tool_name in sorted(tools.keys())
            ],
        }

    @app.post("/tools/call")
    def call_tool(payload: ToolCallRequest) -> Dict[str, Any]:
        if payload.name not in tools:
            raise HTTPException(status_code=404, detail=f"Unknown tool: {payload.name}")
        return {
            "server": name,
            "tool": payload.name,
            "result": tools[payload.name](**payload.arguments),
        }

    return app
