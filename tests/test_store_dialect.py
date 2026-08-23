"""Tests for store.py's dialect-detection helper. Does not require a real
Postgres connection — only checks the env-var-driven boolean switch."""
import importlib

import pytest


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
