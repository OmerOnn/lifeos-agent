from __future__ import annotations

from pathlib import Path
from fastapi import FastAPI, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from backend.app.agents.graph import LifeOSAgentGraph
from backend.app.core.database import init_db
from backend.app.core.config import get_settings
from backend.app.models.schemas import AskRequest, AskResponse, DailyBrief, IngestRequest
from backend.app.services.ingestion import IngestionService
from backend.app.services.sql_store import SQLStore
from backend.app.services.vector_store import VectorStore

app = FastAPI(title="LifeOS Agent API", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()


@app.get("/health")
def health() -> dict[str, str]:
    settings = get_settings()
    return {"status": "ok", "service": "lifeos-agent", "mcp_mode": settings.mcp_mode}


@app.get("/mcp/status")
def mcp_status() -> dict[str, object]:
    settings = get_settings()
    return {
        "mode": settings.mcp_mode,
        "servers": {
            "gmail": settings.mcp_gmail_url,
            "calendar": settings.mcp_calendar_url,
            "tasks": settings.mcp_tasks_url,
            "documents": settings.mcp_documents_url,
        },
        "privacy": {
            "planner_use_summaries_only": settings.planner_use_summaries_only,
            "privacy_max_email_chars": settings.privacy_max_email_chars,
        },
    }


@app.post("/ingest")
def ingest(payload: IngestRequest) -> dict[str, int]:
    service = IngestionService()
    counts = {"emails": 0, "calendar_events": 0, "notes": 0}
    for email in payload.emails:
        service.ingest_email(email)
        counts["emails"] += 1
    for event in payload.calendar_events:
        service.ingest_calendar_event(event)
        counts["calendar_events"] += 1
    for index, note in enumerate(payload.notes):
        service.ingest_document_text(f"note_{index}.txt", note, source_type="note")
        counts["notes"] += 1
    return counts


@app.post("/ingest/sample")
def ingest_sample(reset: bool = True) -> dict[str, object]:
    if reset:
        SQLStore().reset_demo_data()
        VectorStore().reset()
    counts = IngestionService().ingest_sample_folder(Path("sample_data"))
    return {"message": "sample data ingested", "counts": counts}


@app.post("/upload/document")
async def upload_document(file: UploadFile = File(...)) -> dict[str, object]:
    raw = await file.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="ignore")
    ids = IngestionService().ingest_document_text(file.filename or "uploaded.txt", text, source_type="uploaded_document")
    return {"file_name": file.filename, "chunks": len(ids)}


@app.post("/ask", response_model=AskResponse)
def ask(payload: AskRequest) -> dict[str, object]:
    return LifeOSAgentGraph().ask(payload.question, payload.top_k)


@app.post("/brief", response_model=DailyBrief)
def daily_brief() -> dict[str, object]:
    return LifeOSAgentGraph().generate_daily_brief()


@app.post("/sync/today")
def sync_today(reset: bool = True) -> dict[str, object]:
    return LifeOSAgentGraph().sync_today_context(reset=reset)


@app.post("/brief/agentic", response_model=DailyBrief)
def agentic_daily_brief() -> dict[str, object]:
    return LifeOSAgentGraph().generate_agentic_daily_brief()


@app.get("/tasks")
def list_tasks() -> list[dict[str, object]]:
    return SQLStore().list_tasks(limit=50)
