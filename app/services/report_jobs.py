"""
In-process background jobs for rebuilding a province report.

`regenerate_province_report` is a ~90s LLM call, too slow for a request, so
`start_refresh` runs it on a daemon thread and `get_status` reports progress.
State lives in a module-level dict keyed by province name, guarded by a lock.
It is per-process and lost on restart — acceptable for an operator-only tool
(a restart mid-run just means re-clicking refresh).
"""
import threading
from datetime import datetime, timezone

from app.services.report_gen import regenerate_province_report

_lock = threading.Lock()
_jobs: dict[str, dict] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _idle() -> dict:
    return {"state": "idle", "started_at": None, "finished_at": None, "error": None}


def get_status(province: str) -> dict:
    with _lock:
        return dict(_jobs.get(province) or _idle())


def _finish(province: str, job: dict, state: str, error: str | None) -> None:
    with _lock:
        # Only update the job this thread started; if state was cleared or a
        # newer job replaced it, drop the stale result.
        if _jobs.get(province) is not job:
            return
        job.update(state=state, finished_at=_now(), error=error)


def _run(province: str, job: dict) -> None:
    try:
        result = regenerate_province_report(province)
    except Exception as exc:  # noqa: BLE001 - surface any failure as job status
        _finish(province, job, "failed", str(exc))
        return
    if result is None:
        _finish(province, job, "failed", f"No assessed municipalities in {province}; nothing to build.")
    else:
        _finish(province, job, "done", None)


def start_refresh(province: str) -> dict:
    with _lock:
        current = _jobs.get(province)
        if current is not None and current["state"] == "running":
            return dict(current)
        job = {"state": "running", "started_at": _now(), "finished_at": None, "error": None}
        _jobs[province] = job
        snapshot = dict(job)
    try:
        threading.Thread(
            target=_run, args=(province, job), name=f"report-refresh:{province}", daemon=True
        ).start()
    except Exception as exc:  # noqa: BLE001 - never leave a job stuck "running"
        _finish(province, job, "failed", f"Could not start refresh: {exc}")
        return get_status(province)
    return snapshot
