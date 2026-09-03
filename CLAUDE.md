# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

Everything runs from the repo root. Paths like `sample_data/`, `./data/lifeos.db` and
`./data/chroma` resolve against the process CWD, and imports are absolute
(`backend.app.*`), so starting a server from a subdirectory silently yields empty results.

```bash
source .venv/bin/activate            # venv is Python 3.12 (3.10+ required: the MCP SDK drops 3.9)
pip install -r requirements-dev.txt  # runtime + pytest/ruff/black
pip install -r requirements-mcp.txt  # optional: official MCP SDK (v2 API)

./scripts/migrate.sh                 # apply SQLite migrations (idempotent)
./scripts/run_backend.sh             # uvicorn backend.app.main:app --reload --port 8000
./scripts/run_frontend.sh            # streamlit -> :8501
./scripts/run_scheduler.sh           # background sync + daily brief (ENABLE_SCHEDULER=true)
./scripts/run_mcp_server.sh          # the real stdio MCP server
./scripts/run_http_tools.sh          # HTTP tool bridge :8101-8104 (LIFEOS_TOOL_MODE=http)
./scripts/test.sh                    # pytest; -m "not slow" skips the MCP subprocess test
./scripts/lint.sh [--fix]            # ruff + black
```

`scripts/run_http_tools.sh` is written for bash 3.2 (what macOS ships) — no associative
arrays.

Settings are `@lru_cache`d in [config.py](backend/app/core/config.py) — **any `.env`
change needs a full process restart**, not just uvicorn's reloader.

## Architecture

FastAPI backend + Streamlit chat UI. The HTTP layer is thin: all behaviour lives in
services that know nothing about HTTP, so a future WhatsApp webhook is one more router.
**Do not add WhatsApp/Twilio/Meta code** — `tests/test_infra.py` asserts its absence.

### Two data modes that never mix

`LIFEOS_DATA_MODE` is `demo` (sample_data, labelled `provider: "demo"`) or `google` (real
Gmail/Calendar). [providers/factory.py](backend/app/providers/factory.py) picks one; there
is **no fallback path**. In `google` mode a failure raises a typed error and the tool hub
returns `{"ok": false, "error": {...}, "items": []}`. Preserving that is the single most
important invariant in this repo — several tests exist only to protect it.

### One tool registry, three execution modes

[tools/registry.py](backend/app/tools/registry.py) is the single definition of all 15
tools (name, JSON schema, handler, `read_only`). It is served by:

1. `LIFEOS_TOOL_MODE=internal` — in-process (default);
2. `mcp` — a real MCP client ([tools/mcp_client.py](backend/app/tools/mcp_client.py),
   background event loop + stdio) driving
   [mcp_servers/lifeos_server.py](backend/app/mcp_servers/lifeos_server.py);
3. `http` — [http_tool_servers/](backend/app/http_tool_servers/), a plain JSON bridge that
   is **NOT MCP** and says so in its own `/health` (`"is_mcp": false`).

Adding a tool means editing the registry only. `mcp` mode spawns **one server per user**
(identity comes from `LIFEOS_MCP_USER_ID`; a `user_id` in tool arguments is ignored).

[tools/tool_hub.py](backend/app/tools/tool_hub.py) owns allowlisting, schema validation,
timeouts, retries (transient only), tracing and structured errors. Trace entries record
the real tool name, redacted arguments, duration and mode.

### The privacy boundary is structural, not conventional

- `LLMService.generate_grounded` accepts only `List[SanitizedBlock]` — a type that exists
  only inside [services/privacy.py](backend/app/services/privacy.py). A raw string raises
  `TypeError`. Keep it that way; it is what makes "no raw email reaches the LLM" checkable.
- `PrivacySummarizerAgent.summarize` **empties `state["raw_emails"]`** after summarizing.
  New nodes must read `email_summaries`, never `raw_emails`.
- `privacy_report` is a declared field on the `DailyBrief` model. Removing it makes
  FastAPI silently strip it from the response (that was a real v0.2 bug).
- Routing runs *before* any content is read and sees only the user's own message, so
  retrieved text can never select a tool.

### LangGraph gotchas that have already bitten

- **A node name may not equal a state key.** `tasks`/`events` collide, hence the
  `_agent`/`_context` suffixes in `DailyBriefWorkflow.NODE_ORDER`.
- **Undeclared state keys are dropped between nodes.** `filter_result` and
  `summarizer_mode` must stay in [agents/state.py](backend/app/agents/state.py) or the
  privacy report silently comes back all zeros.
- Nodes catch their own errors into `state["errors"]`. The graph is only bypassed when
  LangGraph itself is unimportable — never on a node exception, which used to re-run the
  whole pipeline and duplicate writes.

### Logging

`get_logger()` returns a `SafeLoggerAdapter` that renames reserved `LogRecord` keys, so
`extra={"name": ...}` cannot crash the process (it did, at startup). The formatter redacts
Google/OpenAI tokens, OAuth codes and Fernet blobs, and blanks keys like `body`/`snippet`.
Never log email content.

### Storage

- **SQLite** ([core/database.py](backend/app/core/database.py)) with **versioned
  migrations** in [core/migrations.py](backend/app/core/migrations.py). Schema changes go
  in a new numbered migration — never edit an applied one. Uniqueness uses *partial*
  indexes so legacy v0.2 rows (NULL provider ids) still upgrade in place.
- **Chroma** ([services/vector_store.py](backend/app/services/vector_store.py)) — every
  read forces a `user_id` filter; chunk ids are deterministic, so re-indexing is a no-op.
  The collection name embeds provider+dimension (`lifeos_knowledge__hash_384`), so
  switching `EMBEDDING_PROVIDER` starts a new collection instead of mixing dimensions.

Everything is user-scoped: stores take a `user_id` and cross-user reads are not
expressible through the API.

### Idempotency

Emails/events upsert on `(user_id, provider, provider_id)`; tasks on a `dedupe_key` of
(source_type, source_id, normalized title); proposals on a payload signature. Re-running a
sync or regenerating a brief must never create duplicates, and must never resurrect a task
the user completed or dismissed.

### Read-only means read-only

OAuth requests only `gmail.readonly` and `calendar.readonly`. `prepare_email_draft` and
`suggest_calendar_event` proposals are approvable but deliberately **not executable**;
only `create_task` and `update_task_status` execute. Do not add a write scope without
updating the README, `/privacy`, `/proposals/types` and the tests that assert this.

### Data files

`data/` is gitignored and generated. `sample_data/` is tracked and is the demo source.
Never commit `.env`, OAuth client secrets, tokens or `TOKEN_ENCRYPTION_KEY`.
