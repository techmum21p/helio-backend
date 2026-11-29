"""A failed province-report rebuild must raise (so the admin job ends `failed`)
and must never persist anything: no report file, no reports-table row.

Uses the real regenerate_province_report with a fake report_gen.client and
monkeypatched db_store functions — never a real LLM call or a real DB write.
"""
import threading
import time

import pytest

import app.services.report_gen as report_gen
import app.services.report_jobs as report_jobs

PROVINCE = "Basilan"

_MUNI = {
    "municipality_id": 1, "name": "Isabela", "province": PROVINCE, "region": "BARMM",
    "lat": 6.7, "lon": 121.9, "population": 1000, "income_class": "1st",
    "geo_score": 0.5, "web_score": 0.5, "final_score": 0.5, "tier": "B",
    "assessment": "ok", "opportunities": ["o"], "risks": ["r"],
    "solar_irradiance": 5.0, "solar_yield_kwh": 1300.0, "pop_density": 100.0,
}


class _Block:
    def __init__(self, text):
        self.text = text


class _Response:
    def __init__(self, content):
        self.content = content


class _FakeClient:
    """Stand-in for anthropic.Anthropic: messages.create returns `response`
    or raises `exc`."""

    def __init__(self, response=None, exc=None):
        self._response, self._exc = response, exc
        self.messages = self

    def create(self, **kwargs):
        if self._exc is not None:
            raise self._exc
        return self._response


@pytest.fixture
def calls(monkeypatch):
    """Stub all DB/file I/O and record every write attempt."""
    rec = {"file": [], "create_run": [], "db_save": []}
    monkeypatch.setattr(report_gen.db_store, "get_latest_scored_municipalities", lambda: [dict(_MUNI)])
    monkeypatch.setattr(report_gen.db_store, "get_score_breakdown", lambda municipality_id: None)
    monkeypatch.setattr(
        report_gen.db_store, "get_latest_report_for_province",
        lambda province: {"markdown": "# old", "file_path": "old.md", "created_at": "2026-11-01 00:00:00"},
    )
    monkeypatch.setattr(report_gen, "save_report", lambda *a, **k: rec["file"].append(a) or "r.md")
    monkeypatch.setattr(report_gen.db_store, "create_run", lambda *a, **k: rec["create_run"].append(a))
    monkeypatch.setattr(report_gen.db_store, "save_report", lambda *a, **k: rec["db_save"].append(k))
    monkeypatch.setattr(report_gen, "_discard_report_files", lambda path: rec.setdefault("discarded", []).append(path))
    report_jobs._jobs.clear()
    yield rec
    report_jobs._jobs.clear()


def _llm_fails(monkeypatch):
    monkeypatch.setattr(report_gen, "client", _FakeClient(exc=RuntimeError("provider down")))


def _db_save_fails(monkeypatch):
    monkeypatch.setattr(report_gen, "client", _FakeClient(response=_Response([_Block("# New report")])))

    def boom(**kwargs):
        raise RuntimeError("pool timeout")

    monkeypatch.setattr(report_gen.db_store, "save_report", boom)


def test_llm_failure_raises_and_persists_nothing(monkeypatch, calls):
    _llm_fails(monkeypatch)
    with pytest.raises(Exception):
        report_gen.regenerate_province_report(PROVINCE)
    assert calls["file"] == []
    assert calls["create_run"] == []
    assert calls["db_save"] == []


def test_llm_empty_response_raises_and_persists_nothing(monkeypatch, calls):
    monkeypatch.setattr(report_gen, "client", _FakeClient(response=_Response([])))
    with pytest.raises(RuntimeError):
        report_gen.regenerate_province_report(PROVINCE)
    assert calls["file"] == [] and calls["db_save"] == []


def test_db_save_failure_raises(monkeypatch, calls):
    _db_save_fails(monkeypatch)
    with pytest.raises(Exception):
        report_gen.regenerate_province_report(PROVINCE)


def test_silently_swallowed_db_save_raises_and_discards_files(monkeypatch, calls):
    """The real store.save_report/create_run log and swallow their own errors, so
    the save "succeeds" but the newest row is still the old report."""
    monkeypatch.setattr(report_gen, "client", _FakeClient(response=_Response([_Block("# New report")])))
    with pytest.raises(RuntimeError, match="could not be saved"):
        report_gen.regenerate_province_report(PROVINCE)
    assert calls["discarded"] == ["r.md"]


def test_successful_save_returns_new_row(monkeypatch, calls):
    monkeypatch.setattr(report_gen, "client", _FakeClient(response=_Response([_Block("# New report")])))
    new_row = {"markdown": "# New report", "file_path": "r.md", "created_at": "2026-11-29 00:00:00"}
    monkeypatch.setattr(report_gen.db_store, "get_latest_report_for_province", lambda province: new_row)
    assert report_gen.regenerate_province_report(PROVINCE) == new_row
    assert "discarded" not in calls


def _wait_finished(province, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = report_jobs.get_status(province)
        if status["state"] != "running":
            return status
        time.sleep(0.02)
    raise AssertionError(f"job still running: {report_jobs.get_status(province)}")


@pytest.mark.parametrize("break_it", [_llm_fails, _db_save_fails], ids=["llm", "db_save"])
def test_refresh_job_ends_failed(monkeypatch, calls, break_it):
    break_it(monkeypatch)
    assert report_jobs.start_refresh(PROVINCE)["state"] == "running"
    status = _wait_finished(PROVINCE)
    assert status["state"] == "failed"
    assert status["error"]
    assert calls["db_save"] == []


def test_generate_report_markdown_default_still_returns_error_page(monkeypatch):
    monkeypatch.setattr(report_gen, "client", _FakeClient(exc=RuntimeError("provider down")))
    text = report_gen.generate_report_markdown(PROVINCE, [])
    assert text.startswith("# Report Generation Failed")


def test_thread_start_failure_marks_job_failed(monkeypatch, calls):
    def cannot_start(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", cannot_start)
    status = report_jobs.start_refresh(PROVINCE)
    assert status["state"] == "failed"
    assert "can't start new thread" in status["error"]
    assert status["finished_at"] is not None
    assert report_jobs.get_status(PROVINCE)["state"] == "failed"
