"""
GET /provinces/{province}/report, GET /provinces/{province}/report/download
— MIGRATION_PLAN.md §2. Mirrors app.py's staleness check: a stored province
report is regenerated on read if a municipality's assessment in that province
is newer than the report itself.
"""
import re

from fastapi import APIRouter, HTTPException, Response

from app.db import store as db_store
from app.services.report_gen import regenerate_province_report
from app.models.report import ProvinceReport

router = APIRouter()


def _filename_safe(value: str) -> str:
    """Collapse whitespace/punctuation (e.g. "City of Cebu (Not a Province)")
    into filename-safe underscores."""
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9]+", "_", value)).strip("_")


def _current_report(province: str) -> dict | None:
    report = db_store.get_latest_report_for_province(province)
    latest_assessment = db_store.latest_assessment_time_for_province(province)
    is_stale = latest_assessment and (report is None or latest_assessment > report["created_at"])
    if is_stale:
        regenerated = regenerate_province_report(province)
        if regenerated:
            report = regenerated
    return report


@router.get("/provinces/{province}/report", response_model=ProvinceReport)
def get_province_report(province: str):
    report = _current_report(province)
    if report is None:
        raise HTTPException(status_code=404, detail=f"No report available yet for {province!r}.")
    return {**report, "province": province}


@router.get("/provinces/{province}/report/download")
def download_province_report(province: str):
    report = _current_report(province)
    if report is None:
        raise HTTPException(status_code=404, detail=f"No report available yet for {province!r}.")
    filename = f"{_filename_safe(province)}_Solar_Opportunity_Report.md"
    return Response(
        content=report["markdown"],
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
