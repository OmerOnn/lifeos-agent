"""LifeOS FastAPI application.

Channel-independent by design: this module exposes HTTP, but every behaviour
lives in a service (`ChatService`, `DailyBriefWorkflow`, `SyncService`) that
knows nothing about HTTP. A future WhatsApp webhook would be one more router
calling the same services. No WhatsApp integration exists in this repository.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Dict

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.app.agents.graph import LifeOSAgentGraph
from backend.app.api.deps import current_user_id
from backend.app.api.routers import auth as auth_router
from backend.app.api.routers import brief as brief_router
from backend.app.api.routers import chat as chat_router
from backend.app.api.routers import proposals as proposals_router
from backend.app.api.routers import sync as sync_router
from backend.app.api.routers import system as system_router
from backend.app.api.routers import tasks as tasks_router
from backend.app.core.config import get_settings
from backend.app.core.database import init_db
from backend.app.core.errors import LifeOSError, RateLimitedError
from backend.app.core.logging import configure_logging, get_logger
from backend.app.core.security import InMemoryRateLimiter
from backend.app.models.schemas import AskRequest, AskResponse

settings = get_settings()
configure_logging(settings.log_level)
logger = get_logger(__name__)

rate_limiter = InMemoryRateLimiter(settings.rate_limit_per_minute)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    version = init_db()
    logger.info("database ready", extra={"schema_version": version})
    if settings.enable_scheduler:
        from backend.app.services.scheduler import get_scheduler

        status = get_scheduler().start()
        logger.info(
            "scheduler startup", extra={"running": status["running"], "reason": status["reason"]}
        )
    yield
    if settings.enable_scheduler:
        from backend.app.services.scheduler import get_scheduler

        get_scheduler().shutdown()
    from backend.app.tools.mcp_client import shutdown_mcp_clients

    shutdown_mcp_clients()


app = FastAPI(
    title="LifeOS Agent API",
    version="1.0.0",
    description=(
        "Personal AI assistant over real Gmail and Google Calendar (read-only), with "
        "privacy-filtered LLM paths, tool tracing and human approval for actions."
    ),
    lifespan=lifespan,
)

# Strict CORS: an explicit origin list, never "*" together with credentials.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-LifeOS-Session"],
    max_age=600,
)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    """Per-process limiter. Documented hook for a shared limiter in production."""
    if settings.rate_limit_enabled and request.url.path not in {
        "/health",
        "/docs",
        "/openapi.json",
    }:
        client = request.client.host if request.client else "unknown"
        session = request.headers.get("X-LifeOS-Session") or request.cookies.get(
            settings.session_cookie_name, ""
        )
        try:
            rate_limiter.check(f"{client}:{session[:16]}")
        except RateLimitedError as error:
            return JSONResponse(status_code=error.http_status, content=error.to_dict())
    return await call_next(request)


# ------------------------------------------------------------ error handling
@app.exception_handler(LifeOSError)
async def lifeos_error_handler(_request: Request, exc: LifeOSError) -> JSONResponse:
    """Typed, safe errors. Messages are written to be shown to a user."""
    return JSONResponse(status_code=exc.http_status, content=exc.to_dict())


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "validation_error",
                "message": "The request body or query parameters are invalid.",
                "details": {
                    "fields": [
                        {"loc": [str(part) for part in err.get("loc", [])], "msg": err.get("msg")}
                        for err in exc.errors()[:10]
                    ]
                },
            }
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {"code": f"http_{exc.status_code}", "message": str(exc.detail), "details": {}}
        },
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Never leak a traceback or internal detail to a client."""
    logger.exception("unhandled error", extra={"type": exc.__class__.__name__})
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "internal_error",
                "message": "Something went wrong. Check the server logs.",
                "details": {},
            }
        },
    )


# ------------------------------------------------------------------- routers
app.include_router(system_router.router)
app.include_router(auth_router.router)
app.include_router(chat_router.router)
app.include_router(brief_router.router)
app.include_router(tasks_router.router)
app.include_router(proposals_router.router)
app.include_router(sync_router.router)


# ---------------------------------------------------------------- legacy ask
@app.post("/ask", response_model=AskResponse, tags=["chat"])
def ask(payload: AskRequest, user_id: str = Depends(current_user_id)) -> Dict[str, Any]:
    """One-shot question. Kept for compatibility; /chat is the real interface.

    Unlike v0.2, this now goes through the same supervisor routing and the same
    privacy sanitisation as /chat - it no longer hands raw retrieved text to
    the LLM.
    """
    return LifeOSAgentGraph(user_id).ask(payload.question, payload.top_k)
