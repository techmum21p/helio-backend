# Helio API

FastAPI backend for Helio — see `../MIGRATION_PLAN.md` (workspace root) for
the full inventory, API surface, and dependency-risk writeup this was
scaffolded from.

Empty skeleton as of this commit — `app/` folders exist per the plan's §4
structure, no logic ported yet. Source to port from lives in the original
`helio` repo (sibling to this workspace), under `agents/`, `graph/`, and
`config.py`.

## Structure

- `app/routers/` — the 6 endpoints from MIGRATION_PLAN.md §2
- `app/services/` — ported agent logic (chatbot, chat_tools, refresh, synthesis, report_gen, kb_builder)
- `app/db/` — ported `agents/db_store.py`
- `app/models/` — Pydantic request/response schemas
- `offline/` — the batch pipeline (LangGraph agents, `scripts/`), if kept; heavy deps live in a separate `requirements-offline.txt`, never in the live API's `requirements.txt`

## Hard constraints carried over from helio v1 (do not relitigate without asking)

- No new live Google Places/Tavily calls from any request path — cached data only.
- No ChromaDB/vector search — `search_kb` reads scoped `kb/intel`/`kb/reports` content directly.
- No Render Persistent Disk — `data/helio.db` and `kb/intel/*.md` are committed as seed data; writes since the last deploy are expected to reset.
