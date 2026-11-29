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
- No Render Persistent Disk — this no longer means writes are lost on
  redeploy. Production reads/writes go to Postgres (Supabase free tier) via
  `DATABASE_URL`; `data/helio.db` and `kb/intel/**/*.md`, `kb/reports/**/*.md`
  stay committed as seed data (still un-ignored in `.gitignore`), loaded into
  Supabase once via `scripts/seed_postgres.py` and re-run manually whenever
  seed data changes. Local dev still uses `data/helio.db` directly
  (`DATABASE_URL` unset) — see `app/db/store.py`'s dialect switch. See
  `docs/superpowers/specs/2026-08-23-postgres-migration-design.md`.
- No geopandas/earthengine-api/shapely/pyproj/langgraph/langchain* /
  chromadb/sentence-transformers/torch* in `requirements.txt` — those stay
  in an offline-only batch pipeline (`offline/`, not yet ported), with its
  own `requirements-offline.txt` if/when it's built. See the comment block
  at the bottom of `requirements.txt` for the full exclusion list and why.

## Structure

- `app/routers/` — the 6 endpoints from `MIGRATION_PLAN.md` §2, plus a 7th
  (`GET /chat/{conversation_id}`, added in Task 7b) and an 8th
  (`POST /chat/summaries`, the chat history list) and a 9th
  (`POST /chat/stream`, SSE variant of `POST /chat`) — see "Chat contract"
  below (`municipalities.py`, `reports.py`, `chat.py`). `GET
  /provinces/{p}/report` serves the stored report only, never rebuilds.
  `admin.py` adds the token-gated operator routes (`GET /admin/reports`,
  `POST|GET /admin/provinces/{p}/report/refresh`), hidden from the OpenAPI
  schema; gated by the `X-Admin-Token` header against `ADMIN_TOKEN`.
- `app/services/` — ported agent logic: `chatbot.py`, `chat_tools.py`,
  `refresh.py`, `synthesis.py`, `report_gen.py`, `report_jobs.py`
  (in-process background thread for the admin report refresh; state
  running/done/failed, lost on restart; a failed rebuild saves nothing),
  `kb_builder.py`,
  `geo_scores_read.py` (a geopandas-free split of the original
  `agents/geo_scoring.py`).
- `app/db/store.py` — all DB I/O, ported near-verbatim from
  `agents/db_store.py` in the source repo. Dialect-switches at runtime:
  SQLite (`data/helio.db`) locally when `DATABASE_URL` is unset, Postgres
  (Supabase) in production when it's set.
- `app/models/` — Pydantic request/response schemas
  (`municipality.py`, `report.py`, `chat.py`).
- `app/config.py` — paths/weights/API config, deliberately drops
  `DATA_RAW`/`DATA_PROCESSED`, `SESSIONS_DIR`, the location DB, and the
  Places/Tavily/GEE keys (dead code or offline-only — see inline comments).

## Env vars

- `ADMIN_TOKEN` — enables the `/admin/*` routes. Unset or empty means every
  `/admin` route returns 404; otherwise requests need a matching
  `X-Admin-Token` header (else 401). Set it only in `.env` / Render env;
  never commit its value.

## Local dev

```bash
uvicorn app.main:app --reload   # http://127.0.0.1:8000
pytest                          # backend/tests/
```

No Render deploy needed to test — this is a plain local FastAPI app reading
the committed `data/helio.db`. Render is a later, separate step (devops-agent).

## Chat contract

`POST /chat`: `{message, conversation_id}` → `{reply, history}`. The
backend owns conversation history — it loads prior turns for
`conversation_id` from the DB, appends the new turn, and returns the full
history. The client generates `conversation_id` (a UUID, persisted in
`localStorage`) and no longer sends or owns the history array itself.

`POST /chat/stream`: same request body as `POST /chat`, response is
`text/event-stream` (`Cache-Control: no-cache`, `X-Accel-Buffering: no`) with
exactly these events:

| event | data |
|---|---|
| `status` | `{"tool": str \| null}` |
| `delta` | `{"text": str}` |
| `done` | `{"history": [{role, content}]}` |
| `error` | `{"message": str}` |

The turn is persisted only on completion (abort/disconnect saves nothing).
`status {tool: null}` means discard the text streamed so far.

`GET /chat/{conversation_id}` → `{history: ChatMessage[]}`. Read-only —
fetches a conversation's history without sending a message. Used by the
frontend to restore history on page reload.

`POST /chat/summaries`: `{conversation_ids: string[]}` (max 50) →
`{conversations: [{conversation_id, title, last_message_at, message_count}]}`,
newest activity first. Read-only (no LLM, no writes). Ids with no stored
messages are omitted, so the client can prune dead ids. Titles are the first
user message, collapsed and cut to 60 chars including a trailing `…`. There is
deliberately no endpoint that lists conversations without being given ids
(history is per-browser). See
`docs/superpowers/specs/2026-11-27-chat-history-viewer-design.md`.

See `docs/superpowers/specs/2026-08-23-postgres-migration-design.md`.
