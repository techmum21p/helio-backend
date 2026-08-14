"""
DB-read half of agents/geo_scoring.py, split per MIGRATION_PLAN.md §1/§3.2.

Only the pieces the live request path (app.services.refresh) actually needs:
_load_scores_from_db and its small pure helpers. Deliberately excludes
compute_geo_scores, units_to_geodataframe, _init_gee, extract_gee_irradiance,
load_municipalities, etc. — those are geopandas/earthengine-heavy and only
used by the offline batch pipeline (scripts/precompute_geo_scores.py), never
imported here.
"""
import sqlite3

from app import config


def _huc_province(name: str) -> str:
    return f"{name} (Not a Province)"


def _normalize_fixed(value: float, lo: float, hi: float) -> float:
    """Normalize value against a fixed range, clamped to [0, 1]."""
    return max(0.0, min(1.0, (value - lo) / (hi - lo)))


def _stable_float(seed: str, lo: float, hi: float) -> float:
    """Deterministic float in [lo, hi] derived from a string seed."""
    import hashlib
    digest = hashlib.md5(seed.encode()).digest()
    frac = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
    return lo + frac * (hi - lo)


def _load_scores_from_db(units: list[dict]) -> dict:
    """
    Look up pre-computed geo scores from helio.db.
    Returns the same dict shape as the offline compute_geo_scores() so
    downstream agents (refresh.py, synthesis.py) are unaffected by the split.
    """
    if not config.HELIO_DB.exists() or not units:
        return {}

    conditions = " OR ".join(["(m.name=? AND m.province=?)"] * len(units))
    params = []
    for u in units:
        params.extend([u["name"], u.get("province", "")])

    conn = sqlite3.connect(str(config.HELIO_DB))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""SELECT m.name, m.province, m.region, m.lat, m.lon,
                       m.income_class, m.population, m.area_km2,
                       g.solar_irradiance, g.solar_norm, g.income_score,
                       g.pop_density, g.pop_density_norm, g.geo_score
                FROM municipalities m
                JOIN geo_scores g ON g.municipality_id = m.id
                WHERE {conditions}""",
            params,
        ).fetchall()
    finally:
        conn.close()

    result = {}
    for r in rows:
        income_norm = (r["income_score"] - 1) / 5.0 if r["income_score"] else 0
        population = r["population"] or 0
        result[r["name"]] = {
            "province":        r["province"],
            "region":          r["region"],
            "is_urban":        population > 50000,
            "income_class":    r["income_class"] or "3rd",
            "solar_raw":       r["solar_irradiance"] or 5.0,
            "population_raw":  population,
            "income_raw":      r["income_score"] or 3,
            "solar_yield_kwh": round((r["solar_irradiance"] or 5.0) * 365 * 0.80, 0),
            "lat":             r["lat"],
            "lon":             r["lon"],
            "solar_norm":      r["solar_norm"] or 0,
            "pop_norm":        r["pop_density_norm"] or 0,
            "income_norm":     income_norm,
            "geo_score":       r["geo_score"] or 0,
        }
    return result


def _db_has_scores() -> bool:
    """Return True if geo_scores table is populated."""
    if not config.HELIO_DB.exists():
        return False
    try:
        conn = sqlite3.connect(str(config.HELIO_DB))
        count = conn.execute("SELECT COUNT(*) FROM geo_scores").fetchone()[0]
        conn.close()
        return count > 0
    except Exception:
        return False
