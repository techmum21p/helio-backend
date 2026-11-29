"""GET /provinces/{p}/report and /report/download serve the stored report only
— they must never trigger the (~90s LLM) regenerate_province_report()."""
import pytest
from fastapi.testclient import TestClient

import app.routers.reports as reports
import app.services.report_gen as report_gen
from app.main import app

STORED = {"markdown": "# R", "file_path": "f", "created_at": "2026-11-01 00:00:00"}


@pytest.fixture(autouse=True)
def no_regeneration(monkeypatch):
    def _sentinel(*args, **kwargs):
        raise AssertionError("regenerate_province_report must not be called on read")

    monkeypatch.setattr(report_gen, "regenerate_province_report", _sentinel)
    # Also guard any name-level import in the router (raising=False: after the
    # change the router no longer imports it at all).
    monkeypatch.setattr(reports, "regenerate_province_report", _sentinel, raising=False)


def _patch_store(monkeypatch, report, latest_assessment):
    monkeypatch.setattr(
        reports.db_store, "get_latest_report_for_province", lambda province: report
    )
    monkeypatch.setattr(
        reports.db_store, "latest_assessment_time_for_province", lambda province: latest_assessment
    )


@pytest.fixture
def client():
    return TestClient(app)


def test_router_does_not_import_regenerate():
    from pathlib import Path

    assert "regenerate_province_report" not in Path(reports.__file__).read_text()


def test_get_report_returns_stored_without_regenerating(monkeypatch, client):
    _patch_store(monkeypatch, dict(STORED), "2026-11-20 00:00:00")
    response = client.get("/provinces/Basilan/report")
    assert response.status_code == 200
    body = response.json()
    assert body["markdown"] == "# R"
    assert body["province"] == "Basilan"
    assert body["available"] is True
    assert body["stale"] is True


def test_get_report_not_stale_when_report_newer(monkeypatch, client):
    _patch_store(monkeypatch, dict(STORED), "2026-10-01 00:00:00")
    body = client.get("/provinces/Basilan/report").json()
    assert body["available"] is True
    assert body["stale"] is False


def test_get_report_not_stale_when_no_assessments(monkeypatch, client):
    _patch_store(monkeypatch, dict(STORED), None)
    body = client.get("/provinces/Basilan/report").json()
    assert body["stale"] is False


def test_get_report_missing_returns_200_unavailable(monkeypatch, client):
    _patch_store(monkeypatch, None, None)
    response = client.get("/provinces/Basilan/report")
    assert response.status_code == 200
    body = response.json()
    assert body["province"] == "Basilan"
    assert body["available"] is False
    assert body["markdown"] == ""
    assert body["message"] == "No report is available yet for Basilan."
    assert body["stale"] is False


def test_missing_report_with_assessments_not_stale(monkeypatch, client):
    _patch_store(monkeypatch, None, "2026-11-20 00:00:00")
    body = client.get("/provinces/Basilan/report").json()
    assert body["available"] is False
    assert body["stale"] is False


def test_download_missing_report_is_404(monkeypatch, client):
    _patch_store(monkeypatch, None, "2026-11-20 00:00:00")
    response = client.get("/provinces/Basilan/report/download")
    assert response.status_code == 404


def test_download_returns_stored_markdown_with_filename(monkeypatch, client):
    _patch_store(monkeypatch, dict(STORED), "2026-11-20 00:00:00")
    response = client.get("/provinces/Basilan/report/download")
    assert response.status_code == 200
    assert response.text == "# R"
    assert response.headers["content-disposition"] == (
        'attachment; filename="Basilan_Solar_Opportunity_Report.md"'
    )


def test_is_stale_helper():
    assert reports._is_stale("X", None) is False


# --- _is_stale unit tests -------------------------------------------------


def _patch_assessment(monkeypatch, latest_assessment):
    monkeypatch.setattr(
        reports.db_store, "latest_assessment_time_for_province", lambda province: latest_assessment
    )


def test_is_stale_false_when_no_report(monkeypatch):
    _patch_assessment(monkeypatch, "2026-11-20 00:00:00")
    assert reports._is_stale("Basilan", None) is False


def test_is_stale_false_when_no_assessment_time(monkeypatch):
    _patch_assessment(monkeypatch, None)
    assert reports._is_stale("Basilan", dict(STORED)) is False


def test_is_stale_true_when_assessment_newer(monkeypatch):
    _patch_assessment(monkeypatch, "2026-11-20 00:00:00")
    assert reports._is_stale("Basilan", dict(STORED)) is True


def test_is_stale_false_when_assessment_older(monkeypatch):
    _patch_assessment(monkeypatch, "2026-10-01 00:00:00")
    assert reports._is_stale("Basilan", dict(STORED)) is False


def test_is_stale_true_when_report_created_at_missing(monkeypatch):
    _patch_assessment(monkeypatch, "2026-11-20 00:00:00")
    assert reports._is_stale("Basilan", {**STORED, "created_at": None}) is True
