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
