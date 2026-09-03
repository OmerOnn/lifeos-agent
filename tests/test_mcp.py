"""MCP integration and the honest labelling of the HTTP tool bridge."""

from __future__ import annotations

import asyncio

import pytest

from backend.app.tools.registry import ALL_TOOL_NAMES, TOOL_SPECS

mcp = pytest.importorskip("mcp", reason="the official MCP SDK is optional (requirements-mcp.txt)")


# ------------------------------------------------------------ server surface
def test_server_exposes_every_registry_tool():
    from backend.app.mcp_servers.lifeos_server import _on_list_tools

    result = asyncio.run(_on_list_tools(None, None))
    assert {tool.name for tool in result.tools} == set(ALL_TOOL_NAMES)
    for tool in result.tools:
        assert tool.description
        assert tool.input_schema["type"] == "object"


def test_read_only_tools_are_annotated_as_such():
    from backend.app.mcp_servers.lifeos_server import _on_list_tools

    result = asyncio.run(_on_list_tools(None, None))
    for tool in result.tools:
        assert tool.annotations.read_only_hint is TOOL_SPECS[tool.name].read_only
        assert tool.annotations.destructive_hint is False


def test_call_tool_returns_structured_content(user_id, demo_mode, monkeypatch):
    import mcp.types as types

    from backend.app.mcp_servers.lifeos_server import _on_call_tool

    monkeypatch.setenv("LIFEOS_MCP_USER_ID", user_id)
    params = types.CallToolRequestParams(name="tasks.get_open_tasks", arguments={"limit": 5})
    result = asyncio.run(_on_call_tool(None, params))
    assert result.is_error is not True
    assert result.structured_content["count"] == 0
    assert result.content[0].text


def test_call_tool_reports_errors_as_structured_mcp_errors(user_id, google_mode, monkeypatch):
    import mcp.types as types

    from backend.app.mcp_servers.lifeos_server import _on_call_tool

    monkeypatch.setenv("LIFEOS_MCP_USER_ID", user_id)
    params = types.CallToolRequestParams(name="gmail.get_recent_emails", arguments={"limit": 3})
    result = asyncio.run(_on_call_tool(None, params))
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "google_not_connected"


def test_client_supplied_identity_is_ignored(user_id, second_user_id, demo_mode, monkeypatch):
    """A client must not be able to choose whose mailbox it reads."""
    import mcp.types as types

    from backend.app.mcp_servers.lifeos_server import _on_call_tool
    from backend.app.services.sql_store import SQLStore

    SQLStore().upsert_task(
        user_id=second_user_id, title="other user task", source_type="manual", source_id="x"
    )
    monkeypatch.setenv("LIFEOS_MCP_USER_ID", user_id)
    params = types.CallToolRequestParams(
        name="tasks.get_open_tasks", arguments={"limit": 5, "user_id": second_user_id}
    )
    result = asyncio.run(_on_call_tool(None, params))
    assert result.is_error is not True
    assert result.structured_content["count"] == 0  # the injected user_id was dropped


def test_unknown_tool_is_a_structured_error():
    import mcp.types as types

    from backend.app.mcp_servers.lifeos_server import _on_call_tool

    params = types.CallToolRequestParams(name="gmail.nuke_everything", arguments={})
    result = asyncio.run(_on_call_tool(None, params))
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "validation_error"


# ------------------------------------------------------- real stdio round-trip
@pytest.mark.slow
def test_backend_can_drive_the_server_over_real_stdio(user_id, demo_mode):
    """End-to-end MCP: spawn the server, initialize, list tools, call one."""
    from backend.app.tools.mcp_client import MCPStdioClient

    client = MCPStdioClient(user_id, timeout=60)
    try:
        client.start()
        names = {tool["name"] for tool in client.list_tools()}
        assert "calendar.get_today_events" in names
        assert names == set(ALL_TOOL_NAMES)

        payload = client.call_tool("tasks.get_open_tasks", {"limit": 5})
        assert payload["count"] == 0
        assert isinstance(payload["items"], list)
    finally:
        client.close()


@pytest.mark.slow
def test_tool_hub_in_mcp_mode_uses_the_real_protocol(user_id, demo_mode, monkeypatch):
    from backend.app.tools.mcp_client import shutdown_mcp_clients
    from backend.app.tools.tool_hub import ToolHub

    monkeypatch.setenv("LIFEOS_TOOL_MODE", "mcp")
    try:
        result = ToolHub(user_id, execution_mode="mcp").call(
            "calendar.get_today_events", {"date": "today"}
        )
        assert result["ok"] is True
        assert result["execution_mode"] == "mcp"
        assert isinstance(result["items"], list)
    finally:
        shutdown_mcp_clients()


def test_mcp_client_is_keyed_per_user(user_id, second_user_id):
    from backend.app.tools.mcp_client import get_mcp_client, shutdown_mcp_clients

    try:
        first = get_mcp_client(user_id)
        second = get_mcp_client(second_user_id)
        assert first is not second
        assert first is get_mcp_client(user_id)
        assert first.env["LIFEOS_MCP_USER_ID"] == user_id
        assert second.env["LIFEOS_MCP_USER_ID"] == second_user_id
    finally:
        shutdown_mcp_clients()


# ------------------------------------------------------------ http tool bridge
def test_http_bridge_does_not_claim_to_be_mcp():
    from fastapi.testclient import TestClient

    from backend.app.http_tool_servers.gmail_server import app

    with TestClient(app) as client:
        health = client.get("/health").json()
        assert health["is_mcp"] is False
        assert health["protocol"] == "lifeos-http-tools/1"

        listing = client.get("/tools/list").json()
        assert listing["is_mcp"] is False
        assert {tool["name"] for tool in listing["tools"]} == {
            name for name, spec in TOOL_SPECS.items() if spec.service == "gmail"
        }


def test_http_bridge_serves_registry_tools(user_id, demo_mode):
    from fastapi.testclient import TestClient

    from backend.app.http_tool_servers.tasks_server import app

    with TestClient(app) as client:
        response = client.post(
            "/tools/call",
            json={"name": "tasks.get_open_tasks", "arguments": {"limit": 5}, "user_id": user_id},
        )
        assert response.status_code == 200
        assert response.json()["result"]["count"] == 0


def test_http_bridge_returns_structured_errors(user_id):
    from fastapi.testclient import TestClient

    from backend.app.http_tool_servers.tasks_server import app

    with TestClient(app) as client:
        response = client.post(
            "/tools/call", json={"name": "gmail.search_emails", "arguments": {}, "user_id": user_id}
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


def test_tool_hub_http_mode_errors_when_the_server_is_down(user_id, demo_mode, monkeypatch):
    """An unreachable tool server is an error, never silent demo data."""
    from backend.app.tools.tool_hub import ToolHub

    hub = ToolHub(user_id, execution_mode="http")
    monkeypatch.setattr(hub.settings, "http_tools_tasks_url", "http://127.0.0.1:9")
    monkeypatch.setattr(hub.settings, "tool_max_retries", 0)
    result = hub.call("tasks.get_open_tasks", {"limit": 5})

    assert result["ok"] is False
    assert result["error"]["code"] in {"tool_execution_error", "tool_timeout"}
    assert result["items"] == []
    assert result["execution_mode"] == "http"
