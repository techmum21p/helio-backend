"""Tests for store.py's dialect-detection helper. Does not require a real
Postgres connection — only checks the env-var-driven boolean switch."""
import importlib
import os

import pytest


@pytest.fixture(autouse=True)
def _restore_store_dialect():
    """monkeypatch restores the DATABASE_URL env var after each test, but the
    already-reloaded app.db.store module keeps its stale DATABASE_URL/
    _is_postgres() state (captured at import time) for the rest of the test
    session unless we reload it back here."""
    yield
    os.environ.pop("DATABASE_URL", None)
    import app.db.store as store
    importlib.reload(store)


def _reload_store(monkeypatch, database_url: str | None):
    if database_url is None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL", database_url)
    import app.db.store as store
    importlib.reload(store)
    return store


def test_is_postgres_false_when_database_url_unset(monkeypatch):
    store = _reload_store(monkeypatch, None)
    assert store._is_postgres() is False


def test_is_postgres_true_when_database_url_set(monkeypatch):
    store = _reload_store(monkeypatch, "postgresql://user:pass@host:5432/db")
    assert store._is_postgres() is True


def test_store_module_state_does_not_leak_across_tests():
    """Regression test for Minor 7: this test does not itself set
    DATABASE_URL, so if the autouse _restore_store_dialect fixture above did
    not reload app.db.store back to its unset state after the previous test
    (which set DATABASE_URL to a postgres URL), the module-level
    DATABASE_URL/_is_postgres() here would still read postgres."""
    assert "DATABASE_URL" not in os.environ
    import app.db.store as store
    assert store._is_postgres() is False
