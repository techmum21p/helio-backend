"""
GET /provinces/{province}/report, GET /provinces/{province}/report/download
— MIGRATION_PLAN.md §2. Serves the stored province report only; reads never
rebuild it (regeneration is a slow LLM call). Instead the response carries
`stale: true` when a municipality assessment in the province is newer than the
stored report, and `available: false` (200, empty markdown) when no report has
been stored yet.
"""
import re

from fastapi import APIRouter, HTTPException, Response

from app.db import store as db_store
from app.models.report import ProvinceReport

router = APIRouter()


def _filename_safe(value: str) -> str:
    """Collapse whitespace/punctuation (e.g. "City of Cebu (Not a Province)")
    into filename-safe underscores."""
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9]+", "_", value)).strip("_")


def _stored_report(province: str) -> dict | None:
    return db_store.get_latest_report_for_province(province)


def _is_stale(province: str, report: dict | None) -> bool:
    """True only if a report exists and the province's latest assessment is
    newer than it. A missing report is "unavailable", not stale. A report with
    no recorded created_at (unknown age) is stale once any assessment exists.
    Never raises."""
    if report is None:
        return False
    latest_assessment = db_store.latest_assessment_time_for_province(province)
    if latest_assessment is None:
        return False
    created_at = report.get("created_at")
    if created_at is None:
        return True
    return latest_assessment > created_at


@router.get("/provinces/{province}/report", response_model=ProvinceReport)
def get_province_report(province: str):
    report = _stored_report(province)
    if report is None:
        return {
            "province": province,
            "markdown": "",
            "available": False,
            "stale": False,
            "message": f"No report is available yet for {province}.",
        }
    return {**report, "province": province, "available": True, "stale": _is_stale(province, report)}


@router.get("/provinces/{province}/report/download")
def download_province_report(province: str):
    report = _stored_report(province)
    if report is None:
        raise HTTPException(status_code=404, detail=f"No report available yet for {province!r}.")
    filename = f"{_filename_safe(province)}_Solar_Opportunity_Report.md"
    return Response(
        content=report["markdown"],
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
