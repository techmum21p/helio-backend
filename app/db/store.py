"""
DB I/O for pipeline runs, results, reports, and chat messages.
Replaces agents/session_store.py — all writes go to data/helio.db locally,
or to Postgres (Supabase) in production when DATABASE_URL is set.
"""
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from loguru import logger

from app import config

DATABASE_URL = os.getenv("DATABASE_URL")


def _is_postgres() -> bool:
    return bool(DATABASE_URL)


# --- Postgres connection pool -------------------------------------------
# Opening a Supabase pooler connection takes seconds, so each request must not
# pay that per store call. Connections are checked out exclusively and returned
# by close(), so the existing `conn = _get_conn() ... conn.close()` call sites
# need no changes. Sized under the Supabase free-tier pooler's client limit.
_POOL_MAX = int(os.getenv("DB_POOL_MAX", "8"))
_POOL_WAIT_SECONDS = 30
_PING_IF_IDLE_SECONDS = 20  # revalidate connections the pooler may have dropped

_pool_lock = threading.Lock()
_pool_idle: list[tuple] = []  # (raw_conn, last_used_monotonic), most recent last
_pool_slots = threading.BoundedSemaphore(_POOL_MAX)


class _PooledConnection:
    """Delegates to a psycopg2 connection; close() returns it to the pool."""

    def __init__(self, raw):
        self._raw = raw
        self._returned = False

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def close(self) -> None:
        if self._returned:
            return
        self._returned = True
        _pool_release(self._raw)


def _pg_connect():
    import psycopg2
    import psycopg2.extras
    return psycopg2.connect(
        DATABASE_URL,
        cursor_factory=psycopg2.extras.RealDictCursor,
        connect_timeout=15,
        keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
    )


def _pool_is_alive(raw, last_used: float) -> bool:
    if raw.closed:
        return False
    if time.monotonic() - last_used < _PING_IF_IDLE_SECONDS:
        return True
    try:
        cur = raw.cursor()
        cur.execute("SELECT 1")
        cur.fetchall()
        raw.rollback()
        return True
    except Exception:
        return False


def _pool_acquire() -> _PooledConnection:
    if not _pool_slots.acquire(timeout=_POOL_WAIT_SECONDS):
        raise RuntimeError("Timed out waiting for a free database connection.")
    try:
        while True:
            with _pool_lock:
                entry = _pool_idle.pop() if _pool_idle else None
            if entry is None:
                return _PooledConnection(_pg_connect())
            raw, last_used = entry
            if _pool_is_alive(raw, last_used):
                return _PooledConnection(raw)
            try:
                raw.close()
            except Exception:
                pass
    except BaseException:
        _pool_slots.release()
        raise


def _pool_release(raw) -> None:
    try:
        if not raw.closed:
            raw.rollback()  # never hand back an open/aborted transaction
            with _pool_lock:
                _pool_idle.append((raw, time.monotonic()))
    except Exception:
        try:
            raw.close()
        except Exception:
            pass
    finally:
        _pool_slots.release()


def _get_conn():
    if _is_postgres():
        return _pool_acquire()
    conn = sqlite3.connect(str(config.HELIO_DB))
    conn.row_factory = sqlite3.Row
    return conn


def _execute(conn, sql: str, params=()):
    """Run a query written with sqlite3 '?' placeholders against either
    dialect. Postgres cursors use RealDictCursor, so callers using
    row["col"] work identically to sqlite3.Row on both dialects."""
    if _is_postgres():
        cur = conn.cursor()
        cur.execute(sql.replace("?", "%s"), params)
        return cur
    return conn.execute(sql, params)


def _executescript(conn, sql: str) -> None:
    if _is_postgres():
        cur = conn.cursor()
        cur.execute(sql)
        cur.close()
    else:
        conn.executescript(sql)


SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS municipalities (
    id           INTEGER PRIMARY KEY,
    name         TEXT    NOT NULL,
    province     TEXT    NOT NULL,
    region       TEXT    NOT NULL,
    lat          REAL,
    lon          REAL,
    area_km2     REAL,
    population   INTEGER,
    income_class TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_municipalities_name_province
    ON municipalities(name, province);
CREATE TABLE IF NOT EXISTS geo_scores (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    municipality_id   INTEGER NOT NULL UNIQUE REFERENCES municipalities(id),
    solar_irradiance  REAL,
    solar_norm        REAL,
    income_score      REAL,
    pop_density       REAL,
    pop_density_norm  REAL,
    geo_score         REAL,
    computed_at       DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_geo_score ON geo_scores(geo_score DESC);
CREATE TABLE IF NOT EXISTS runs (
    id           TEXT PRIMARY KEY,
    location     TEXT NOT NULL,
    province     TEXT,
    status       TEXT NOT NULL DEFAULT 'pending',
    created_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
    completed_at DATETIME,
    error        TEXT
);
CREATE TABLE IF NOT EXISTS run_results (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           TEXT    NOT NULL REFERENCES runs(id),
    municipality_id  INTEGER REFERENCES municipalities(id),
    geo_score        REAL,
    web_score        REAL,
    final_score      REAL,
    tier             TEXT,
    assessment       TEXT,
    opportunities    TEXT,
    risks            TEXT,
    solar_irradiance REAL,
    solar_yield_kwh  REAL,
    pop_density      REAL
);
CREATE INDEX IF NOT EXISTS idx_run_results_score ON run_results(run_id, final_score DESC);
CREATE TABLE IF NOT EXISTS web_intel_cache (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    municipality_id INTEGER NOT NULL UNIQUE REFERENCES municipalities(id),
    business_count  INTEGER,
    avg_price_level REAL,
    places_data     TEXT,
    tavily_snippets TEXT,
    fetched_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
    expires_at      DATETIME,
    web_score       REAL
);
CREATE INDEX IF NOT EXISTS idx_web_intel_expires ON web_intel_cache(expires_at);
CREATE TABLE IF NOT EXISTS conversations (
    id         TEXT PRIMARY KEY,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    user_id    TEXT
);
CREATE TABLE IF NOT EXISTS users_seen (
    user_id      TEXT PRIMARY KEY,
    email        TEXT,
    is_anonymous INTEGER NOT NULL DEFAULT 0,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    last_ip      TEXT
);
CREATE TABLE IF NOT EXISTS chat_usage (
    user_id TEXT NOT NULL,
    day     TEXT NOT NULL,
    count   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS ip_usage (
    ip    TEXT NOT NULL,
    day   TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ip, day)
);
CREATE TABLE IF NOT EXISTS visits (
    visitor_id TEXT NOT NULL,
    day        TEXT NOT NULL,
    PRIMARY KEY (visitor_id, day)
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role            TEXT NOT NULL,
    content         TEXT NOT NULL,
    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation ON chat_messages(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT NOT NULL REFERENCES runs(id),
    province     TEXT,
    municipality TEXT,
    slug         TEXT NOT NULL UNIQUE,
    markdown     TEXT NOT NULL,
    file_path    TEXT,
    created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS kb_docs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    municipality_id INTEGER NOT NULL REFERENCES municipalities(id),
    province        TEXT NOT NULL,
    file_path       TEXT NOT NULL,
    run_id          TEXT NOT NULL,
    generated_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
    is_current      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_kb_docs_current
    ON kb_docs(province, municipality_id, is_current);
"""

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS municipalities (
    id           SERIAL PRIMARY KEY,
    name         TEXT    NOT NULL,
    province     TEXT    NOT NULL,
    region       TEXT    NOT NULL,
    lat          REAL,
    lon          REAL,
    area_km2     REAL,
    population   INTEGER,
    income_class TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_municipalities_name_province
    ON municipalities(name, province);
CREATE TABLE IF NOT EXISTS geo_scores (
    id                SERIAL PRIMARY KEY,
    municipality_id   INTEGER NOT NULL UNIQUE REFERENCES municipalities(id),
    solar_irradiance  REAL,
    solar_norm        REAL,
    income_score      REAL,
    pop_density       REAL,
    pop_density_norm  REAL,
    geo_score         REAL,
    computed_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_geo_score ON geo_scores(geo_score DESC);
CREATE TABLE IF NOT EXISTS runs (
    id           TEXT PRIMARY KEY,
    location     TEXT NOT NULL,
    province     TEXT,
    status       TEXT NOT NULL DEFAULT 'pending',
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    error        TEXT
);
CREATE TABLE IF NOT EXISTS run_results (
    id               SERIAL PRIMARY KEY,
    run_id           TEXT    NOT NULL REFERENCES runs(id),
    municipality_id  INTEGER REFERENCES municipalities(id),
    geo_score        REAL,
    web_score        REAL,
    final_score      REAL,
    tier             TEXT,
    assessment       TEXT,
    opportunities    TEXT,
    risks            TEXT,
    solar_irradiance REAL,
    solar_yield_kwh  REAL,
    pop_density      REAL
);
CREATE INDEX IF NOT EXISTS idx_run_results_score ON run_results(run_id, final_score DESC);
CREATE TABLE IF NOT EXISTS web_intel_cache (
    id              SERIAL PRIMARY KEY,
    municipality_id INTEGER NOT NULL UNIQUE REFERENCES municipalities(id),
    business_count  INTEGER,
    avg_price_level REAL,
    places_data     TEXT,
    tavily_snippets TEXT,
    fetched_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expires_at      TIMESTAMP,
    web_score       REAL
);
CREATE INDEX IF NOT EXISTS idx_web_intel_expires ON web_intel_cache(expires_at);
CREATE TABLE IF NOT EXISTS conversations (
    id         TEXT PRIMARY KEY,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    user_id    TEXT
);
CREATE TABLE IF NOT EXISTS users_seen (
    user_id      TEXT PRIMARY KEY,
    email        TEXT,
    is_anonymous INTEGER NOT NULL DEFAULT 0,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    last_ip      TEXT
);
CREATE TABLE IF NOT EXISTS chat_usage (
    user_id TEXT NOT NULL,
    day     TEXT NOT NULL,
    count   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS ip_usage (
    ip    TEXT NOT NULL,
    day   TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ip, day)
);
CREATE TABLE IF NOT EXISTS visits (
    visitor_id TEXT NOT NULL,
    day        TEXT NOT NULL,
    PRIMARY KEY (visitor_id, day)
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id              SERIAL PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role            TEXT NOT NULL,
    content         TEXT NOT NULL,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation ON chat_messages(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS reports (
    id           SERIAL PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES runs(id),
    province     TEXT,
    municipality TEXT,
    slug         TEXT NOT NULL UNIQUE,
    markdown     TEXT NOT NULL,
    file_path    TEXT,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS kb_docs (
    id              SERIAL PRIMARY KEY,
    municipality_id INTEGER NOT NULL REFERENCES municipalities(id),
    province        TEXT NOT NULL,
    file_path       TEXT NOT NULL,
    run_id          TEXT NOT NULL,
    generated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    is_current      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_kb_docs_current
    ON kb_docs(province, municipality_id, is_current);
"""


def _create_schema() -> None:
    """Create all tables if they don't exist (idempotent)."""
    schema = POSTGRES_SCHEMA if _is_postgres() else SQLITE_SCHEMA
    conn = _get_conn()
    try:
        _executescript(conn, schema)
        conn.commit()
    except Exception as e:
        logger.warning(f"db_store._create_schema failed: {e}")
    finally:
        conn.close()


def _migrate_chat_messages_schema() -> None:
    """Drop+recreate chat_messages if it's still on the old run_id-keyed
    schema (pre-dates the conversation_id-keyed schema). Must run BEFORE
    _create_schema(), since _create_schema()'s chat_messages index creation
    (`CREATE INDEX ... ON chat_messages(conversation_id, ...)`) would abort
    the rest of its executescript on a DB where chat_messages still exists
    but lacks a conversation_id column (CREATE TABLE IF NOT EXISTS is a
    no-op there, but the index statement right after it is not).
    Not needed for Postgres: POSTGRES_SCHEMA is already the final shape,
    since Supabase databases are seeded fresh (see scripts/seed_postgres.py)."""
    if _is_postgres():
        return
    conn = _get_conn()
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
        if cols and "conversation_id" not in cols:
            conn.execute("DROP TABLE chat_messages")
            conn.execute("""
                CREATE TABLE chat_messages (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id),
                    role            TEXT NOT NULL,
                    content         TEXT NOT NULL,
                    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
            logger.info("db_store: migrated chat_messages to conversation_id schema")
    except Exception as e:
        logger.warning(f"db_store: chat_messages migration check failed: {e}")
    finally:
        conn.close()


def _migrate_conversations_user_id() -> None:
    """Add conversations.user_id to pre-existing databases (both dialects,
    idempotent). The index lives here, not in the schema scripts, because on
    a legacy table the schema's CREATE INDEX would abort the whole script
    before the column exists."""
    conn = _get_conn()
    try:
        if _is_postgres():
            _execute(conn, "ALTER TABLE conversations ADD COLUMN IF NOT EXISTS user_id TEXT")
        else:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
            if "user_id" not in cols:
                conn.execute("ALTER TABLE conversations ADD COLUMN user_id TEXT")
        _execute(conn, "CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id)")
        conn.commit()
    except Exception as e:
        logger.warning(f"db_store: conversations.user_id migration failed: {e}")
    finally:
        conn.close()


# Tables holding per-user data (emails, IPs, counters, chat content). RLS on,
# with no policies: Supabase's REST API (reachable with the publishable key
# shipped in the frontend bundle) then sees nothing, while the backend is
# unaffected because it connects via DATABASE_URL as the table owner.
# Postgres only; the other seed tables are deliberately left as they are.
POSTGRES_RLS_TABLES = ("users_seen", "chat_usage", "ip_usage", "visits",
                       "conversations", "chat_messages")
POSTGRES_RLS_SQL = "\n".join(
    f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;" for t in POSTGRES_RLS_TABLES)


def _enable_rls() -> None:
    """Enable Row Level Security on POSTGRES_RLS_TABLES (idempotent; runs on
    every startup so the live DB gets it). No-op on SQLite."""
    if not _is_postgres():
        return
    conn = _get_conn()
    try:
        _executescript(conn, POSTGRES_RLS_SQL)
        conn.commit()
    except Exception as e:
        logger.warning(f"db_store: enabling row level security failed: {e}")
    finally:
        conn.close()


def _migrate() -> None:
    """Incremental migrations for pre-existing local SQLite DBs (idempotent).
    Not needed for Postgres: POSTGRES_SCHEMA above is already the final shape,
    since Supabase databases are seeded fresh (see scripts/seed_postgres.py)."""
    if _is_postgres():
        return
    conn = _get_conn()
    try:
        conn.execute("ALTER TABLE web_intel_cache ADD COLUMN web_score REAL")
        conn.commit()
        logger.info("db_store: added web_score column to web_intel_cache")
    except Exception:
        pass
    for col, typedef in [
        ("solar_irradiance", "REAL"),
        ("solar_yield_kwh",  "REAL"),
        ("pop_density",      "REAL"),
    ]:
        try:
            conn.execute(f"ALTER TABLE run_results ADD COLUMN {col} {typedef}")
            conn.commit()
            logger.info(f"db_store: added {col} column to run_results")
        except Exception:
            pass
    conn.close()


try:
    _migrate_chat_messages_schema()
    _create_schema()
    _migrate_conversations_user_id()
    _enable_rls()
    _migrate()
except Exception as e:
    logger.warning(f"db_store initialization failed: {e}")


def create_run(run_id: str, location: str, province: str) -> None:
    conn = _get_conn()
    try:
        if _is_postgres():
            _execute(conn,
                "INSERT INTO runs (id, location, province, status) VALUES (?, ?, ?, 'running') "
                "ON CONFLICT (id) DO NOTHING",
                (run_id, location, province),
            )
        else:
            _execute(conn,
                "INSERT OR IGNORE INTO runs (id, location, province, status) VALUES (?, ?, ?, 'running')",
                (run_id, location, province),
            )
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.create_run failed: {e}")
    finally:
        conn.close()


def complete_run(run_id: str, top_targets: list) -> None:
    conn = _get_conn()
    try:
        _execute(conn,
            "UPDATE runs SET status='done', completed_at=? WHERE id=?",
            (datetime.now(timezone.utc).isoformat(), run_id),
        )
        for t in top_targets:
            muni_name = t.get("municipality", "")
            province = t.get("province", "")
            region = t.get("region", "")
            if muni_name:
                if _is_postgres():
                    _execute(conn,
                        """INSERT INTO municipalities
                           (name, province, region, lat, lon, area_km2, population, income_class)
                           VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                           ON CONFLICT (name, province) DO NOTHING""",
                        (muni_name, province, region,
                         t.get("lat"), t.get("lon"),
                         t.get("population"), t.get("income_class")),
                    )
                else:
                    _execute(conn,
                        """INSERT OR IGNORE INTO municipalities
                           (name, province, region, lat, lon, area_km2, population, income_class)
                           VALUES (?, ?, ?, ?, ?, NULL, ?, ?)""",
                        (muni_name, province, region,
                         t.get("lat"), t.get("lon"),
                         t.get("population"), t.get("income_class")),
                    )
                if t.get("lat") and t.get("lon"):
                    _execute(conn,
                        """UPDATE municipalities SET lat=?, lon=?
                           WHERE name=? AND province=? AND (lat IS NULL OR lon IS NULL)""",
                        (t["lat"], t["lon"], muni_name, province),
                    )
            row = _execute(conn,
                "SELECT id FROM municipalities WHERE name=? AND province=?",
                (muni_name, province),
            ).fetchone()
            muni_id = row["id"] if row else None
            _execute(conn,
                """INSERT INTO run_results
                   (run_id, municipality_id, geo_score, web_score, final_score,
                    tier, assessment, opportunities, risks,
                    solar_irradiance, solar_yield_kwh, pop_density)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id, muni_id,
                    t.get("geo_score"), t.get("web_score"), t.get("final_score"),
                    t.get("tier"), t.get("assessment"),
                    json.dumps([t.get("opportunity", "")]),
                    json.dumps([t.get("risk", "")]),
                    t.get("solar_irradiance"),
                    t.get("solar_yield_kwh"),
                    t.get("pop_density"),
                ),
            )
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.complete_run failed: {e}")
    finally:
        conn.close()


def fail_run(run_id: str, error: str) -> None:
    conn = _get_conn()
    try:
        _execute(conn,
            "UPDATE runs SET status='failed', completed_at=?, error=? WHERE id=?",
            (datetime.now(timezone.utc).isoformat(), error, run_id),
        )
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.fail_run failed: {e}")
    finally:
        conn.close()


def save_report(
    run_id: str,
    province: str,
    municipality: str | None,
    markdown: str,
    file_path: str,
) -> None:
    slug = f"{province}_{run_id}".lower().replace(" ", "_").replace(",", "")
    conn = _get_conn()
    try:
        if _is_postgres():
            _execute(conn,
                """INSERT INTO reports (run_id, province, municipality, slug, markdown, file_path)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (slug) DO UPDATE SET
                       run_id=EXCLUDED.run_id, province=EXCLUDED.province,
                       municipality=EXCLUDED.municipality, markdown=EXCLUDED.markdown,
                       file_path=EXCLUDED.file_path""",
                (run_id, province, municipality, slug, markdown, file_path),
            )
        else:
            _execute(conn,
                """INSERT OR REPLACE INTO reports
                   (run_id, province, municipality, slug, markdown, file_path)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (run_id, province, municipality, slug, markdown, file_path),
            )
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.save_report failed: {e}")
    finally:
        conn.close()


def create_conversation(conversation_id: str, user_id: str | None = None) -> None:
    if not conversation_id:
        return
    conn = _get_conn()
    try:
        _execute(conn,
            "INSERT INTO conversations (id, user_id) VALUES (?, ?) ON CONFLICT (id) DO NOTHING",
            (conversation_id, user_id))
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.create_conversation failed: {e}")
    finally:
        conn.close()


def conversation_owner(conversation_id: str) -> str | None:
    conn = _get_conn()
    try:
        row = _execute(conn, "SELECT user_id FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        return row["user_id"] if row else None
    except Exception as e:
        logger.error(f"db_store.conversation_owner failed: {e}")
        return None
    finally:
        conn.close()


def conversation_exists(conversation_id: str) -> bool:
    """Whether a conversations row exists (owned or not). Re-raises DB errors:
    an error must not look like "free to claim"."""
    conn = _get_conn()
    try:
        row = _execute(conn, "SELECT 1 AS x FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        return row is not None
    except Exception as e:
        logger.error(f"db_store.conversation_exists failed: {e}")
        raise
    finally:
        conn.close()


def list_conversation_ids_for_user(user_id: str, limit: int = 50) -> list[str]:
    """Conversation ids owned by user_id, most recently active first."""
    conn = _get_conn()
    try:
        rows = _execute(conn,
            "SELECT c.id AS id FROM conversations c WHERE c.user_id=? "
            "ORDER BY COALESCE((SELECT MAX(m.created_at) FROM chat_messages m "
            "WHERE m.conversation_id=c.id), c.created_at) DESC, c.created_at DESC, c.id DESC "
            "LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [r["id"] for r in rows]
    except Exception as e:
        # Re-raise: an error must not look like "no conversations".
        logger.error(f"db_store.list_conversation_ids_for_user failed: {e}")
        raise
    finally:
        conn.close()


def save_chat_message(conversation_id: str, role: str, content: str) -> None:
    if not conversation_id:
        return
    conn = _get_conn()
    try:
        _execute(conn,
            "INSERT INTO chat_messages (conversation_id, role, content) VALUES (?, ?, ?)",
            (conversation_id, role, content),
        )
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.save_chat_message failed: {e}")
    finally:
        conn.close()


def load_chat_history(conversation_id: str) -> list[dict]:
    conn = _get_conn()
    try:
        rows = _execute(conn,
            "SELECT role, content FROM chat_messages WHERE conversation_id=? ORDER BY created_at, id",
            (conversation_id,),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in rows]
    except Exception as e:
        logger.error(f"db_store.load_chat_history failed: {e}")
        return []
    finally:
        conn.close()


_SUMMARY_TITLE_MAX = 60  # total length including the trailing ellipsis


def _conversation_title(first_user_message: str | None) -> str:
    """Title for the history list: first user message, whitespace collapsed,
    at most _SUMMARY_TITLE_MAX characters including a trailing '…' when cut."""
    text = " ".join((first_user_message or "").split())
    if not text:
        return "Untitled chat"
    if len(text) > _SUMMARY_TITLE_MAX:
        return text[: _SUMMARY_TITLE_MAX - 1].rstrip() + "…"
    return text


def get_conversation_summaries(conversation_ids: list[str]) -> list[dict]:
    """Summaries (id, title, last_message_at, message_count) for the given
    conversation ids, newest activity first. Ids with no stored messages are
    omitted. DB errors propagate (see the except below). One connection, two queries, no other store call while it's held
    (pooled-connection rule)."""
    ids = list(dict.fromkeys(i for i in conversation_ids if i))
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    conn = _get_conn()
    try:
        stats = _execute(conn,
            "SELECT conversation_id, COUNT(*) AS message_count, "
            "MAX(created_at) AS last_message_at, MAX(id) AS last_id "
            f"FROM chat_messages WHERE conversation_id IN ({placeholders}) "
            "GROUP BY conversation_id",
            tuple(ids),
        ).fetchall()
        first_user = _execute(conn,
            "SELECT conversation_id, content FROM chat_messages WHERE id IN ("
            "SELECT MIN(id) FROM chat_messages "
            f"WHERE role = 'user' AND conversation_id IN ({placeholders}) "
            "GROUP BY conversation_id)",
            tuple(ids),
        ).fetchall()
    except Exception as e:
        # Unlike load_chat_history, do NOT swallow: the browser prunes ids the
        # server reports as empty, so a transient error must surface as an error.
        logger.error(f"db_store.get_conversation_summaries failed: {e}")
        raise
    finally:
        conn.close()

    titles = {r["conversation_id"]: r["content"] for r in first_user}
    rows = [
        (
            _ts_str(r["last_message_at"]) or "",
            int(r["last_id"]),
            {
                "conversation_id": r["conversation_id"],
                "title": _conversation_title(titles.get(r["conversation_id"])),
                "last_message_at": _ts_str(r["last_message_at"]),
                "message_count": int(r["message_count"]),
            },
        )
        for r in stats
    ]
    rows.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [t[2] for t in rows]


def list_runs(limit: int = 1000) -> list[dict]:
    conn = _get_conn()
    try:
        rows = _execute(conn,
            """
            SELECT r.id, r.location, r.province, r.status, r.created_at,
                   COUNT(rr.id) AS target_count,
                   MAX(rr.final_score) AS top_score,
                   (SELECT tier FROM run_results
                    WHERE run_id = r.id ORDER BY final_score DESC LIMIT 1) AS top_tier
            FROM runs r
            INNER JOIN reports rep ON rep.run_id = r.id
            LEFT JOIN run_results rr ON rr.run_id = r.id
            WHERE r.status IN ('done', 'failed')
            GROUP BY r.id
            ORDER BY r.created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"db_store.list_runs failed: {e}")
        return []
    finally:
        conn.close()


def load_run(run_id: str) -> dict | None:
    conn = _get_conn()
    try:
        run_row = _execute(conn, "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not run_row:
            return None
        result_rows = _execute(conn,
            """SELECT rr.geo_score, rr.web_score, rr.final_score, rr.tier,
                      rr.assessment, rr.opportunities, rr.risks,
                      rr.solar_irradiance, rr.solar_yield_kwh, rr.pop_density,
                      COALESCE(m.name, '')     AS municipality_name,
                      COALESCE(m.province, '') AS province,
                      COALESCE(m.region, '')   AS region,
                      m.income_class, m.population,
                      m.lat, m.lon,
                      g.solar_irradiance AS gs_solar_irradiance,
                      g.pop_density      AS gs_pop_density
               FROM run_results rr
               LEFT JOIN municipalities m ON m.id = rr.municipality_id
               LEFT JOIN geo_scores g    ON g.municipality_id = rr.municipality_id
               WHERE rr.run_id = ?
               ORDER BY rr.final_score DESC""",
            (run_id,),
        ).fetchall()
        top_targets = []
        geojson_features = []
        for r in result_rows:
            solar_irr   = r["solar_irradiance"] or r["gs_solar_irradiance"] or 5.0
            pop_dens    = r["pop_density"]       or r["gs_pop_density"]       or 0.0
            solar_yield = r["solar_yield_kwh"]   or round(solar_irr * 365 * 0.80, 0)
            muni_name   = r["municipality_name"] or ""
            province    = r["province"] or ""
            top_targets.append({
                "municipality":     muni_name,
                "province":         province,
                "region":           r["region"] or "",
                "income_class":     r["income_class"] or "",
                "population":       r["population"] or 0,
                "geo_score":        r["geo_score"],
                "web_score":        r["web_score"],
                "final_score":      r["final_score"],
                "tier":             r["tier"],
                "assessment":       r["assessment"] or "",
                "opportunity":      (json.loads(r["opportunities"] or "[]") or [""])[0],
                "risk":             (json.loads(r["risks"] or "[]") or [""])[0],
                "solar_irradiance": solar_irr,
                "solar_yield_kwh":  solar_yield,
                "pop_density":      pop_dens,
                "lat":              r["lat"],
                "lon":              r["lon"],
            })
            if r["lat"] and r["lon"]:
                geojson_features.append({
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                    "properties": {
                        "name":      muni_name,
                        "province":  province,
                        "geo_score": r["geo_score"],
                    },
                })
        geo_geojson = json.dumps({"type": "FeatureCollection", "features": geojson_features}) if geojson_features else None
        report_row = _execute(conn,
            "SELECT markdown, file_path FROM reports WHERE run_id=? LIMIT 1",
            (run_id,),
        ).fetchone()
        return {
            "run_id":          run_row["id"],
            "location":        run_row["location"],
            "top_targets":     top_targets,
            "geo_geojson":     geo_geojson,
            "report_markdown": report_row["markdown"] if report_row else "",
            "report_path":     report_row["file_path"] if report_row else None,
            "errors":          [],
            "status":          run_row["status"],
        }
    except Exception as e:
        logger.error(f"db_store.load_run failed: {e}")
        return None
    finally:
        conn.close()


def list_reports() -> list[dict]:
    conn = _get_conn()
    try:
        rows = _execute(conn,
            "SELECT id, slug, province, municipality, markdown FROM reports ORDER BY created_at DESC",
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"db_store.list_reports failed: {e}")
        return []
    finally:
        conn.close()


def get_municipality_id(name: str, province: str) -> int | None:
    conn = _get_conn()
    try:
        row = _execute(conn,
            "SELECT id FROM municipalities WHERE name=? AND province=?",
            (name, province),
        ).fetchone()
        return row["id"] if row else None
    except Exception as e:
        logger.error(f"db_store.get_municipality_id failed: {e}")
        return None
    finally:
        conn.close()


def get_latest_scored_municipalities() -> list[dict]:
    """
    One row per municipality. Assessment fields (final_score, web_score,
    assessment) are None and opportunities/risks are [] unless the latest 'done'
    run's run_results row for that municipality completed at or after the
    municipality's geo_scores.computed_at — i.e. its basis is current.

    tier is never read from the stored run_results.tier column — it's
    recomputed here from final_score via synthesis.tier_of() every time, so a
    municipality can never show a score without a matching tier (or a stale/
    hand-edited tier that disagrees with its score). See synthesis.tier_of
    docstring: it's the single source of truth for tier labeling.
    """
    from app.services.synthesis import tier_of  # call-time import: avoids a
    # module-load-time dependency from the db layer on the services layer.

    conn = _get_conn()
    try:
        geo_rows = _execute(conn,
            """SELECT m.id AS municipality_id, m.name, m.province, m.region,
                      m.lat, m.lon, m.population, m.income_class,
                      g.geo_score, g.computed_at AS geo_computed_at
               FROM municipalities m
               LEFT JOIN geo_scores g ON g.municipality_id = m.id"""
        ).fetchall()

        current_rows = _execute(conn,
            """SELECT rr.municipality_id, rr.final_score, rr.web_score, rr.tier,
                      rr.assessment, rr.opportunities, rr.risks, r.completed_at,
                      rr.solar_irradiance, rr.solar_yield_kwh, rr.pop_density
               FROM run_results rr
               JOIN runs r ON r.id = rr.run_id AND r.status = 'done'
               JOIN geo_scores g ON g.municipality_id = rr.municipality_id
               WHERE rr.assessment IS NOT NULL
                 AND r.completed_at >= g.computed_at"""
        ).fetchall()
    except Exception as e:
        logger.error(f"db_store.get_latest_scored_municipalities failed: {e}")
        return []
    finally:
        conn.close()

    latest: dict[int, sqlite3.Row] = {}
    for row in current_rows:
        mid = row["municipality_id"]
        if mid not in latest or row["completed_at"] > latest[mid]["completed_at"]:
            latest[mid] = row

    result = []
    for g in geo_rows:
        mid = g["municipality_id"]
        cur = latest.get(mid)
        result.append({
            "municipality_id": mid,
            "name":            g["name"],
            "province":        g["province"],
            "region":          g["region"],
            "lat":             g["lat"],
            "lon":             g["lon"],
            "population":      g["population"],
            "income_class":    g["income_class"],
            "geo_score":       g["geo_score"],
            "final_score":     cur["final_score"] if cur else None,
            "web_score":       cur["web_score"] if cur else None,
            "tier":            tier_of(cur["final_score"]) if cur else None,
            "assessment":      cur["assessment"] if cur else None,
            "opportunities":   json.loads(cur["opportunities"]) if cur and cur["opportunities"] else [],
            "risks":           json.loads(cur["risks"]) if cur and cur["risks"] else [],
            "solar_irradiance": cur["solar_irradiance"] if cur else None,
            "solar_yield_kwh":  cur["solar_yield_kwh"] if cur else None,
            "pop_density":      cur["pop_density"] if cur else None,
        })
    return result


def register_kb_doc(municipality_id: int, province: str, file_path: str, run_id: str) -> list[str]:
    """Insert a new current kb_doc row for a municipality, marking any previously
    current row(s) for that municipality as superseded. Returns the file_path(s)
    of the rows just superseded, so the caller can delete those files from disk."""
    conn = _get_conn()
    try:
        superseded = [
            r["file_path"] for r in _execute(conn,
                "SELECT file_path FROM kb_docs WHERE municipality_id=? AND is_current=1",
                (municipality_id,),
            ).fetchall()
        ]
        _execute(conn,
            "UPDATE kb_docs SET is_current=0 WHERE municipality_id=? AND is_current=1",
            (municipality_id,),
        )
        _execute(conn,
            "INSERT INTO kb_docs (municipality_id, province, file_path, run_id) VALUES (?,?,?,?)",
            (municipality_id, province, file_path, run_id),
        )
        conn.commit()
        return superseded
    except Exception as e:
        logger.error(f"db_store.register_kb_doc failed: {e}")
        return []
    finally:
        conn.close()


def get_current_kb_docs(province: str | None = None, municipality_id: int | None = None) -> list[dict]:
    """Current (is_current=1) kb_docs rows, optionally filtered by province and/or municipality_id."""
    conn = _get_conn()
    try:
        query = "SELECT * FROM kb_docs WHERE is_current=1"
        params: list = []
        if province is not None:
            query += " AND province=?"
            params.append(province)
        if municipality_id is not None:
            query += " AND municipality_id=?"
            params.append(municipality_id)
        return [dict(r) for r in _execute(conn, query, params).fetchall()]
    except Exception as e:
        logger.error(f"db_store.get_current_kb_docs failed: {e}")
        return []
    finally:
        conn.close()


def _ts_str(value) -> str | None:
    """Postgres returns TIMESTAMP columns as datetime; SQLite returns text.
    Normalise to the SQLite text form so callers compare/serialise one type."""
    return None if value is None else str(value)


def get_latest_report_for_province(province: str) -> dict | None:
    """Most recently created report row for a province, or None."""
    conn = _get_conn()
    try:
        row = _execute(conn,
            """SELECT markdown, file_path, created_at FROM reports
               WHERE province = ? ORDER BY created_at DESC LIMIT 1""",
            (province,),
        ).fetchone()
        if not row:
            return None
        report = dict(row)
        report["created_at"] = _ts_str(report["created_at"])
        return report
    except Exception as e:
        logger.error(f"db_store.get_latest_report_for_province failed: {e}")
        return None
    finally:
        conn.close()


def latest_assessment_time_for_province(province: str) -> str | None:
    """Completion time of the most recent current assessment among the province's
    municipalities, or None if none are assessed yet. Used to detect a stale report."""
    conn = _get_conn()
    try:
        row = _execute(conn,
            """SELECT MAX(r.completed_at) AS latest
               FROM run_results rr
               JOIN runs r ON r.id = rr.run_id AND r.status = 'done'
               JOIN municipalities m ON m.id = rr.municipality_id
               JOIN geo_scores g ON g.municipality_id = rr.municipality_id
               WHERE m.province = ?
                 AND rr.assessment IS NOT NULL
                 AND r.completed_at >= g.computed_at""",
            (province,),
        ).fetchone()
        return _ts_str(row["latest"]) if row else None
    except Exception as e:
        logger.error(f"db_store.latest_assessment_time_for_province failed: {e}")
        return None
    finally:
        conn.close()


def latest_report_times_by_province() -> dict[str, str | None]:
    """{province: created_at of its newest report} for every province with a report,
    in one query (the admin list would otherwise do one round trip per province)."""
    conn = _get_conn()
    try:
        rows = _execute(conn,
            "SELECT province, MAX(created_at) AS created_at FROM reports GROUP BY province",
        ).fetchall()
        return {r["province"]: _ts_str(r["created_at"]) for r in rows}
    except Exception as e:
        logger.error(f"db_store.latest_report_times_by_province failed: {e}")
        return {}
    finally:
        conn.close()


def latest_assessment_times_by_province() -> dict[str, str | None]:
    """Bulk form of latest_assessment_time_for_province: {province: time} in one query."""
    conn = _get_conn()
    try:
        rows = _execute(conn,
            """SELECT m.province AS province, MAX(r.completed_at) AS latest
               FROM run_results rr
               JOIN runs r ON r.id = rr.run_id AND r.status = 'done'
               JOIN municipalities m ON m.id = rr.municipality_id
               JOIN geo_scores g ON g.municipality_id = rr.municipality_id
               WHERE rr.assessment IS NOT NULL
                 AND r.completed_at >= g.computed_at
               GROUP BY m.province""",
        ).fetchall()
        return {r["province"]: _ts_str(r["latest"]) for r in rows}
    except Exception as e:
        logger.error(f"db_store.latest_assessment_times_by_province failed: {e}")
        return {}
    finally:
        conn.close()


def get_score_breakdown(municipality_id: int) -> dict | None:
    """Every raw and normalized input behind a municipality's geo_score, web_score,
    and final_score, plus the weights applied — for a transparent score breakdown
    in the UI. Returns None if the municipality has no geo_scores row yet."""
    conn = _get_conn()
    try:
        geo_row = _execute(conn,
            """SELECT g.solar_irradiance, g.solar_norm, g.income_score,
                      g.pop_density, g.pop_density_norm, g.geo_score,
                      m.income_class
               FROM geo_scores g JOIN municipalities m ON m.id = g.municipality_id
               WHERE g.municipality_id = ?""",
            (municipality_id,),
        ).fetchone()
        if geo_row is None:
            return None

        web_row = _execute(conn,
            """SELECT business_count, avg_price_level, places_data, web_score
               FROM web_intel_cache WHERE municipality_id = ?""",
            (municipality_id,),
        ).fetchone()

    except Exception as e:
        logger.error(f"db_store.get_score_breakdown failed: {e}")
        return None
    finally:
        conn.close()

    # Looked up after conn is released: get_latest_scored_municipalities() checks
    # out its own pooled connection, and holding one while waiting for a second
    # can exhaust the pool under concurrent requests.
    current = next(
        (r for r in get_latest_scored_municipalities() if r["municipality_id"] == municipality_id),
        None,
    )

    income_norm = (geo_row["income_score"] - 1) / 5.0 if geo_row["income_score"] else 0.0
    breakdown = {
        "weights": {"solar": config.WEIGHTS["solar"], "income": config.WEIGHTS["income"],
                    "population": config.WEIGHTS["population"]},
        "geo": {
            "solar_irradiance": geo_row["solar_irradiance"],
            "solar_norm":       geo_row["solar_norm"],
            "income_class":     geo_row["income_class"],
            "income_score":     geo_row["income_score"],
            "income_norm":      income_norm,
            "pop_density":      geo_row["pop_density"],
            "pop_density_norm": geo_row["pop_density_norm"],
            "geo_score":        geo_row["geo_score"],
        },
        "web": None,
        "final_weights": {"geo": config.FINAL_GEO_WEIGHT, "web": config.FINAL_WEB_WEIGHT},
        "final_score": current["final_score"] if current else None,
    }

    if web_row is not None:
        places = json.loads(web_row["places_data"]) if web_row["places_data"] else {}
        business_count     = places.get("business_count", web_row["business_count"] or 0)
        avg_price_level    = places.get("avg_price_level", web_row["avg_price_level"] or 0)
        avg_rating         = places.get("avg_rating", 0)
        commercial_anchors = places.get("commercial_anchors", 0)
        biz_density   = min(business_count / 20, 1.0)
        price_signal  = min(avg_price_level / 4, 1.0)
        rating_signal = max((avg_rating - 1.0) / 4.0, 0) if avg_rating else 0
        anchor_signal = min(commercial_anchors / 5, 1.0)
        breakdown["web"] = {
            "weights": {"business_density": 0.35, "price_signal": 0.25,
                        "rating_signal": 0.25, "anchor_signal": 0.15},
            "business_count":     business_count,
            "business_density":   biz_density,
            "avg_price_level":    avg_price_level,
            "price_signal":       price_signal,
            "avg_rating":         avg_rating,
            "rating_signal":      rating_signal,
            "commercial_anchors": commercial_anchors,
            "anchor_signal":      anchor_signal,
            "web_score":          web_row["web_score"],
        }

    return breakdown


# --- Usage, visits, user tracking ----------------------------------------

def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _cutoff_day(days: int) -> str:
    d = datetime.strptime(_today(), "%Y-%m-%d") - timedelta(days=days)
    return d.strftime("%Y-%m-%d")


def touch_user(user_id: str, email: str | None, is_anonymous: bool, ip: str | None) -> None:
    now = _now_iso()
    anon = 1 if is_anonymous else 0
    conn = _get_conn()
    try:
        _execute(conn,
            "INSERT INTO users_seen (user_id, email, is_anonymous, first_seen, last_seen, last_ip) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET email=excluded.email, "
            "is_anonymous=excluded.is_anonymous, last_seen=excluded.last_seen, "
            # A registered (incl. upgraded) user keeps no IP: drop the guest-era one.
            "last_ip=CASE WHEN excluded.is_anonymous=1 "
            "THEN COALESCE(excluded.last_ip, users_seen.last_ip) ELSE NULL END",
            (user_id, email, anon, now, now, ip if is_anonymous else None))
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.touch_user failed: {e}")
    finally:
        conn.close()


def try_consume_message(user_id: str, ip: str | None, is_anonymous: bool) -> str | None:
    """Check limits and, if allowed, count the message, on one connection in
    one transaction. Returns None if accepted, else the limit code
    ('guest_limit' | 'ip_limit' | 'daily_limit'); a rejection counts nothing."""
    today = _today()
    conn = _get_conn()
    try:
        if is_anonymous:
            row = _execute(conn,
                "SELECT COALESCE(SUM(count), 0) AS n FROM chat_usage WHERE user_id=?",
                (user_id,)).fetchone()
            if row["n"] >= config.GUEST_MESSAGE_LIMIT:
                return "guest_limit"
            if ip:
                row = _execute(conn,
                    "SELECT COALESCE(SUM(count), 0) AS n FROM ip_usage WHERE ip=? AND day=?",
                    (ip, today)).fetchone()
                if row["n"] >= config.GUEST_IP_DAILY_LIMIT:
                    return "ip_limit"
        else:
            row = _execute(conn,
                "SELECT COALESCE(SUM(count), 0) AS n FROM chat_usage WHERE user_id=? AND day=?",
                (user_id, today)).fetchone()
            if row["n"] >= config.USER_DAILY_LIMIT:
                return "daily_limit"
        _execute(conn,
            "INSERT INTO chat_usage (user_id, day, count) VALUES (?, ?, 1) "
            "ON CONFLICT (user_id, day) DO UPDATE SET count = chat_usage.count + 1",
            (user_id, today))
        if is_anonymous and ip:
            _execute(conn,
                "INSERT INTO ip_usage (ip, day, count) VALUES (?, ?, 1) "
                "ON CONFLICT (ip, day) DO UPDATE SET count = ip_usage.count + 1",
                (ip, today))
        conn.commit()
        return None
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def get_usage(user_id: str, is_anonymous: bool) -> int:
    """Guest: lifetime total. Registered: today's count."""
    conn = _get_conn()
    try:
        if is_anonymous:
            row = _execute(conn,
                "SELECT COALESCE(SUM(count), 0) AS n FROM chat_usage WHERE user_id=?",
                (user_id,)).fetchone()
        else:
            row = _execute(conn,
                "SELECT COALESCE(SUM(count), 0) AS n FROM chat_usage WHERE user_id=? AND day=?",
                (user_id, _today())).fetchone()
        return int(row["n"])
    finally:
        conn.close()


def record_visit(visitor_id: str) -> None:
    if not visitor_id:
        return
    conn = _get_conn()
    try:
        _execute(conn,
            "INSERT INTO visits (visitor_id, day) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (visitor_id, _today()))
        conn.commit()
    except Exception as e:
        logger.error(f"db_store.record_visit failed: {e}")
    finally:
        conn.close()


def visitor_counts(days: int = 30) -> list[dict]:
    conn = _get_conn()
    try:
        rows = _execute(conn,
            "SELECT day, COUNT(*) AS visitors FROM visits WHERE day > ? "
            "GROUP BY day ORDER BY day DESC",
            (_cutoff_day(days),)).fetchall()
        return [{"day": r["day"], "visitors": int(r["visitors"])} for r in rows]
    finally:
        conn.close()


def list_user_usage() -> list[dict]:
    conn = _get_conn()
    try:
        rows = _execute(conn,
            "SELECT u.user_id, u.email, u.is_anonymous, u.first_seen, u.last_seen, u.last_ip, "
            "COALESCE((SELECT SUM(count) FROM chat_usage c WHERE c.user_id=u.user_id AND c.day=?), 0) AS used_today, "
            "COALESCE((SELECT SUM(count) FROM chat_usage c WHERE c.user_id=u.user_id), 0) AS used_total "
            "FROM users_seen u ORDER BY u.last_seen DESC",
            (_today(),)).fetchall()
        return [{
            "user_id": r["user_id"], "email": r["email"],
            "is_anonymous": bool(r["is_anonymous"]),
            "first_seen": r["first_seen"], "last_seen": r["last_seen"],
            "last_ip": r["last_ip"],
            "used_today": int(r["used_today"]), "used_total": int(r["used_total"]),
        } for r in rows]
    finally:
        conn.close()


def purge_old_records(days: int = 90) -> dict:
    """Delete ip_usage/visits/chat messages older than `days`, conversations left
    with no messages and older than `days`, and null any stored (guest-era) IP
    of users not seen since. Returns the number of rows affected per kind."""
    cutoff = _cutoff_day(days)
    conn = _get_conn()
    try:
        g = _execute(conn,
            "UPDATE users_seen SET last_ip=NULL "
            "WHERE last_ip IS NOT NULL AND last_seen < ?", (cutoff,)).rowcount
        i = _execute(conn, "DELETE FROM ip_usage WHERE day < ?", (cutoff,)).rowcount
        v = _execute(conn, "DELETE FROM visits WHERE day < ?", (cutoff,)).rowcount
        m = _execute(conn, "DELETE FROM chat_messages WHERE created_at < ?", (cutoff,)).rowcount
        c = _execute(conn,
            "DELETE FROM conversations WHERE created_at < ? "
            "AND NOT EXISTS (SELECT 1 FROM chat_messages "
            "WHERE chat_messages.conversation_id = conversations.id)", (cutoff,)).rowcount
        conn.commit()
        return {"guest_ips": g, "ip_usage": i, "visits": v, "chat_messages": m, "conversations": c}
    finally:
        conn.close()
