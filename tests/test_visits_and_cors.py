import importlib

import pytest
from fastapi.testclient import TestClient

from app import config


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HELIO_DB", tmp_path / "visits.db")
    import app.db.store as s
    importlib.reload(s)
    return s


@pytest.fixture
def client(store):
    from app.main import app
    return TestClient(app)


def test_visit_is_idempotent_and_needs_no_auth(client, store):
    assert client.post("/visit", json={"visitor_id": "v-1"}).status_code == 204
    assert client.post("/visit", json={"visitor_id": "v-1"}).status_code == 204
    assert store.visitor_counts()[0]["visitors"] == 1


@pytest.mark.parametrize("vid", ["", "x" * 65])
def test_visit_rejects_empty_and_overlong_id(client, vid):
    assert client.post("/visit", json={"visitor_id": vid}).status_code == 422


def test_split_csv():
    assert config.split_csv(" a, b ,,") == ["a", "b"]
    assert config.split_csv(None) == []


def _preflight(client, origin):
    return client.options("/chat", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    })


def test_preflight_allows_authorization_header_from_allowed_origin(client):
    r = _preflight(client, "http://localhost:3000")
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_preflight_rejects_other_origin(client):
    r = _preflight(client, "https://evil.example")
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize("cors_env, database_url, expected", [
    (None, "postgresql://x", True),
    ("", "postgresql://x", True),
    ("  ,  ", "postgresql://x", True),
    ("https://helio.example", "postgresql://x", False),
    (None, None, False),
    (None, "", False),
    ("https://helio.example", None, False),
])
def test_cors_default_warning_decision(cors_env, database_url, expected):
    assert config.cors_default_in_production(cors_env, database_url) is expected


def test_startup_runs_90_day_purge(store, monkeypatch):
    from app.main import app
    calls = []
    monkeypatch.setattr(store, "purge_old_records", lambda days=90: calls.append(days) or {})
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
    assert calls == [90]


def test_startup_purge_failure_does_not_block_startup(store, monkeypatch):
    from app.main import app

    def boom(days=90):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "purge_old_records", boom)
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
