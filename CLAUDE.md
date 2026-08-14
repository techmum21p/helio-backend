# Helio backend (FastAPI)

Thin read/query layer over `data/helio.db` + on-demand LLM chat/resynthesis.
Deliberately does **not** re-run the original LangGraph 5-agent pipeline per
request — see `../MIGRATION_PLAN.md` §0/§2. This repo is independently
managed (own `.git`) — see `../CLAUDE.md` for the two-repo workspace layout.

## Hard constraints (do not relitigate without asking)

- No new live Google Places/Tavily calls from any request path — cached
  data only.
- No ChromaDB/vector search — `app/services/chat_tools.py::search_kb` reads
  scoped `kb/intel`/`kb/reports` markdown directly off disk, resolved via
  `config.KB_INTEL` / `config.KB_REPORTS` against **bare filenames** stored
  in the `kb_docs`/`reports` DB tables (never absolute paths — those don't
  survive a fresh checkout on another machine).
- No Render Persistent Disk — `data/helio.db` and `kb/intel/**/*.md`,
  `kb/reports/**/*.md` are committed as seed data, deliberately un-ignored
  in `.gitignore`. Writes since the last commit (refreshed assessments, chat
  history) reset on redeploy.
- No geopandas/earthengine-api/shapely/pyproj/langgraph/langchain* /
  chromadb/sentence-transformers/torch* in `requirements.txt` — those stay
  in an offline-only batch pipeline (`offline/`, not yet ported), with its
  own `requirements-offline.txt` if/when it's built. See the comment block
  at the bottom of `requirements.txt` for the full exclusion list and why.

## Structure

- `app/routers/` — the 6 endpoints from `MIGRATION_PLAN.md` §2
  (`municipalities.py`, `reports.py`, `chat.py`).
- `app/services/` — ported agent logic: `chatbot.py`, `chat_tools.py`,
  `refresh.py`, `synthesis.py`, `report_gen.py`, `kb_builder.py`,
  `geo_scores_read.py` (a geopandas-free split of the original
  `agents/geo_scoring.py`).
- `app/db/store.py` — all SQLite I/O, ported near-verbatim from
  `agents/db_store.py` in the source repo.
- `app/models/` — Pydantic request/response schemas
  (`municipality.py`, `report.py`, `chat.py`).
- `app/config.py` — paths/weights/API config, deliberately drops
  `DATA_RAW`/`DATA_PROCESSED`, `SESSIONS_DIR`, the location DB, and the
  Places/Tavily/GEE keys (dead code or offline-only — see inline comments).

## Local dev

```bash
uvicorn app.main:app --reload   # http://127.0.0.1:8000
pytest                          # backend/tests/
```

No Render deploy needed to test — this is a plain local FastAPI app reading
the committed `data/helio.db`. Render is a later, separate step (devops-agent).

## Chat contract

`POST /chat` is stateless: `{message, history, run_id?}` →
`{reply, history}`. The caller (frontend) owns and replays `history` — the
backend does not persist conversation state across requests.
