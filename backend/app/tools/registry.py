"""The canonical LifeOS tool catalogue.

One definition, three surfaces:
  1. in-process execution (`ToolHub` in internal mode);
  2. the real MCP server (`backend/app/mcp_servers/lifeos_server.py`);
  3. the LifeOS HTTP tool bridge (`backend/app/http_tool_servers/`).

Adding a tool here exposes it everywhere, which is what stops the three from
drifting apart the way they used to.

`read_only=False` marks tools that write to LifeOS's *own* SQLite. No tool in
this registry can write to Gmail or Google Calendar - the OAuth scopes make
that impossible, not just the code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.core.errors import ValidationError


@dataclass
class ToolContext:
    """Everything a handler is allowed to know about the caller."""

    user_id: str
    data_mode: str
    trace: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class ToolSpec:
    name: str
    service: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[..., Dict[str, Any]]
    read_only: bool = True
    requires_google: bool = False


# --------------------------------------------------------------------- Gmail
def _email_provider(ctx: ToolContext):
    from backend.app.providers.factory import get_email_provider

    return get_email_provider(ctx.user_id, ctx.data_mode)


def _persist_emails(ctx: ToolContext, items: List[Dict[str, Any]]) -> int:
    """Read-through cache: whatever LifeOS reads, LifeOS remembers.

    Upserts are keyed on the provider message id, so this is idempotent.
    """
    if not items:
        return 0
    from backend.app.services.ingestion import IngestionService

    result = IngestionService().index_emails(ctx.user_id, items)
    return int(result["total"])


def gmail_search_emails(
    ctx: ToolContext,
    query: str = "newer_than:3d",
    limit: int = 20,
    page_token: Optional[str] = None,
) -> Dict[str, Any]:
    result = _email_provider(ctx).search_messages(query=query, limit=limit, page_token=page_token)
    result["persisted"] = _persist_emails(ctx, result["items"])
    return result


def gmail_get_recent_emails(ctx: ToolContext, limit: int = 20, days: int = 3) -> Dict[str, Any]:
    result = _email_provider(ctx).get_recent_messages(limit=limit, days=days)
    result["persisted"] = _persist_emails(ctx, result["items"])
    return result


def gmail_get_unread_emails(ctx: ToolContext, limit: int = 20) -> Dict[str, Any]:
    result = _email_provider(ctx).get_unread_messages(limit=limit)
    result["persisted"] = _persist_emails(ctx, result["items"])
    return result


def gmail_find_action_emails(ctx: ToolContext, limit: int = 20, days: int = 5) -> Dict[str, Any]:
    result = _email_provider(ctx).find_action_messages(limit=limit, days=days)
    result["persisted"] = _persist_emails(ctx, result["items"])
    return result


def gmail_get_email(ctx: ToolContext, message_id: str) -> Dict[str, Any]:
    if not message_id:
        raise ValidationError("gmail.get_email requires a message_id.")
    email = _email_provider(ctx).get_message(message_id)
    _persist_emails(ctx, [email])
    return {"items": [email], "count": 1, "provider": email.get("provider")}


# ------------------------------------------------------------------ Calendar
def _calendar_provider(ctx: ToolContext):
    from backend.app.providers.factory import get_calendar_provider

    return get_calendar_provider(ctx.user_id, ctx.data_mode)


def _persist_events(ctx: ToolContext, items: List[Dict[str, Any]]) -> int:
    if not items:
        return 0
    from backend.app.services.ingestion import IngestionService

    return int(IngestionService().index_events(ctx.user_id, items)["total"])


def calendar_get_today_events(
    ctx: ToolContext, date: Optional[str] = None, limit: int = 50
) -> Dict[str, Any]:
    result = _calendar_provider(ctx).get_events_for_date(date=date, limit=limit)
    result["persisted"] = _persist_events(ctx, result["items"])
    return result


def calendar_get_events(
    ctx: ToolContext,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 50,
) -> Dict[str, Any]:
    from backend.app.services import timeutils

    tz = timeutils.user_timezone()
    time_min, time_max = timeutils.range_bounds_utc(start_date, end_date, tz)
    result = _calendar_provider(ctx).list_events(
        time_min_utc=time_min, time_max_utc=time_max, limit=limit
    )
    result["persisted"] = _persist_events(ctx, result["items"])
    return result


def calendar_get_upcoming_events(
    ctx: ToolContext, days: int = 7, limit: int = 50
) -> Dict[str, Any]:
    result = _calendar_provider(ctx).get_upcoming_events(days=days, limit=limit)
    result["persisted"] = _persist_events(ctx, result["items"])
    return result


def calendar_find_free_slots(
    ctx: ToolContext, date: Optional[str] = None, min_minutes: int = 30
) -> Dict[str, Any]:
    from backend.app.services.scheduling import compute_free_slots

    events = _calendar_provider(ctx).get_events_for_date(date=date)["items"]
    slots = compute_free_slots(events, date=date, min_minutes=min_minutes)
    settings = get_settings()
    return {
        "items": slots,
        "count": len(slots),
        "date": date or "today",
        "timezone": settings.user_timezone,
        "working_hours": f"{settings.working_hours_start}-{settings.working_hours_end}",
        "busy_events": len(events),
    }


# --------------------------------------------------------------------- Tasks
def tasks_get_open_tasks(ctx: ToolContext, limit: int = 50) -> Dict[str, Any]:
    from backend.app.services.sql_store import SQLStore

    items = SQLStore().list_tasks(ctx.user_id, status="open", limit=limit)
    return {"items": items, "count": len(items), "status_filter": "open"}


def tasks_get_tasks(
    ctx: ToolContext, status: Optional[str] = "open", limit: int = 50
) -> Dict[str, Any]:
    from backend.app.services.sql_store import SQLStore

    if status not in (None, "", "all", "open", "completed", "dismissed"):
        raise ValidationError("status must be one of: open, completed, dismissed, all.")
    normalized = None if status in ("all", "", None) else status
    items = SQLStore().list_tasks(ctx.user_id, status=normalized, limit=limit)
    return {"items": items, "count": len(items), "status_filter": status or "all"}


def tasks_create_task(
    ctx: ToolContext,
    title: str,
    due_date: Optional[str] = None,
    priority: str = "medium",
    reason: Optional[str] = None,
    source_type: str = "manual",
    source_id: Optional[str] = None,
    estimated_minutes: Optional[int] = None,
) -> Dict[str, Any]:
    from backend.app.services.sql_store import SQLStore

    if not (title or "").strip():
        raise ValidationError("A task needs a title.")
    task_id, created = SQLStore().upsert_task(
        user_id=ctx.user_id,
        title=title.strip(),
        due_date=due_date,
        priority=priority,
        source_type=source_type,
        source_id=source_id,
        reason=reason,
        estimated_minutes=estimated_minutes,
    )
    return {
        "items": [{"id": task_id, "title": title, "created": created}],
        "count": 1,
        "created": created,
    }


def tasks_update_task_status(ctx: ToolContext, task_id: int, status: str) -> Dict[str, Any]:
    from backend.app.services.sql_store import SQLStore

    if status not in {"open", "completed", "dismissed"}:
        raise ValidationError("status must be open, completed or dismissed.")
    task = SQLStore().update_task(ctx.user_id, int(task_id), status=status)
    if not task:
        raise ValidationError(f"No task {task_id} for this user.")
    return {"items": [task], "count": 1}


# ----------------------------------------------------------------- Documents
def documents_search(
    ctx: ToolContext, query: str, top_k: int = 5, source_types: Optional[List[str]] = None
) -> Dict[str, Any]:
    from backend.app.services.reranker import SimpleReRanker
    from backend.app.services.vector_store import VectorStore

    if not (query or "").strip():
        raise ValidationError("documents.search_documents requires a query.")
    candidates = VectorStore().search(
        query, user_id=ctx.user_id, top_k=max(top_k * 3, top_k), source_types=source_types
    )
    items = SimpleReRanker().rerank(query, candidates, top_k=top_k)
    return {"items": items, "count": len(items), "query": query}


def documents_list(ctx: ToolContext, limit: int = 50) -> Dict[str, Any]:
    from backend.app.services.sql_store import SQLStore

    items = SQLStore().list_documents(ctx.user_id, limit=limit)
    return {"items": items, "count": len(items)}


# ------------------------------------------------------------------ registry
def _schema(properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


_STR = {"type": "string"}
_INT = {"type": "integer"}


TOOL_SPECS: Dict[str, ToolSpec] = {
    spec.name: spec
    for spec in [
        ToolSpec(
            name="gmail.search_emails",
            service="gmail",
            description="Search the connected mailbox with a Gmail query string "
            "(e.g. 'from:daniel newer_than:7d', 'is:unread'). Returns parsed messages.",
            input_schema=_schema({"query": _STR, "limit": _INT, "page_token": _STR}, ["query"]),
            handler=gmail_search_emails,
            requires_google=True,
        ),
        ToolSpec(
            name="gmail.get_recent_emails",
            service="gmail",
            description="Recent messages from the last N days.",
            input_schema=_schema({"limit": _INT, "days": _INT}),
            handler=gmail_get_recent_emails,
            requires_google=True,
        ),
        ToolSpec(
            name="gmail.get_unread_emails",
            service="gmail",
            description="Unread messages in the mailbox.",
            input_schema=_schema({"limit": _INT}),
            handler=gmail_get_unread_emails,
            requires_google=True,
        ),
        ToolSpec(
            name="gmail.find_action_emails",
            service="gmail",
            description="Recent messages that look like they need a human action.",
            input_schema=_schema({"limit": _INT, "days": _INT}),
            handler=gmail_find_action_emails,
            requires_google=True,
        ),
        ToolSpec(
            name="gmail.get_email",
            service="gmail",
            description="Fetch one message by its provider message id.",
            input_schema=_schema({"message_id": _STR}, ["message_id"]),
            handler=gmail_get_email,
            requires_google=True,
        ),
        ToolSpec(
            name="calendar.get_today_events",
            service="calendar",
            description="Events for one day in the user's timezone. `date` accepts "
            "YYYY-MM-DD, 'today' or 'tomorrow'.",
            input_schema=_schema({"date": _STR, "limit": _INT}),
            handler=calendar_get_today_events,
            requires_google=True,
        ),
        ToolSpec(
            name="calendar.get_events",
            service="calendar",
            description="Events across a date range (inclusive), expanded from recurring series.",
            input_schema=_schema({"start_date": _STR, "end_date": _STR, "limit": _INT}),
            handler=calendar_get_events,
            requires_google=True,
        ),
        ToolSpec(
            name="calendar.get_upcoming_events",
            service="calendar",
            description="Events from now through the next N days.",
            input_schema=_schema({"days": _INT, "limit": _INT}),
            handler=calendar_get_upcoming_events,
            requires_google=True,
        ),
        ToolSpec(
            name="calendar.find_free_slots",
            service="calendar",
            description="Free working-hours windows on a date, computed from real events.",
            input_schema=_schema({"date": _STR, "min_minutes": _INT}),
            handler=calendar_find_free_slots,
            requires_google=True,
        ),
        ToolSpec(
            name="tasks.get_open_tasks",
            service="tasks",
            description="Open LifeOS tasks only (completed and dismissed are excluded).",
            input_schema=_schema({"limit": _INT}),
            handler=tasks_get_open_tasks,
        ),
        ToolSpec(
            name="tasks.get_tasks",
            service="tasks",
            description="LifeOS tasks filtered by status: open, completed, dismissed or all.",
            input_schema=_schema({"status": _STR, "limit": _INT}),
            handler=tasks_get_tasks,
        ),
        ToolSpec(
            name="tasks.create_task",
            service="tasks",
            description="Create a LifeOS-internal task (deduplicated). Does not touch Google.",
            input_schema=_schema(
                {
                    "title": _STR,
                    "due_date": _STR,
                    "priority": _STR,
                    "reason": _STR,
                    "source_type": _STR,
                    "source_id": _STR,
                    "estimated_minutes": _INT,
                },
                ["title"],
            ),
            handler=tasks_create_task,
            read_only=False,
        ),
        ToolSpec(
            name="tasks.update_task_status",
            service="tasks",
            description="Set a LifeOS task to open, completed or dismissed.",
            input_schema=_schema({"task_id": _INT, "status": _STR}, ["task_id", "status"]),
            handler=tasks_update_task_status,
            read_only=False,
        ),
        ToolSpec(
            name="documents.search_documents",
            service="documents",
            description="Semantic search over the user's indexed emails, events, documents and notes.",
            input_schema=_schema(
                {"query": _STR, "top_k": _INT, "source_types": {"type": "array", "items": _STR}},
                ["query"],
            ),
            handler=documents_search,
        ),
        ToolSpec(
            name="documents.list_documents",
            service="documents",
            description="List indexed documents and notes for the user.",
            input_schema=_schema({"limit": _INT}),
            handler=documents_list,
        ),
    ]
}

READ_ONLY_TOOLS: List[str] = [name for name, spec in TOOL_SPECS.items() if spec.read_only]
ALL_TOOL_NAMES: List[str] = sorted(TOOL_SPECS)


def get_spec(name: str) -> ToolSpec:
    spec = TOOL_SPECS.get(name)
    if spec is None:
        raise ValidationError(f"Unknown tool: {name}")
    return spec


def tools_for_service(service: str) -> Dict[str, ToolSpec]:
    return {name: spec for name, spec in TOOL_SPECS.items() if spec.service == service}


def describe_tools(names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Catalogue as plain JSON - used by /tools, the MCP server and the router."""
    selected = names or ALL_TOOL_NAMES
    return [
        {
            "name": spec.name,
            "service": spec.service,
            "description": spec.description,
            "input_schema": spec.input_schema,
            "read_only": spec.read_only,
            "requires_google": spec.requires_google,
        }
        for spec in (TOOL_SPECS[name] for name in selected if name in TOOL_SPECS)
    ]


def validate_arguments(spec: ToolSpec, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Small hand-rolled validator: reject unknown keys, coerce ints, check required.

    Keeping this strict is a security control, not just hygiene: it is what
    stops a model-produced argument dict from reaching a handler with fields it
    was never meant to accept.
    """
    schema = spec.input_schema
    properties: Dict[str, Any] = schema.get("properties", {})
    unknown = set(arguments) - set(properties)
    if unknown:
        raise ValidationError(
            f"{spec.name} received unsupported argument(s): {sorted(unknown)}",
            details={"allowed": sorted(properties)},
        )
    missing = [key for key in schema.get("required", []) if arguments.get(key) in (None, "")]
    if missing:
        raise ValidationError(f"{spec.name} is missing required argument(s): {missing}")

    cleaned: Dict[str, Any] = {}
    for key, value in arguments.items():
        if value is None:
            continue
        expected = properties[key].get("type")
        if expected == "integer":
            try:
                cleaned[key] = int(value)
            except (TypeError, ValueError) as exc:
                raise ValidationError(f"{spec.name}.{key} must be an integer.") from exc
        elif expected == "string":
            cleaned[key] = str(value)
        elif expected == "array":
            if not isinstance(value, list | tuple):
                raise ValidationError(f"{spec.name}.{key} must be an array.")
            cleaned[key] = [str(item) for item in value]
        else:
            cleaned[key] = value
    return cleaned
