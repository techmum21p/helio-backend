"""/admin/* is gated by X-Admin-Token vs config.ADMIN_TOKEN: unset/empty token
hides the whole router (404); a missing/wrong header is 401."""
import pytest
from fastapi.testclient import TestClient

import app.config as config
import app.routers.admin as admin
from app.main import app

TOKEN = "test-admin-token"


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def stub_store(monkeypatch):
    munis = [
        {"name": "Tabaco", "province": "Zambales"},
        {"name": "Isabela", "province": "Basilan"},
        {"name": "Lamitan", "province": "Basilan"},
    ]
    reports_by_province = {
        "Basilan": {"markdown": "# R", "file_path": "f", "created_at": "2026-11-01 00:00:00"},
    }
    assessments = {"Basilan": "2026-11-20 00:00:00", "Zambales": "2026-11-20 00:00:00"}
    monkeypatch.setattr(admin.db_store, "get_latest_scored_municipalities", lambda: munis)
    monkeypatch.setattr(
        admin.db_store, "get_latest_report_for_province",
        lambda province: reports_by_province.get(province),
    )
    monkeypatch.setattr(
        admin.db_store, "latest_assessment_time_for_province",
        lambda province: assessments.get(province),
    )


def test_admin_404_when_token_unset(monkeypatch, client, stub_store):
    monkeypatch.setattr(config, "ADMIN_TOKEN", None)
    assert client.get("/admin/reports", headers={"X-Admin-Token": TOKEN}).status_code == 404


def test_admin_404_when_token_empty_string(monkeypatch, client, stub_store):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "")
    assert client.get("/admin/reports", headers={"X-Admin-Token": ""}).status_code == 404


def test_admin_401_without_header(monkeypatch, client, stub_store):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    assert client.get("/admin/reports").status_code == 401


def test_admin_401_with_wrong_token(monkeypatch, client, stub_store):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    response = client.get("/admin/reports", headers={"X-Admin-Token": "wrong"})
    assert response.status_code == 401


def test_admin_401_with_non_ascii_token(monkeypatch, client, stub_store):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    # Non-ASCII header bytes: str compare_digest would raise TypeError; the
    # gate compares UTF-8 bytes, so this must be a clean 401, not a 500.
    response = client.get("/admin/reports", headers={"X-Admin-Token": "tést".encode("utf-8")})
    assert response.status_code == 401


def test_admin_reports_lists_provinces_with_status(monkeypatch, client, stub_store):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    response = client.get("/admin/reports", headers={"X-Admin-Token": TOKEN})
    assert response.status_code == 200
    assert response.json() == [
        {"province": "Basilan", "available": True, "created_at": "2026-11-01 00:00:00", "stale": True},
        {"province": "Zambales", "available": False, "created_at": None, "stale": False},
    ]


def test_admin_401_with_empty_header_when_token_set(monkeypatch, client, stub_store):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    response = client.get("/admin/reports", headers={"X-Admin-Token": ""})
    assert response.status_code == 401


# --- background report refresh jobs -------------------------------------------

import threading  # noqa: E402
import time  # noqa: E402
from urllib.parse import quote  # noqa: E402

import app.services.report_jobs as report_jobs  # noqa: E402

AUTH = {"X-Admin-Token": TOKEN}


@pytest.fixture(autouse=True)
def _reset_jobs_and_block_llm(monkeypatch):
    """Clear job state and make sure no test can reach the real LLM call."""
    report_jobs._jobs.clear()

    def _no_real_llm(province):
        raise AssertionError("real regenerate_province_report must never run in tests")

    monkeypatch.setattr(report_jobs, "regenerate_province_report", _no_real_llm)
    yield
    report_jobs._jobs.clear()


@pytest.fixture
def blocking_fake(monkeypatch):
    release = threading.Event()
    calls = []

    def fake(province):
        calls.append(province)
        release.wait(timeout=5)
        return {"markdown": "# R", "file_path": "f", "created_at": "2026-11-29 00:00:00"}

    monkeypatch.setattr(report_jobs, "regenerate_province_report", fake)
    try:
        yield release, calls
    finally:
        release.set()


def _refresh_url(province):
    return f"/admin/provinces/{quote(province, safe='')}/report/refresh"


def _poll_until(client, province, states, timeout=2.0):
    deadline = time.monotonic() + timeout
    body = None
    while time.monotonic() < deadline:
        body = client.get(_refresh_url(province), headers=AUTH).json()
        if body["state"] in states:
            return body
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {states}; last status {body}")


def test_refresh_runs_dedupes_and_completes(monkeypatch, client, blocking_fake):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    release, calls = blocking_fake

    first = client.post(_refresh_url("Basilan"), headers=AUTH)
    assert first.status_code == 202
    first_body = first.json()
    assert first_body["state"] == "running"
    assert first_body["started_at"] is not None
    assert first_body["finished_at"] is None
    assert first_body["error"] is None

    second = client.post(_refresh_url("Basilan"), headers=AUTH)
    assert second.status_code == 202
    assert second.json()["state"] == "running"
    assert second.json()["started_at"] == first_body["started_at"]

    release.set()
    done = _poll_until(client, "Basilan", {"done"})
    assert done["finished_at"] is not None
    assert done["error"] is None
    assert calls == ["Basilan"]

    third = client.post(_refresh_url("Basilan"), headers=AUTH)
    assert third.status_code == 202
    assert third.json()["state"] in {"running", "done"}
    _poll_until(client, "Basilan", {"done"})
    assert calls == ["Basilan", "Basilan"]


def test_refresh_none_result_is_failed(monkeypatch, client):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(report_jobs, "regenerate_province_report", lambda province: None)
    assert client.post(_refresh_url("Basilan"), headers=AUTH).status_code == 202
    body = _poll_until(client, "Basilan", {"done", "failed"})
    assert body["state"] == "failed"
    assert body["error"] == "No assessed municipalities in Basilan; nothing to build."
    assert body["finished_at"] is not None


def test_refresh_exception_is_failed(monkeypatch, client):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)

    def boom(province):
        raise RuntimeError("boom")

    monkeypatch.setattr(report_jobs, "regenerate_province_report", boom)
    assert client.post(_refresh_url("Basilan"), headers=AUTH).status_code == 202
    body = _poll_until(client, "Basilan", {"done", "failed"})
    assert body["state"] == "failed"
    assert body["error"] == "boom"


def test_refresh_url_encoded_province_round_trips(monkeypatch, client, blocking_fake):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    release, calls = blocking_fake
    province = "City of Cebu (Not a Province)"

    assert client.post(_refresh_url(province), headers=AUTH).status_code == 202
    assert _wait_for_call(calls)
    assert calls == [province]
    assert report_jobs.get_status(province)["state"] == "running"

    release.set()
    _poll_until(client, province, {"done"})
    assert report_jobs.get_status(province)["state"] == "done"


def _wait_for_call(calls, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    return bool(calls)


def test_refresh_status_idle_when_never_run(monkeypatch, client):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    response = client.get(_refresh_url("Zambales"), headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {
        "state": "idle", "started_at": None, "finished_at": None, "error": None,
    }


def test_refresh_routes_require_token(monkeypatch, client):
    monkeypatch.setattr(config, "ADMIN_TOKEN", TOKEN)
    assert client.post(_refresh_url("Basilan")).status_code == 401
    assert client.get(_refresh_url("Basilan")).status_code == 401
    assert report_jobs._jobs == {}


def test_admin_routes_hidden_from_openapi(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert not [p for p in paths if p.startswith("/admin")]
