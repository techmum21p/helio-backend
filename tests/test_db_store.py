"""
Ported/trimmed from ../../../helio/tests/test_db_store.py (fixture style kept
identical — monkeypatch config.HELIO_DB to a temp DB, reload app.db.store so
_create_schema()/_migrate() run against it). Full coverage lives in the
source repo; this subset exercises the staleness-aware read paths the live
API actually depends on (get_latest_scored_municipalities, get_score_breakdown,
get_latest_report_for_province, kb_docs) plus basic write paths.
"""
import sqlite3

import pytest

from app import config

SCHEMA_SQL = """
CREATE TABLE municipalities (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, province TEXT NOT NULL,
    region TEXT NOT NULL, lat REAL, lon REAL, area_km2 REAL,
    population INTEGER, income_class TEXT
);
CREATE TABLE geo_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    municipality_id INTEGER NOT NULL UNIQUE,
    solar_irradiance REAL, solar_norm REAL, income_score REAL,
    pop_density REAL, pop_density_norm REAL, geo_score REAL,
    computed_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE runs (
    id TEXT PRIMARY KEY, location TEXT NOT NULL, province TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    completed_at DATETIME, error TEXT
);
CREATE TABLE run_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    municipality_id INTEGER, geo_score REAL, web_score REAL,
    final_score REAL, tier TEXT, assessment TEXT, opportunities TEXT, risks TEXT
);
CREATE TABLE web_intel_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT, municipality_id INTEGER NOT NULL UNIQUE,
    business_count INTEGER, avg_price_level REAL, places_data TEXT,
    tavily_snippets TEXT, fetched_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME
);
CREATE TABLE conversations (
    id TEXT PRIMARY KEY, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
    role TEXT NOT NULL, content TEXT NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    province TEXT, municipality TEXT, slug TEXT NOT NULL UNIQUE,
    markdown TEXT NOT NULL, file_path TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE kb_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    municipality_id INTEGER NOT NULL,
    province TEXT NOT NULL,
    file_path TEXT NOT NULL,
    run_id TEXT NOT NULL,
    generated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    is_current INTEGER NOT NULL DEFAULT 1
);
"""


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    db_path = tmp_path / "test_helio.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "HELIO_DB", db_path)
    import importlib
    import app.db.store as store
    importlib.reload(store)
    yield db_path


def test_create_run_inserts_row(fresh_db):
    from app.db.store import create_run
    create_run("abc123", "Laguna", "Laguna")
    conn = sqlite3.connect(str(fresh_db))
    row = conn.execute("SELECT * FROM runs WHERE id='abc123'").fetchone()
    conn.close()
    assert row is not None
    assert row[1] == "Laguna"
    assert row[3] == "running"


def test_complete_run_inserts_results(fresh_db):
    from app.db.store import create_run, complete_run
    create_run("run1", "Laguna", "Laguna")
    targets = [
        {"municipality": "San Pablo", "province": "Laguna", "geo_score": 0.7,
         "web_score": 0.4, "final_score": 0.61, "tier": "HIGH",
         "assessment": "Good", "opportunity": "Solar", "risk": "Rain"},
    ]
    complete_run("run1", targets)
    conn = sqlite3.connect(str(fresh_db))
    count = conn.execute("SELECT COUNT(*) FROM run_results WHERE run_id='run1'").fetchone()[0]
    conn.close()
    assert count == 1


def test_get_latest_scored_municipalities_excludes_stale_assessment(fresh_db):
    from app.db.store import get_latest_scored_municipalities
    conn = sqlite3.connect(str(fresh_db))
    conn.execute(
        "INSERT INTO municipalities (id, name, province, region, lat, lon, population, income_class) "
        "VALUES (1, 'Biñan', 'Laguna', 'Region IV-A', 14.33, 121.08, 407437, '1st')"
    )
    conn.execute(
        "INSERT INTO geo_scores (municipality_id, geo_score, computed_at) "
        "VALUES (1, 0.72, '2026-07-08 11:37:53')"
    )
    conn.execute(
        "INSERT INTO runs (id, location, province, status, completed_at) "
        "VALUES ('old_run', 'Laguna', 'Laguna', 'done', '2026-07-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO run_results (run_id, municipality_id, geo_score, web_score, final_score, "
        "tier, assessment, opportunities, risks) "
        "VALUES ('old_run', 1, 0.72, 0.5, 0.65, 'MEDIUM', 'stale text', '[]', '[]')"
    )
    conn.commit()
    conn.close()

    rows = get_latest_scored_municipalities()
    assert len(rows) == 1
    assert rows[0]["name"] == "Biñan"
    assert rows[0]["geo_score"] == 0.72
    assert rows[0]["assessment"] is None
    assert rows[0]["final_score"] is None


def test_get_latest_scored_municipalities_includes_current_assessment(fresh_db):
    from app.db.store import get_latest_scored_municipalities
    conn = sqlite3.connect(str(fresh_db))
    conn.execute(
        "INSERT INTO municipalities (id, name, province, region, lat, lon, population, income_class) "
        "VALUES (2, 'Jolo', 'Sulu', 'Region IX', 6.05, 121.0, 122831, '2nd')"
    )
    conn.execute(
        "INSERT INTO geo_scores (municipality_id, geo_score, computed_at) "
        "VALUES (2, 0.81, '2026-07-08 11:37:53')"
    )
    conn.execute(
        "INSERT INTO runs (id, location, province, status, completed_at) "
        "VALUES ('new_run', 'Sulu', 'Sulu', 'done', '2026-07-09 01:00:00')"
    )
    conn.execute(
        "INSERT INTO run_results (run_id, municipality_id, geo_score, web_score, final_score, "
        "tier, assessment, opportunities, risks) "
        "VALUES ('new_run', 2, 0.81, 0.4, 0.71, 'HIGH', 'current text', '[\"opp\"]', '[\"risk\"]')"
    )
    conn.commit()
    conn.close()

    rows = get_latest_scored_municipalities()
    assert rows[0]["assessment"] == "current text"
    assert rows[0]["final_score"] == 0.71
    assert rows[0]["opportunities"] == ["opp"]


def test_get_score_breakdown_returns_none_without_geo_row(fresh_db):
    from app.db.store import get_score_breakdown
    assert get_score_breakdown(999) is None


def test_get_score_breakdown_includes_web_when_cached(fresh_db):
    from app.db.store import get_score_breakdown
    conn = sqlite3.connect(str(fresh_db))
    conn.execute(
        "INSERT INTO municipalities (id, name, province, region, income_class) "
        "VALUES (1, 'Jolo', 'Sulu', 'Region IX', '2nd')"
    )
    conn.execute(
        "INSERT INTO geo_scores (municipality_id, solar_irradiance, solar_norm, income_score, "
        "pop_density, pop_density_norm, geo_score) VALUES (1, 5.4, 0.6, 4, 300.0, 0.3, 0.55)"
    )
    conn.execute(
        "INSERT INTO web_intel_cache (municipality_id, business_count, avg_price_level, "
        "places_data, web_score) VALUES (1, 12, 2.0, '{}', 0.4)"
    )
    conn.commit()
    conn.close()

    breakdown = get_score_breakdown(1)
    assert breakdown["geo"]["geo_score"] == 0.55
    assert breakdown["web"] is not None
    assert breakdown["web"]["web_score"] == 0.4


def test_register_kb_doc_supersedes_previous_current_row(fresh_db):
    from app.db.store import register_kb_doc, get_current_kb_docs
    conn = sqlite3.connect(str(fresh_db))
    conn.execute(
        "INSERT INTO municipalities (id, name, province, region) VALUES (1, 'Jolo', 'Sulu', 'Region IX')"
    )
    conn.commit()
    conn.close()

    register_kb_doc(1, "Sulu", "sulu__jolo__run1.md", "run1")
    superseded = register_kb_doc(1, "Sulu", "sulu__jolo__run2.md", "run2")

    assert superseded == ["sulu__jolo__run1.md"]
    docs = get_current_kb_docs(province="Sulu")
    assert len(docs) == 1
    assert docs[0]["file_path"] == "sulu__jolo__run2.md"


def test_get_latest_report_for_province_returns_most_recent(fresh_db):
    from app.db.store import get_latest_report_for_province
    conn = sqlite3.connect(str(fresh_db))
    conn.execute(
        "INSERT INTO runs (id, location, province, status) VALUES ('r1', 'Laguna', 'Laguna', 'done')"
    )
    conn.execute(
        "INSERT INTO runs (id, location, province, status) VALUES ('r2', 'Laguna', 'Laguna', 'done')"
    )
    conn.execute(
        "INSERT INTO reports (run_id, province, municipality, slug, markdown, file_path, created_at) "
        "VALUES ('r1', 'Laguna', NULL, 'laguna_old', '# old report', 'laguna_old.md', '2026-07-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO reports (run_id, province, municipality, slug, markdown, file_path, created_at) "
        "VALUES ('r2', 'Laguna', NULL, 'laguna_new', '# new report', 'laguna_new.md', '2026-07-09 00:00:00')"
    )
    conn.commit()
    conn.close()

    report = get_latest_report_for_province("Laguna")
    assert report["markdown"] == "# new report"


def test_create_conversation_is_idempotent(fresh_db):
    from app.db.store import create_conversation
    create_conversation("conv1")
    create_conversation("conv1")  # must not raise on second call
    conn = sqlite3.connect(str(fresh_db))
    count = conn.execute("SELECT COUNT(*) FROM conversations WHERE id='conv1'").fetchone()[0]
    conn.close()
    assert count == 1


def test_save_and_load_chat_history_round_trip(fresh_db):
    from app.db.store import create_conversation, save_chat_message, load_chat_history
    create_conversation("conv1")
    save_chat_message("conv1", "user", "What's the top municipality?")
    save_chat_message("conv1", "assistant", "Biñan, Laguna.")

    history = load_chat_history("conv1")

    assert history == [
        {"role": "user", "content": "What's the top municipality?"},
        {"role": "assistant", "content": "Biñan, Laguna."},
    ]


def test_load_chat_history_empty_for_unknown_conversation(fresh_db):
    from app.db.store import load_chat_history
    assert load_chat_history("nonexistent") == []


def test_load_chat_history_orders_by_id_when_timestamps_tie(fresh_db):
    """Regression test for Important 3: SQLite's CURRENT_TIMESTAMP is
    second-granular, so a user turn and its assistant reply can share an
    identical created_at. ORDER BY created_at, id must still return them
    in insertion order."""
    from app.db.store import create_conversation, load_chat_history
    create_conversation("conv1")
    conn = sqlite3.connect(str(fresh_db))
    # Insert two messages with an identical created_at to simulate a tie.
    conn.execute(
        "INSERT INTO chat_messages (conversation_id, role, content, created_at) "
        "VALUES ('conv1', 'assistant', 'second reply', '2026-08-23 10:00:00')"
    )
    conn.execute(
        "INSERT INTO chat_messages (conversation_id, role, content, created_at) "
        "VALUES ('conv1', 'user', 'first message', '2026-08-23 10:00:00')"
    )
    conn.commit()
    conn.close()

    history = load_chat_history("conv1")

    # Both rows share created_at, so without an `id` tiebreaker ORDER BY
    # created_at alone leaves order unspecified. With the fix, rows come
    # back in insertion (id) order — the assistant reply (inserted first
    # above) before the user message (inserted second).
    assert history == [
        {"role": "assistant", "content": "second reply"},
        {"role": "user", "content": "first message"},
    ]


def test_create_conversation_ignores_empty_string_id(fresh_db):
    """Regression test for Minor 8: an empty-string conversation_id must not
    create a conversations row, since save_chat_message already silently
    drops messages for a falsy conversation_id — creating the row would
    leave the caller with a permanently-empty history."""
    from app.db.store import create_conversation
    create_conversation("")
    conn = sqlite3.connect(str(fresh_db))
    count = conn.execute("SELECT COUNT(*) FROM conversations WHERE id=''").fetchone()[0]
    conn.close()
    assert count == 0


def _insert_chat_rows(db_path, rows):
    """rows: (conversation_id, role, content, created_at) tuples, inserted in
    order so the autoincrement ids follow the list order."""
    conn = sqlite3.connect(str(db_path))
    for conv, role, content, ts in rows:
        conn.execute("INSERT OR IGNORE INTO conversations (id) VALUES (?)", (conv,))
        conn.execute(
            "INSERT INTO chat_messages (conversation_id, role, content, created_at) "
            "VALUES (?, ?, ?, ?)",
            (conv, role, content, ts),
        )
    conn.commit()
    conn.close()


def test_get_conversation_summaries_empty_unknown_and_blank_ids(fresh_db):
    from app.db.store import get_conversation_summaries
    assert get_conversation_summaries([]) == []
    assert get_conversation_summaries(["does-not-exist"]) == []
    assert get_conversation_summaries(["", ""]) == []


def test_get_conversation_summaries_returns_title_count_and_last_message(fresh_db):
    from app.db.store import get_conversation_summaries
    _insert_chat_rows(fresh_db, [
        ("c1", "user", "Top opportunities in Cebu", "2026-11-27 10:00:00"),
        ("c1", "assistant", "Here they are.", "2026-11-27 10:00:05"),
        ("c1", "user", "And Bohol?", "2026-11-27 10:01:00"),
    ])
    assert get_conversation_summaries(["c1"]) == [{
        "conversation_id": "c1",
        "title": "Top opportunities in Cebu",
        "last_message_at": "2026-11-27 10:01:00",
        "message_count": 3,
    }]


def test_get_conversation_summaries_orders_by_last_activity_newest_first(fresh_db):
    from app.db.store import get_conversation_summaries
    _insert_chat_rows(fresh_db, [
        ("old", "user", "older chat", "2026-11-27 09:00:00"),
        ("new", "user", "newer chat", "2026-11-27 11:00:00"),
    ])
    result = get_conversation_summaries(["old", "new"])
    assert [s["conversation_id"] for s in result] == ["new", "old"]


def test_get_conversation_summaries_breaks_timestamp_ties_by_latest_message_id(fresh_db):
    """SQLite CURRENT_TIMESTAMP is second-granular: two conversations active in
    the same second must still sort deterministically (later insert first)."""
    from app.db.store import get_conversation_summaries
    _insert_chat_rows(fresh_db, [
        ("a", "user", "first", "2026-11-27 10:00:00"),
        ("b", "user", "second", "2026-11-27 10:00:00"),
    ])
    result = get_conversation_summaries(["a", "b"])
    assert [s["conversation_id"] for s in result] == ["b", "a"]


def test_get_conversation_summaries_collapses_whitespace_and_truncates_to_60(fresh_db):
    from app.db.store import get_conversation_summaries
    messy = "  What   drives\nthe score " + "x" * 100
    _insert_chat_rows(fresh_db, [("c1", "user", messy, "2026-11-27 10:00:00")])
    title = get_conversation_summaries(["c1"])[0]["title"]
    assert title.startswith("What drives the score x")
    assert len(title) == 60
    assert title.endswith("…")


def test_get_conversation_summaries_title_length_boundary(fresh_db):
    from app.db.store import get_conversation_summaries
    exactly_60 = "a" * 60
    sixty_one = "b" * 61
    _insert_chat_rows(fresh_db, [
        ("c60", "user", exactly_60, "2026-11-27 10:00:00"),
        ("c61", "user", sixty_one, "2026-11-27 10:00:01"),
    ])
    by_id = {s["conversation_id"]: s["title"] for s in get_conversation_summaries(["c60", "c61"])}
    assert by_id["c60"] == exactly_60
    assert by_id["c61"] == "b" * 59 + "…"


def test_get_conversation_summaries_title_ignores_assistant_rows_and_falls_back(fresh_db):
    from app.db.store import get_conversation_summaries
    _insert_chat_rows(fresh_db, [
        # assistant row first, user row second: title must come from the user row
        ("mixed", "assistant", "stray assistant text", "2026-11-27 10:00:00"),
        ("mixed", "user", "the real question", "2026-11-27 10:00:01"),
        # assistant-only conversation: no user message at all
        ("asst-only", "assistant", "hello?", "2026-11-27 10:00:02"),
    ])
    by_id = {s["conversation_id"]: s["title"] for s in get_conversation_summaries(["mixed", "asst-only"])}
    assert by_id["mixed"] == "the real question"
    assert by_id["asst-only"] == "Untitled chat"


def test_get_conversation_summaries_dedupes_ids(fresh_db):
    from app.db.store import get_conversation_summaries
    _insert_chat_rows(fresh_db, [("c1", "user", "hi", "2026-11-27 10:00:00")])
    result = get_conversation_summaries(["c1", "c1", "", "c1"])
    assert len(result) == 1
    assert result[0]["message_count"] == 1
