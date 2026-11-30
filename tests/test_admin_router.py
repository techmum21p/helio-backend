"""/admin/* is gated by the ADMIN_EMAILS allowlist via real Supabase-style
tokens (auth_keys + make_token): anything but an admin gets 404."""
import pytest
from fastapi.testclient import TestClient

import app.config as config
import app.routers.admin as admin
from app.main import app
from tests.auth_helpers import make_token

ADMIN_EMAIL = "boss@example.com"


@pytest.fixture(autouse=True)
def _admin_setup(auth_keys, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_EMAILS", frozenset({ADMIN_EMAIL}))


def _admin_headers():
    return {"Authorization": f"Bearer {make_token(sub='admin1', email=ADMIN_EMAIL)}"}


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
    reports = {"Basilan": "2026-11-01 00:00:00"}
    assessments = {"Basilan": "2026-11-20 00:00:00", "Zambales": "2026-11-20 00:00:00"}
    monkeypatch.setattr(admin.db_store, "get_latest_scored_municipalities", lambda: munis)
    monkeypatch.setattr(admin.db_store, "latest_report_times_by_province", lambda: reports)
    monkeypatch.setattr(admin.db_store, "latest_assessment_times_by_province", lambda: assessments)


def test_admin_404_without_token(client, stub_store):
    r = client.get("/admin/reports")
    assert r.status_code == 404
    assert r.json() == {"detail": "Not Found"}


def test_admin_404_for_guest(client, stub_store):
    token = make_token(sub="g1", anonymous=True)
    r = client.get("/admin/reports", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 404


def test_admin_404_for_registered_non_admin(client, stub_store):
    token = make_token(sub="u2", email="user@example.com")
    r = client.get("/admin/reports", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 404


def test_admin_200_for_admin_email(client, stub_store):
    assert client.get("/admin/reports", headers=_admin_headers()).status_code == 200


def test_admin_token_setting_is_gone():
    assert not hasattr(config, "ADMIN_TOKEN")


def test_usage_endpoint_shape(monkeypatch, client):
    monkeypatch.setattr(admin.db_store, "list_user_usage", lambda: [])
    monkeypatch.setattr(admin.db_store, "visitor_counts", lambda days: {"days": days})
    r = client.get("/admin/usage", headers=_admin_headers())
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"users", "visitors"}
    assert body["visitors"] == {"days": 30}


def test_purge_endpoint_returns_counts(monkeypatch, client):
    seen = []
    def fake_purge(days):
        seen.append(days)
        return {"guest_ips": 1, "ip_usage": 2, "visits": 3, "chat_messages": 4, "conversations": 5}
    monkeypatch.setattr(admin.db_store, "purge_old_records", fake_purge)
    r = client.post("/admin/purge", headers=_admin_headers())
    assert r.status_code == 200
    assert set(r.json()) == {"guest_ips", "ip_usage", "visits", "chat_messages", "conversations"}
    assert seen == [90]


def test_usage_and_purge_404_for_non_admin(client):
    assert client.get("/admin/usage").status_code == 404
    assert client.post("/admin/purge").status_code == 404


def test_admin_reports_lists_provinces_with_status(monkeypatch, client, stub_store):
    response = client.get("/admin/reports", headers=AUTH())
    assert response.status_code == 200
    assert response.json() == [
        {"province": "Basilan", "available": True, "created_at": "2026-11-01 00:00:00", "stale": True},
        {"province": "Zambales", "available": False, "created_at": None, "stale": False},
    ]


# --- background report refresh jobs -------------------------------------------

import threading  # noqa: E402
import time  # noqa: E402
from urllib.parse import quote  # noqa: E402

import app.services.report_jobs as report_jobs  # noqa: E402

AUTH = _admin_headers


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
        body = client.get(_refresh_url(province), headers=AUTH()).json()
        if body["state"] in states:
            return body
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {states}; last status {body}")


def test_refresh_runs_dedupes_and_completes(monkeypatch, client, blocking_fake):
    release, calls = blocking_fake

    first = client.post(_refresh_url("Basilan"), headers=AUTH())
    assert first.status_code == 202
    first_body = first.json()
    assert first_body["state"] == "running"
    assert first_body["started_at"] is not None
    assert first_body["finished_at"] is None
    assert first_body["error"] is None

    second = client.post(_refresh_url("Basilan"), headers=AUTH())
    assert second.status_code == 202
    assert second.json()["state"] == "running"
    assert second.json()["started_at"] == first_body["started_at"]

    release.set()
    done = _poll_until(client, "Basilan", {"done"})
    assert done["finished_at"] is not None
    assert done["error"] is None
    assert calls == ["Basilan"]

    third = client.post(_refresh_url("Basilan"), headers=AUTH())
    assert third.status_code == 202
    assert third.json()["state"] in {"running", "done"}
    _poll_until(client, "Basilan", {"done"})
    assert calls == ["Basilan", "Basilan"]


def test_refresh_none_result_is_failed(monkeypatch, client):
    monkeypatch.setattr(report_jobs, "regenerate_province_report", lambda province: None)
    assert client.post(_refresh_url("Basilan"), headers=AUTH()).status_code == 202
    body = _poll_until(client, "Basilan", {"done", "failed"})
    assert body["state"] == "failed"
    assert body["error"] == "No assessed municipalities in Basilan; nothing to build."
    assert body["finished_at"] is not None


def test_refresh_exception_is_failed(monkeypatch, client):

    def boom(province):
        raise RuntimeError("boom")

    monkeypatch.setattr(report_jobs, "regenerate_province_report", boom)
    assert client.post(_refresh_url("Basilan"), headers=AUTH()).status_code == 202
    body = _poll_until(client, "Basilan", {"done", "failed"})
    assert body["state"] == "failed"
    assert body["error"] == "boom"


def test_refresh_url_encoded_province_round_trips(monkeypatch, client, blocking_fake):
    release, calls = blocking_fake
    province = "City of Cebu (Not a Province)"

    assert client.post(_refresh_url(province), headers=AUTH()).status_code == 202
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
    response = client.get(_refresh_url("Zambales"), headers=AUTH())
    assert response.status_code == 200
    assert response.json() == {
        "state": "idle", "started_at": None, "finished_at": None, "error": None,
    }


def test_refresh_routes_require_token(client):
    assert client.post(_refresh_url("Basilan")).status_code == 404
    assert client.get(_refresh_url("Basilan")).status_code == 404
    assert report_jobs._jobs == {}


def test_admin_routes_hidden_from_openapi(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert not [p for p in paths if p.startswith("/admin")]
