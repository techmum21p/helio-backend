"""
/admin/* — operator-only routes. Gated by the ADMIN_EMAILS allowlist: the
caller must present a valid Supabase token for a registered (non-guest) user
whose email is listed. Anyone else, including a missing token, gets 404, so the
router effectively does not exist for them. The gate is a router-level
dependency so every route added here inherits it.
"""
from fastapi import APIRouter, Depends

from app.auth import require_admin_user
from app.db import store as db_store
from app.services import report_jobs

# include_in_schema=False keeps the operator routes out of /docs and /openapi.json.
router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin_user)], include_in_schema=False)


@router.get("/usage")
def usage() -> dict:
    return {"users": db_store.list_user_usage(), "visitors": db_store.visitor_counts(30)}


@router.post("/purge")
def purge() -> dict:
    return db_store.purge_old_records(90)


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
