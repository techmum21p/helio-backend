"""
Ported from ../../../helio/agents/synthesis.py — synthesize_municipality() and
compute_final_score(), the two functions agents/refresh.py::maybe_refresh_assessment
actually calls live.

Not ported: synthesis_agent() — a LangGraph pipeline node (wired only in
graph/pipeline.py and root pipeline.py, both offline-only; not called by
app.py or agents/refresh.py in the source repo). It also typed its state
param as graph.state.SolarLeadState (geopandas at import time — see
MIGRATION_PLAN.md §3.2), which we deliberately don't pull into the live API.
"""

import anthropic
from loguru import logger

from app import config

client = anthropic.Anthropic(api_key=config.XIAOMI_API_KEY, base_url=config.XIAOMI_BASE_URL)


SYNTHESIS_PROMPT = """You are a market intelligence analyst for a solar panel installation company in the Philippines.

Given the data below for a municipality, provide a grounded assessment using your knowledge of this specific place and the data provided.

Municipality: {municipality}
Province: {province}
Region: {region}
Urban/Rural: {urban_rural}
Income Classification: {income_class} class (1st = highest, 6th = lowest)
Estimated Population: {population:,}

Scored Data (normalized 0-1 relative to other municipalities in this run):
- Solar irradiance score: {solar_norm:.2f}  (est. {solar_kwh:.0f} kWh/kWp/year)
- Population score: {pop_norm:.2f}
- Income score: {income_norm:.2f}
- Composite geo score: {geo_score:.2f}

Web Intelligence (Google Places + Tavily):
- Businesses found nearby: {business_count} (avg rating: {avg_rating}/5, {total_reviews} reviews)
- Commercial/industrial anchors (malls, factories, warehouses): {commercial_anchors}
- Avg price level of businesses (0-4): {avg_price_level}
- Economic activity news: {news_snippet}
- Property market signals: {property_snippet}
- Commerce: {commerce_snippet}
- Solar awareness: {solar_news_snippet}

Using your knowledge of {municipality}, {province} and the data above:
1. Write a 2-3 sentence assessment grounded in what you know about this specific place.
2. Identify one concrete opportunity and one real risk specific to this municipality.

Respond in this exact format:
ASSESSMENT: <2-3 sentence assessment referencing the specific municipality>
OPPORTUNITY: <specific opportunity for {municipality}>
RISK: <specific risk for {municipality}>
"""


def synthesize_municipality(
    municipality: str,
    geo: dict,
    intel: dict,
) -> dict:
    """Claude synthesizes geo scores + web intel into a final profile."""
    prompt = SYNTHESIS_PROMPT.format(
        municipality=municipality,
        province=geo.get("province", "Philippines"),
        region=geo.get("region", "Philippines"),
        urban_rural="Urban" if geo.get("is_urban") else "Rural",
        income_class=geo.get("income_class", "3rd"),
        population=int(geo.get("population_raw", 0)),
        solar_norm=geo.get("solar_norm", 0),
        solar_kwh=geo.get("solar_yield_kwh", 0),
        pop_norm=geo.get("pop_norm", 0),
        income_norm=geo.get("income_norm", 0),
        geo_score=geo.get("geo_score", 0),
        business_count=intel.get("business_count", 0),
        avg_rating=intel.get("avg_rating", 0),
        total_reviews=intel.get("total_reviews", 0),
        commercial_anchors=intel.get("commercial_anchors", 0),
        avg_price_level=intel.get("avg_price_level", 0),
        news_snippet=intel.get("news_snippet", "No data"),
        property_snippet=intel.get("property_snippet", "No data"),
        commerce_snippet=intel.get("commerce_snippet", "No data"),
        solar_news_snippet=intel.get("solar_news_snippet", "No data"),
    )

    try:
        response = client.messages.create(
            model=config.REPORT_MODEL,
            max_tokens=2000,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = next(b.text for b in response.content if hasattr(b, "text"))

        # Parse structured response
        lines = {
            line.split(":")[0].strip(): ":".join(line.split(":")[1:]).strip()
            for line in raw.strip().splitlines()
            if ":" in line
        }

        return {
            "assessment": lines.get("ASSESSMENT", ""),
            "opportunity": lines.get("OPPORTUNITY", ""),
            "risk": lines.get("RISK", ""),
        }

    except Exception as e:
        logger.warning(f"Claude synthesis failed for {municipality}: {e}")
        return {
            "assessment": "Synthesis unavailable.",
            "opportunity": "",
            "risk": "",
        }


def compute_final_score(geo: dict, intel: dict) -> tuple[float, float]:
    """
    Returns (final_score, web_score).
    Uses intel["web_score"] if pre-computed (DB cache hit), else computes inline.

    Final score = 0.70 × geo_score + 0.30 × web_score

    web_score combines four Places + Tavily signals (each 0-1):
      - business_density  : commercial activity (count, capped at 20)
      - price_signal      : avg price level of businesses (0-4 scale)
      - rating_signal     : avg Google rating (1-5, normalized) — economic quality proxy
      - anchor_signal     : malls/factories/industrial anchors (B2B solar opportunity)
    """
    geo_score = geo.get("geo_score", 0)

    if "web_score" in intel and intel["web_score"] is not None:
        web_score = intel["web_score"]
    else:
        biz_density   = min(intel.get("business_count", 0) / 20, 1.0)
        price_signal  = min(intel.get("avg_price_level", 0) / 4, 1.0)
        rating_raw    = intel.get("avg_rating", 0)
        rating_signal = max((rating_raw - 1.0) / 4.0, 0) if rating_raw else 0  # normalize 1-5 → 0-1
        anchor_signal = min(intel.get("commercial_anchors", 0) / 5, 1.0)       # cap at 5 anchors

        web_score = (
            0.35 * biz_density
            + 0.25 * price_signal
            + 0.25 * rating_signal
            + 0.15 * anchor_signal
        )

    final = round(config.FINAL_GEO_WEIGHT * geo_score + config.FINAL_WEB_WEIGHT * web_score, 4)
    return final, round(web_score, 4)


def tier_of(final_score: float | None) -> str | None:
    """
    The single source of truth for tier labeling — every surface (DB storage,
    chat tools, reports, frontend) must derive tier from final_score via this
    function rather than computing its own thresholds or asking the LLM.
    """
    if final_score is None:
        return None
    if final_score >= 0.65:
        return "HIGH"
    if final_score >= 0.35:
        return "MEDIUM"
    return "LOW"
