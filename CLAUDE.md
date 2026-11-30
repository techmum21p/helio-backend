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
  `admin.py` adds the operator routes (`GET /admin/reports`,
  `POST|GET /admin/provinces/{p}/report/refresh`, `GET /admin/usage`,
  `POST /admin/purge`), hidden from the OpenAPI schema; gated by a verified
  Supabase JWT whose email is in `ADMIN_EMAILS` (anyone else gets 404).
  `me.py` serves `GET /me`; `visits.py` serves `POST /visit`.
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

Set secrets only in `.env` / Render env; never commit values.

- `SUPABASE_URL` — tokens are verified against its JWKS. Unset means every
  gated route answers 401 (no dev bypass).
- `ADMIN_EMAILS` — comma-separated; a registered user whose verified JWT email
  is listed is an admin (exempt from limits, may use `/admin/*`).
- `GUEST_MESSAGE_LIMIT` (default 5, lifetime per guest),
  `GUEST_IP_DAILY_LIMIT` (15, per IP per day, guests only),
  `USER_DAILY_LIMIT` (30, per registered user per day).
- `TRUSTED_PROXY_HOPS` (default 1) — reverse proxies appending to
  `X-Forwarded-For`; the client IP is that many entries from the right.
- `CORS_ALLOW_ORIGINS` — comma-separated browser origins (default
  `http://localhost:3000`). Allowed headers are exactly `Authorization` and
  `Content-Type`.

## Local dev

```bash
uvicorn app.main:app --reload   # http://127.0.0.1:8000
pytest                          # backend/tests/
```

No Render deploy needed to test — this is a plain local FastAPI app reading
the committed `data/helio.db`. Render is a later, separate step (devops-agent).

## Chat contract

Auth gate design: `docs/superpowers/specs/2026-11-29-chat-auth-gate-design.md`.

All four chat routes (`POST /chat`, `POST /chat/stream`, `GET /chat/{id}`,
`POST /chat/summaries`) and `GET /me` require
`Authorization: Bearer <supabase access token>` (guest, registered or admin).
Missing/invalid token: 401 `{"detail": {"code": "unauthenticated", "message"}}`.

Limits (counted when a message is accepted, before the LLM call; admins are
exempt): guest 5 lifetime, guests 15 per IP per day, registered 30 per day.
Exceeding one: 429 `{"detail": {"code": "guest_limit" | "ip_limit" |
"daily_limit", "message"}}`. A POST to a conversation owned by someone else:
403 `forbidden_conversation`. Usage-check DB failure: 503.

`POST /chat`: `{message, conversation_id}` → `{reply, history}`. The
backend owns conversation history — it loads prior turns for
`conversation_id` from the DB, appends the new turn, and returns the full
history. The client generates `conversation_id` (a UUID) and does not send
the history array. The first accepted POST claims the conversation for the
caller.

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
`status {tool: null}` means discard the text streamed so far. Auth, ownership
and limit failures are plain JSON errors raised before the stream starts.

`GET /chat/{conversation_id}` → `{history: ChatMessage[]}`. Read-only, never
claims a conversation. Owner: their history. Unknown/unclaimed id with no
messages: 200 `{history: []}`. Another user's conversation, or a legacy
ownerless one with messages: 404.

`POST /chat/summaries`: no request body (any body is ignored) →
`{conversations: [{conversation_id, title, last_message_at, message_count}]}`
listing the caller's own conversations, newest activity first (max 50; 503 on
DB error). Read-only (no LLM, no writes). Conversations with no stored
messages are omitted. Titles are the first user message, collapsed and cut to
60 chars including a trailing `…`. See
`docs/superpowers/specs/2026-11-27-chat-history-viewer-design.md`.

`GET /me` → `{user_id, email, is_anonymous, is_admin, used, limit, remaining}`.
Guests count lifetime against the guest limit, registered users today against
the daily limit; admins get `limit` and `remaining` of `null`.

`POST /visit`: `{visitor_id}` (1–64 chars) → 204. No auth, idempotent per
visitor per day; feeds the visitor counts in `GET /admin/usage`.

See `docs/superpowers/specs/2026-08-23-postgres-migration-design.md`.
