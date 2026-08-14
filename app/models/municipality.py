"""
Response models for the municipality endpoints (MIGRATION_PLAN.md §2).
Field set matches exactly what app.py reads off get_latest_scored_municipalities()
/ maybe_refresh_assessment() / get_score_breakdown() rows — see app.py:140-283
in the source repo (map tooltip, table, drill-down panel, score breakdown
expander).
"""
from pydantic import BaseModel


class MunicipalitySummary(BaseModel):
    municipality_id: int
    name: str
    province: str
    region: str
    lat: float | None = None
    lon: float | None = None
    population: int | None = None
    income_class: str | None = None
    geo_score: float | None = None
    final_score: float | None = None
    web_score: float | None = None
    tier: str | None = None
    assessment: str | None = None
    opportunities: list[str] = []
    risks: list[str] = []
    solar_irradiance: float | None = None
    solar_yield_kwh: float | None = None
    pop_density: float | None = None


class GeoBreakdown(BaseModel):
    solar_irradiance: float | None = None
    solar_norm: float | None = None
    income_class: str | None = None
    income_score: float | None = None
    income_norm: float | None = None
    pop_density: float | None = None
    pop_density_norm: float | None = None
    geo_score: float | None = None


class WebBreakdown(BaseModel):
    weights: dict
    business_count: int | None = None
    business_density: float | None = None
    avg_price_level: float | None = None
    price_signal: float | None = None
    avg_rating: float | None = None
    rating_signal: float | None = None
    commercial_anchors: int | None = None
    anchor_signal: float | None = None
    web_score: float | None = None


class ScoreBreakdown(BaseModel):
    weights: dict
    geo: GeoBreakdown
    web: WebBreakdown | None = None
    final_weights: dict
    final_score: float | None = None
