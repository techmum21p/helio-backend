"""
/admin/* — operator-only routes, gated by the `X-Admin-Token` header against
the ADMIN_TOKEN env var. When ADMIN_TOKEN is unset or empty the whole router
answers 404 (it effectively does not exist); a missing/wrong header is 401.
The gate is a router-level dependency so every route added here inherits it.
"""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException

from app import config
from app.db import store as db_store
from app.services import report_jobs


def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    expected = config.ADMIN_TOKEN  # read at call time (monkeypatchable)
    if not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    if x_admin_token is None or not hmac.compare_digest(
        x_admin_token.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing admin token.")


# include_in_schema=False keeps the operator routes out of /docs and /openapi.json.
router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)], include_in_schema=False)


@router.get("/reports")
def list_report_status() -> list[dict]:
    provinces = sorted(
        {m["province"] for m in db_store.get_latest_scored_municipalities() if m.get("province")}
    )
    reports = db_store.latest_report_times_by_province()
    assessments = db_store.latest_assessment_times_by_province()
    statuses = []
    for province in provinces:
        has_report = province in reports
        created_at = reports.get(province)
        latest = assessments.get(province)
        stale = has_report and latest is not None and (created_at is None or latest > created_at)
        statuses.append({
            "province": province,
            "available": has_report,
            "created_at": created_at,
            "stale": stale,
        })
    return statuses


@router.post("/provinces/{province}/report/refresh", status_code=202)
def start_report_refresh(province: str) -> dict:
    """Kick off a background rebuild of the province report (idempotent while running)."""
    return report_jobs.start_refresh(province)


@router.get("/provinces/{province}/report/refresh")
def get_report_refresh_status(province: str) -> dict:
    return report_jobs.get_status(province)
