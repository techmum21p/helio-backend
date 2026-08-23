# Helio

FastAPI backend for **Helio**, a solar-opportunity explorer for Philippine
municipalities. It scores municipalities on irradiance, population density,
and income class (geo score) plus LLM-synthesized web intelligence (web
score), and serves that data — along with an on-demand chat assistant — to
the [Helio frontend](https://github.com/techmum21p/helio-frontend).

This is a **thin read/query layer**, not a live pipeline: it reads
pre-scored municipalities from a committed SQLite seed DB
(`data/helio.db`) and only does on-demand work for LLM chat and
staleness-aware re-synthesis of a single municipality's assessment. It
deliberately does **not** re-run the original 5-agent LangGraph pipeline
(`geo_scoring → web_intel → synthesis → report_gen → update_kb`) per
request — see `MIGRATION_PLAN.md` in the workspace root (`../MIGRATION_PLAN.md`)
for the full rationale, module inventory, and API surface this was built
from.

This repo was ported from the original Streamlit app
([`helio`](https://github.com/techmum21p/helio)), keeping the pure service
logic (`agents/*.py` → `app/services/*.py`, `agents/db_store.py` →
`app/db/store.py`) and rebuilding the UI-coupled parts as REST endpoints for
the Next.js frontend to consume.

## API surface

Six endpoints, matching what the original Streamlit `app.py` did — no
speculative endpoints:

- `GET /municipalities` — latest scored municipalities, optional `province` filter
- `GET /municipalities/{id}` — one municipality's full profile, triggers lazy re-synthesis if stale
- `GET /reports/{slug}` — a province report, streamed as markdown
- `POST /chat` — stateless chat: `{message, history, run_id?}` → `{reply, history}`

(See `app/routers/` for the exact set and `../MIGRATION_PLAN.md` §2 for the
original design table.)

## Structure

- `app/routers/` — `municipalities.py`, `reports.py`, `chat.py`
- `app/services/` — ported agent logic: `chatbot.py`, `chat_tools.py`,
  `refresh.py`, `synthesis.py`, `report_gen.py`, `kb_builder.py`,
  `geo_scores_read.py` (a geopandas-free split of the original
  `agents/geo_scoring.py`)
- `app/db/store.py` — all SQLite I/O, ported near-verbatim from
  `agents/db_store.py`
- `app/models/` — Pydantic request/response schemas
- `offline/` — not yet ported; will hold the batch pipeline (LangGraph
  agents, `scripts/`) that populates `helio.db`, kept out of the live API's
  import graph and dependency set

## Local dev

```bash
.venv/bin/uvicorn app.main:app --reload --port 8000   # http://127.0.0.1:8000
pytest                          # backend/tests/
```

No deploy needed to test locally — reads the committed `data/helio.db`
directly. See `CLAUDE.md` for full architectural constraints and the chat
contract.

## Hard constraints (do not relitigate without asking)

- No new live Google Places/Tavily calls from any request path — cached data only.
- No ChromaDB/vector search — `search_kb` reads scoped `kb/intel`/`kb/reports` markdown directly off disk.
- No Render Persistent Disk — `data/helio.db` and `kb/intel/**/*.md`, `kb/reports/**/*.md` are committed as seed data; writes since the last deploy (refreshed assessments, chat history) reset on redeploy.
- No geopandas/earthengine-api/shapely/pyproj/langgraph/langchain*/chromadb/sentence-transformers/torch* in `requirements.txt` — those stay in an offline-only batch pipeline.
