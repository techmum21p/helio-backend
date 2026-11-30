import importlib
import sqlite3

import pytest

from app import config


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HELIO_DB", tmp_path / "usage.db")
    import app.db.store as s
    importlib.reload(s)
    return s


def _day(monkeypatch, store, d):
    monkeypatch.setattr(store, "_today", lambda: d)


def _raw(sql, params=()):
    conn = sqlite3.connect(str(config.HELIO_DB))
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def test_guest_cap_is_lifetime_across_days(store, monkeypatch):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 5)
    monkeypatch.setattr(config, "GUEST_IP_DAILY_LIMIT", 100)
    _day(monkeypatch, store, "2026-01-01")
    assert [store.try_consume_message("g", "1.1.1.1", True) for _ in range(3)] == [None] * 3
    _day(monkeypatch, store, "2026-01-02")
    assert [store.try_consume_message("g", "1.1.1.1", True) for _ in range(2)] == [None] * 2
    _day(monkeypatch, store, "2026-01-03")
    assert store.try_consume_message("g", "1.1.1.1", True) == "guest_limit"
    assert store.get_usage("g", True) == 5


def test_ip_cap_spans_guests_and_rejection_counts_nothing(store, monkeypatch):
    monkeypatch.setattr(config, "GUEST_IP_DAILY_LIMIT", 3)
    for g in ("g1", "g2", "g3"):
        assert store.try_consume_message(g, "1.2.3.4", True) is None
    assert store.try_consume_message("g4", "1.2.3.4", True) == "ip_limit"
    assert store.get_usage("g4", True) == 0


def test_registered_daily_cap_resets_next_day(store, monkeypatch):
    monkeypatch.setattr(config, "USER_DAILY_LIMIT", 2)
    _day(monkeypatch, store, "2026-01-01")
    assert store.try_consume_message("u", "1.1.1.1", False) is None
    assert store.try_consume_message("u", "1.1.1.1", False) is None
    assert store.try_consume_message("u", "1.1.1.1", False) == "daily_limit"
    _day(monkeypatch, store, "2026-01-02")
    assert store.try_consume_message("u", "1.1.1.1", False) is None


def test_registered_ignores_ip_cap(store, monkeypatch):
    monkeypatch.setattr(config, "GUEST_IP_DAILY_LIMIT", 1)
    assert store.try_consume_message("u1", "9.9.9.9", False) is None
    assert store.try_consume_message("u2", "9.9.9.9", False) is None


def test_upgrade_keeps_usage_and_switches_to_daily_cap(store, monkeypatch):
    monkeypatch.setattr(config, "GUEST_MESSAGE_LIMIT", 5)
    monkeypatch.setattr(config, "USER_DAILY_LIMIT", 30)
    for _ in range(5):
        assert store.try_consume_message("u", "1.1.1.1", True) is None
    assert store.try_consume_message("u", "1.1.1.1", False) is None
    assert store.get_usage("u", False) == 6


def test_conversation_owner_and_legacy_rows(store):
    store.create_conversation("c", "u1")
    store.create_conversation("c", "u2")
    assert store.conversation_owner("c") == "u1"
    _raw("INSERT INTO conversations (id) VALUES ('legacy')")
    assert store.conversation_owner("legacy") is None
    assert store.conversation_owner("missing") is None
    store.create_conversation("one-arg")
    assert store.conversation_owner("one-arg") is None


def test_list_conversation_ids_for_user_orders_by_recent_activity_and_limits(store):
    for cid, ts in (("a", "2026-01-01 00:00:00"), ("b", "2026-01-02 00:00:00"), ("c", "2026-01-03 00:00:00")):
        _raw("INSERT INTO conversations (id, user_id, created_at) VALUES (?, 'u', ?)", (cid, ts))
    _raw("INSERT INTO conversations (id, user_id) VALUES ('other', 'x')")
    # 'a' has the latest message so it outranks the newer-created 'c'
    _raw("INSERT INTO chat_messages (conversation_id, role, content, created_at) "
         "VALUES ('a', 'user', 'hi', '2026-02-01 00:00:00')")
    assert store.list_conversation_ids_for_user("u") == ["a", "c", "b"]
    assert store.list_conversation_ids_for_user("u", limit=2) == ["a", "c"]
    assert store.list_conversation_ids_for_user("nobody") == []


def test_record_visit_idempotent_and_counts(store, monkeypatch):
    _day(monkeypatch, store, "2026-03-02")
    store.record_visit("v1")
    store.record_visit("v1")
    store.record_visit("v2")
    _day(monkeypatch, store, "2026-03-03")
    store.record_visit("v1")
    assert store.visitor_counts() == [
        {"day": "2026-03-03", "visitors": 1},
        {"day": "2026-03-02", "visitors": 2},
    ]


def test_touch_user_stores_ip_only_for_guests(store):
    store.touch_user("g", None, True, "1.2.3.4")
    store.touch_user("u", "a@b.c", False, "5.6.7.8")
    rows = {r["user_id"]: r for r in store.list_user_usage()}
    assert rows["g"]["last_ip"] == "1.2.3.4" and rows["g"]["is_anonymous"] is True
    assert rows["u"]["last_ip"] is None and rows["u"]["email"] == "a@b.c"
    store.touch_user("g", "g@b.c", False, "9.9.9.9")  # upgrade: guest-era ip dropped
    row = {r["user_id"]: r for r in store.list_user_usage()}["g"]
    assert row["email"] == "g@b.c" and row["is_anonymous"] is False
    assert row["last_ip"] is None


def test_list_user_usage_counts(store, monkeypatch):
    _day(monkeypatch, store, "2026-01-01")
    store.touch_user("u", "a@b.c", False, None)
    store.try_consume_message("u", None, False)
    _day(monkeypatch, store, "2026-01-02")
    store.try_consume_message("u", None, False)
    row = store.list_user_usage()[0]
    assert (row["used_today"], row["used_total"]) == (1, 2)


def test_purge_removes_old_keeps_recent_and_nulls_guest_ip(store, monkeypatch):
    _day(monkeypatch, store, "2026-06-01")
    _raw("INSERT INTO ip_usage (ip, day, count) VALUES ('1.1.1.1', '2026-01-01', 3)")
    _raw("INSERT INTO ip_usage (ip, day, count) VALUES ('2.2.2.2', '2026-05-30', 1)")
    _raw("INSERT INTO visits (visitor_id, day) VALUES ('old', '2026-01-01')")
    _raw("INSERT INTO visits (visitor_id, day) VALUES ('new', '2026-05-30')")
    _raw("INSERT INTO users_seen VALUES ('oldg', NULL, 1, '2026-01-01T00:00:00', '2026-01-01T00:00:00', '1.1.1.1')")
    _raw("INSERT INTO users_seen VALUES ('newg', NULL, 1, '2026-05-30T00:00:00', '2026-05-30T00:00:00', '2.2.2.2')")
    assert store.purge_old_records(90) == {
        "guest_ips": 1, "ip_usage": 1, "visits": 1, "chat_messages": 0, "conversations": 0,
    }
    conn = sqlite3.connect(str(config.HELIO_DB))
    assert [r[0] for r in conn.execute("SELECT ip FROM ip_usage")] == ["2.2.2.2"]
    assert [r[0] for r in conn.execute("SELECT visitor_id FROM visits")] == ["new"]
    ips = dict(conn.execute("SELECT user_id, last_ip FROM users_seen").fetchall())
    conn.close()
    assert ips == {"oldg": None, "newg": "2.2.2.2"}


def test_purge_removes_old_chat_keeps_recent_and_active(store, monkeypatch):
    _day(monkeypatch, store, "2026-06-01")
    for cid in ("old", "mixed", "new"):
        _raw(f"INSERT INTO conversations (id, created_at, user_id) VALUES ('{cid}', '2026-01-01 10:00:00', 'u')")
    _raw("INSERT INTO conversations (id, created_at, user_id) VALUES ('empty_new', '2026-05-30 10:00:00', 'u')")
    _raw("INSERT INTO chat_messages (conversation_id, role, content, created_at) VALUES ('old', 'user', 'a', '2026-01-01 10:00:00')")
    _raw("INSERT INTO chat_messages (conversation_id, role, content, created_at) VALUES ('mixed', 'user', 'b', '2026-01-01 10:00:00')")
    _raw("INSERT INTO chat_messages (conversation_id, role, content, created_at) VALUES ('mixed', 'user', 'c', '2026-05-30 10:00:00')")
    _raw("INSERT INTO chat_messages (conversation_id, role, content, created_at) VALUES ('new', 'user', 'd', '2026-05-30 10:00:00')")
    result = store.purge_old_records(90)
    assert result["chat_messages"] == 2 and result["conversations"] == 1
    conn = sqlite3.connect(str(config.HELIO_DB))
    assert sorted(r[0] for r in conn.execute("SELECT id FROM conversations")) == ["empty_new", "mixed", "new"]
    assert sorted(r[0] for r in conn.execute("SELECT content FROM chat_messages")) == ["c", "d"]
    conn.close()


def test_upgraded_user_has_no_ip_left_for_purge(store, monkeypatch):
    _day(monkeypatch, store, "2026-06-01")
    # anonymous -> registered: the upgrade itself nulls the guest-era IP,
    # so a later age purge has nothing left to clear for this user.
    store.touch_user("up", None, True, "1.1.1.1")
    store.touch_user("up", "a@b.c", False, "2.2.2.2")
    assert store.list_user_usage()[0]["last_ip"] is None
    _raw("UPDATE users_seen SET last_seen='2026-01-01T00:00:00' WHERE user_id='up'")
    assert store.purge_old_records(90)["guest_ips"] == 0
    row = store.list_user_usage()[0]
    assert row["user_id"] == "up" and row["email"] == "a@b.c" and row["last_ip"] is None


def test_migration_adds_user_id_to_legacy_conversations(tmp_path, monkeypatch):
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
    conn.execute("INSERT INTO conversations (id) VALUES ('old')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "HELIO_DB", db)
    import app.db.store as s
    importlib.reload(s)
    s._migrate_conversations_user_id()
    s._migrate_conversations_user_id()  # idempotent
    conn = sqlite3.connect(str(db))
    cols = [r[1] for r in conn.execute("PRAGMA table_info(conversations)")]
    uid = conn.execute("SELECT user_id FROM conversations WHERE id='old'").fetchone()[0]
    conn.close()
    assert "user_id" in cols and uid is None


RLS_TABLES = ("users_seen", "chat_usage", "ip_usage", "visits", "conversations", "chat_messages")


def test_postgres_rls_sql_enables_rls_on_auth_gate_tables(store):
    for t in RLS_TABLES:
        assert f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;" in store.POSTGRES_RLS_SQL
    assert set(store.POSTGRES_RLS_TABLES) == set(RLS_TABLES)
    # The pre-existing seed tables are deliberately left alone.
    for t in ("municipalities", "geo_scores", "runs", "run_results",
              "web_intel_cache", "reports", "kb_docs"):
        assert f"ALTER TABLE {t} " not in store.POSTGRES_RLS_SQL


def test_enable_rls_runs_rls_sql_on_postgres(store, monkeypatch):
    executed = []

    class FakeCursor:
        def execute(self, sql, params=None):
            executed.append(sql)

        def close(self):
            pass

    class FakeConn:
        committed = False

        def cursor(self):
            return FakeCursor()

        def commit(self):
            FakeConn.committed = True

        def close(self):
            pass

    monkeypatch.setattr(store, "_is_postgres", lambda: True)
    monkeypatch.setattr(store, "_get_conn", lambda: FakeConn())
    store._enable_rls()
    assert executed == [store.POSTGRES_RLS_SQL] and FakeConn.committed


def test_enable_rls_is_noop_on_sqlite_and_init_still_works(store):
    store._enable_rls()  # must not touch SQLite (it has no RLS)
    store.touch_user("u", "a@b.c", False, None)
    store.create_conversation("c", "u")
    assert store.conversation_owner("c") == "u"
