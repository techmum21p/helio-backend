"""
GET /municipalities, GET /municipalities/{id}, GET /municipalities/{id}/score-breakdown
— MIGRATION_PLAN.md §2.
"""
from fastapi import APIRouter, HTTPException

from app.db import store as db_store
from app.services.refresh import maybe_refresh_assessment
from app.models.municipality import MunicipalitySummary, ScoreBreakdown

router = APIRouter()


@router.get("/municipalities", response_model=list[MunicipalitySummary])
def list_municipalities(province: str | None = None):
    rows = db_store.get_latest_scored_municipalities()
    if province:
        rows = [r for r in rows if r["province"] == province]
    return rows


@router.get("/municipalities/{municipality_id}", response_model=MunicipalitySummary)
def get_municipality(municipality_id: int):
    # Same lazy staleness-aware re-synthesis app.py triggers on drill-down —
    # LLM-only, no new Places/Tavily calls (see app.services.refresh).
    detail = maybe_refresh_assessment(municipality_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Municipality not found.")
    return detail


@router.get("/municipalities/{municipality_id}/score-breakdown", response_model=ScoreBreakdown)
def get_municipality_score_breakdown(municipality_id: int):
    breakdown = db_store.get_score_breakdown(municipality_id)
    if breakdown is None:
        raise HTTPException(status_code=404, detail="No geo score for this municipality yet.")
    return breakdown
