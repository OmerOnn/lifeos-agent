# LifeOS — Agentic Daily Planning Assistant

LifeOS is an AI-powered daily planning assistant that turns emails, calendar events, tasks, and documents into a clear, actionable daily plan.

The project demonstrates a practical AI engineering architecture that combines multi-agent orchestration, RAG, vector search, SQL state management, privacy-aware summarization, and MCP-style external tool servers.

> Current status: Personal AI Engineering portfolio project — in progress.  
> The system currently works locally with sample/mock data and MCP-style HTTP tool servers. Real Gmail / Google Calendar OAuth integration is planned.

---

## Why LifeOS?

Most people do not suffer from lack of information. They suffer from scattered information.

Important tasks are hidden across:

- emails
- calendar events
- documents
- notes
- reminders
- unfinished tasks

LifeOS helps answer one simple question:

> What do I need to focus on today, and why?

The assistant collects context from different sources, filters irrelevant information, summarizes sensitive content before sending it to the LLM, searches related documents using RAG, and generates a daily plan.

---

## Main Features

### Agentic Daily Planning

LifeOS includes an agentic workflow that collects and combines information from multiple sources:

- Gmail-style email agent
- Calendar agent
- Task agent
- Document retrieval agent
- Privacy and summarization agent
- LLM planner agent

The user can ask for a daily plan, and the system produces:

- top priorities
- suggested schedule
- important emails
- detected tasks
- draft reply suggestions
- related documents
- agent trace
- retrieval trace

---

### Privacy-Aware Summarization

Before sending context to the LLM, LifeOS applies a privacy and token-saving pipeline.

The pipeline:

- filters low-value emails such as newsletters or promotions
- removes URLs
- redacts phone numbers
- redacts OTP / verification codes
- redacts credit-card-like numbers
- redacts long identifiers
- shortens long texts
- converts raw emails into compact summaries

Instead of sending the full raw email body to the LLM, the planner receives compact structured summaries such as:

```json
{
  "sender": "daniel@example.com",
  "subject": "Signed form needed",
  "summary": "Daniel asks for the signed form before Friday.",
  "requires_action": true,
  "priority": "high",
  "detected_deadline": "Friday",
  "suggested_action": "Send the requested document"
}
```

This reduces token usage and avoids exposing unnecessary raw sensitive content to the LLM.

---

### RAG and Vector Search

LifeOS uses a vector database to search over unstructured information such as:

- documents
- notes
- email summaries
- calendar descriptions
- uploaded text files

The current implementation uses Chroma as the local vector database.

The RAG pipeline includes:

1. text ingestion
2. chunking
3. local embeddings
4. vector search
5. simple reranking
6. retrieval trace
7. answer generation

---

### SQL State Management

Structured information is stored in SQLite, including:

- emails
- calendar events
- tasks
- draft replies
- documents metadata

This separates semantic memory from operational state:

- Vector DB: semantic retrieval and document search
- SQLite: tasks, events, email summaries, draft replies, and system state

---

### MCP-Style Tool Servers

LifeOS includes MCP-style HTTP tool servers that run separately from the main backend.

Available tool servers:

- Gmail tool server
- Calendar tool server
- Tasks tool server
- Documents tool server

Each server exposes:

```text
GET  /health
GET  /tools/list
POST /tools/call
```

This allows the main agent backend to communicate with external tools through a clean tool-calling interface.

In the current version, these servers use sample/mock data. In future versions, they can be replaced with real integrations such as Gmail API, Google Calendar API, Google Drive, Todoist, Notion, or other external tools.

---

## Architecture

```text
User
 |
 v
Streamlit Frontend
 |
 v
FastAPI Backend
 |
 v
LifeOS Agent Graph
 |
 |--- Gmail Agent
 |       |--- Gmail MCP-style HTTP Tool Server
 |
 |--- Calendar Agent
 |       |--- Calendar MCP-style HTTP Tool Server
 |
 |--- Task Agent
 |       |--- Tasks MCP-style HTTP Tool Server
 |
 |--- Document Agent
 |       |--- Documents MCP-style HTTP Tool Server
 |       |--- Chroma Vector DB
 |
 |--- Privacy / Summarizer Agent
 |       |--- filtering
 |       |--- redaction
 |       |--- token reduction
 |
 |--- Planner Agent
         |--- LLM-based daily plan generation
```

---

## Tech Stack

### Backend

- Python
- FastAPI
- SQLite
- ChromaDB
- LangGraph-style agent orchestration
- Pydantic
- Uvicorn

### Frontend

- Streamlit

### AI / Retrieval

- LLM service layer
- RAG pipeline
- Chroma vector database
- local embedding fallback
- simple reranker
- privacy-aware summarization

### Tooling

- MCP-style HTTP tool servers
- dotenv configuration
- sample data for local development

---

## Project Structure

```text
lifeos-agent/
│
├── backend/
│   └── app/
│       ├── agents/
│       │   └── graph.py
│       │
│       ├── core/
│       │   ├── config.py
│       │   └── database.py
│       │
│       ├── mcp_http_servers/
│       │   ├── gmail_http_server.py
│       │   ├── calendar_http_server.py
│       │   ├── tasks_http_server.py
│       │   ├── documents_http_server.py
│       │   └── common.py
│       │
│       ├── models/
│       │   └── schemas.py
│       │
│       ├── services/
│       │   ├── ingestion.py
│       │   ├── llm.py
│       │   ├── privacy.py
│       │   ├── vector_store.py
│       │   ├── sql_store.py
│       │   ├── embeddings.py
│       │   ├── reranker.py
│       │   ├── chunker.py
│       │   └── planner.py
│       │
│       ├── tools/
│       │   └── mcp_tool_hub.py
│       │
│       └── main.py
│
├── frontend/
│   └── streamlit_app.py
│
├── sample_data/
│   ├── emails.json
│   ├── calendar.json
│   ├── documents/
│   └── notes/
│
├── scripts/
│   ├── run_mcp_http_gmail.sh
│   ├── run_mcp_http_calendar.sh
│   ├── run_mcp_http_tasks.sh
│   └── run_mcp_http_documents.sh
│
├── data/
│   ├── lifeos.db
│   └── chroma/
│
├── requirements.txt
└── README.md
```

---

## Running the Project Locally

### 1. Clone the repository

```bash
git clone <your-repository-url>
cd lifeos-agent
```

If you are running the project before uploading it to GitHub, simply open the local project folder:

```bash
cd ~/personal_projects/lifeos-agent
```

---

### 2. Create a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
```

---

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

---

### 4. Run the backend

In the first terminal:

```bash
uvicorn backend.app.main:app --port 8000
```

Check that the backend is running:

```text
http://127.0.0.1:8000/health
```

Expected response:

```json
{
  "status": "ok",
  "service": "lifeos-agent"
}
```

---

### 5. Run the frontend

In a second terminal:

```bash
cd ~/personal_projects/lifeos-agent
source .venv/bin/activate
streamlit run frontend/streamlit_app.py
```

Open:

```text
http://127.0.0.1:8501
```

---

## Running with MCP-Style HTTP Tool Servers

LifeOS can run in two modes:

```text
internal
http
```

### Internal Mode

Agents call internal Python tools directly.

This is the simplest mode and works without running the external tool servers.

---

### HTTP MCP-Style Mode

Agents call external HTTP tool servers.

Create a `.env` file in the project root:

```env
LIFEOS_MCP_MODE=http
LIFEOS_MCP_GMAIL_URL=http://127.0.0.1:8101
LIFEOS_MCP_CALENDAR_URL=http://127.0.0.1:8102
LIFEOS_MCP_TASKS_URL=http://127.0.0.1:8103
LIFEOS_MCP_DOCUMENTS_URL=http://127.0.0.1:8104
```

Then open separate terminals and run:

### Terminal 1 — Gmail tool server

```bash
cd ~/personal_projects/lifeos-agent
source .venv/bin/activate
./scripts/run_mcp_http_gmail.sh
```

### Terminal 2 — Calendar tool server

```bash
cd ~/personal_projects/lifeos-agent
source .venv/bin/activate
./scripts/run_mcp_http_calendar.sh
```

### Terminal 3 — Tasks tool server

```bash
cd ~/personal_projects/lifeos-agent
source .venv/bin/activate
./scripts/run_mcp_http_tasks.sh
```

### Terminal 4 — Documents tool server

```bash
cd ~/personal_projects/lifeos-agent
source .venv/bin/activate
./scripts/run_mcp_http_documents.sh
```

### Terminal 5 — Backend

```bash
cd ~/personal_projects/lifeos-agent
source .venv/bin/activate
uvicorn backend.app.main:app --port 8000
```

### Terminal 6 — Frontend

```bash
cd ~/personal_projects/lifeos-agent
source .venv/bin/activate
streamlit run frontend/streamlit_app.py
```

To verify MCP-style mode:

```text
http://127.0.0.1:8000/mcp/status
```

The response should show:

```json
{
  "mode": "http"
}
```

---

## Optional: Enable a Real LLM

The project works without an API key using demo mode.

To enable a real LLM, create a `.env` file in the root directory:

```env
OPENAI_API_KEY=your_api_key_here
OPENAI_MODEL=gpt-4o-mini
```

Then restart the backend:

```bash
uvicorn backend.app.main:app --port 8000
```

When the API key is available, the planner uses the LLM service to generate richer daily plans.

---

## Demo Flow

1. Run the backend.
2. Run the frontend.
3. Click `Load sample data`.
4. Open the `Agentic Day` tab.
5. Click `Sync live context`.
6. Generate the agentic daily plan.
7. Review:
   - daily priorities
   - suggested schedule
   - draft replies
   - privacy and token-saving report
   - agent trace
   - document retrieval trace

Example user question:

```text
What do I need to focus on today?
```

Expected behavior:

- the Gmail agent retrieves relevant emails
- the privacy agent filters and summarizes them
- the calendar agent retrieves today's events
- the task agent retrieves open tasks
- the document agent searches related documents
- the planner agent generates a daily plan

---

## Current Status

Implemented:

- FastAPI backend
- Streamlit frontend
- SQLite state management
- Chroma vector database
- local sample data ingestion
- RAG over documents and notes
- email classification
- task extraction
- daily planning workflow
- agent trace
- retrieval trace
- privacy-aware summarization
- MCP-style HTTP tool servers
- optional LLM connection

Not implemented yet:

- real Gmail OAuth integration
- real Google Calendar OAuth integration
- real Google Drive integration
- multi-user authentication
- production-grade encryption for refresh tokens
- deployment to cloud
- real email sending
- advanced cross-encoder reranking

---

## Security and Privacy Notes

LifeOS is designed around the principle of least privilege.

For future real integrations:

- the app should not store user passwords
- Google integrations should use OAuth 2.0
- tokens should be encrypted at rest
- Gmail access should start with read-only scopes
- Calendar access should start with read-only or free/busy scopes
- raw sensitive content should be minimized before being sent to the LLM
- users should approve any external action such as sending an email
- users should be able to disconnect accounts and delete stored data

The current version uses sample/mock data and does not connect to real user accounts.

---

## Roadmap

Planned improvements:

- Real Google Calendar OAuth integration
- Gmail read-only OAuth integration
- encrypted token storage
- improved LLM-based email classification
- stronger embedding model
- cross-encoder reranker
- improved calendar scheduling logic
- user authentication
- Docker Compose setup
- cloud deployment
- production-ready MCP integration
- UI improvements and demo video

---

## Portfolio Summary

LifeOS demonstrates practical AI engineering skills across:

- agentic workflows
- LLM orchestration
- RAG
- vector databases
- MCP-style tool architecture
- privacy-aware AI pipelines
- FastAPI backend development
- Streamlit frontend development
- SQL state management
- modular software architecture

This project is currently under active development.
