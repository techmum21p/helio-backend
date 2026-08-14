"""
Ported from ../../../helio/agents/kb_builder.py — KB document builder,
generates one structured per-municipality intel markdown file in kb/intel/
and registers it in the kb_docs DB table.

One deliberate change from the source: register_kb_doc is called with just
the filename (`path.name`) rather than the full path (`str(path)`) — keeps
the DB portable across machines/deploys instead of baking in an absolute
path tied to wherever this checkout happens to live. app.services.chat_tools
.search_kb resolves the bare filename against config.KB_INTEL at read time.
The seed data/helio.db shipped with this backend was normalized the same way
(existing kb_docs.file_path rows were rewritten from the original repo's
absolute paths to bare filenames) so both old and newly-written rows are
consistent.
"""

from loguru import logger

from app import config
from app.db import store as db_store


def _get_barangays(municipality: str, province: str) -> list[str]:
    """Return barangay names for a municipality via the barangay package, if
    installed. Optional dependency — not in the live API's requirements.txt
    (see MIGRATION_PLAN.md §3.2 / backend/requirements.txt's own comments);
    falls back to an empty list (existing intel docs already have it baked
    in from the offline pipeline run that generated them)."""
    try:
        import barangay as br
        data = br.BARANGAY
        prov_lower = province.lower().strip()
        muni_lower = municipality.lower().strip()

        for region_data in data.values():
            if not isinstance(region_data, dict):
                continue
            for prov_name, prov_data in region_data.items():
                if prov_name.lower().strip() != prov_lower:
                    continue
                if not isinstance(prov_data, dict):
                    continue
                for muni_name, brgys in prov_data.items():
                    if muni_name.lower().strip() == muni_lower:
                        if isinstance(brgys, list):
                            return brgys
                        if isinstance(brgys, dict):
                            return list(brgys.keys())
    except ImportError:
        logger.debug("barangay package not installed — skipping barangay listing.")
    except Exception as e:
        logger.warning(f"Barangay lookup failed for {municipality}: {e}")
    return []


def _build_municipality_doc(municipality: str, scores: dict, intel: dict) -> str:
    province  = scores.get("province", "")
    region    = scores.get("region", "")
    barangays = _get_barangays(municipality, province)

    brgy_count   = len(barangays)
    brgy_listing = ", ".join(barangays) if barangays else "Not available"

    lines = [
        f"# {municipality}, {province} — Solar Lead Intelligence Profile",
        f"",
        f"**Province:** {province}  ",
        f"**Region:** {region}  ",
        f"**Income Class:** {scores.get('income_class', 'N/A')} (1st=highest, 6th=lowest)  ",
        f"**Estimated Population:** {scores.get('population', 0):,}  ",
        f"**Urban/Rural:** {'Urban' if scores.get('is_urban') else 'Rural'}",
        f"",
        f"## Opportunity Score",
        f"| Metric | Value |",
        f"|--------|-------|",
        f"| Final Score | {scores.get('final_score', 0):.3f} |",
        f"| Tier | **{scores.get('tier', 'N/A')}** |",
        f"| Geo Score | {scores.get('geo_score', 0):.3f} |",
        f"| Est. Annual Solar Yield | {scores.get('solar_kwh_estimate', 0):,.0f} kWh/kWp |",
        f"",
        f"## Commercial Activity (Google Places)",
        f"- Businesses found nearby: **{intel.get('business_count', 0)}**",
        f"- Average business rating: **{intel.get('avg_rating', 0)}/5** ({intel.get('total_reviews', 0):,} total reviews)",
        f"- Commercial/industrial anchors (malls, factories, warehouses): **{intel.get('commercial_anchors', 0)}**",
        f"- Average price level: {intel.get('avg_price_level', 0)}/4",
        f"",
        f"## AI Assessment",
        f"{scores.get('assessment', 'Not available')}",
        f"",
        f"**Key Opportunity:** {scores.get('opportunity', 'Not available')}",
        f"",
        f"**Key Risk:** {scores.get('risk', 'Not available')}",
        f"",
        f"## Web Intelligence",
        f"**Economic Activity:**",
        f"{intel.get('news_snippet', 'No data')}",
        f"",
        f"**Property Market:**",
        f"{intel.get('property_snippet', 'No data')}",
        f"",
        f"**Commerce:**",
        f"{intel.get('commerce_snippet', 'No data')}",
        f"",
        f"**Solar Awareness:**",
        f"{intel.get('solar_news_snippet', 'No data')}",
        f"",
        f"## Barangays ({brgy_count} total)",
        f"{brgy_listing}",
    ]

    return "\n".join(lines)


def save_municipality_docs(
    location: str,
    final_scores: dict,
    web_intel: dict,
    run_id: str,
) -> list:
    """
    Generate and save one KB document per municipality to kb/intel/.
    Returns list of saved paths.
    """
    slug = location.lower().replace(" ", "_").replace(",", "")
    saved = []

    for municipality, scores in final_scores.items():
        intel = web_intel.get(municipality, {})
        province = scores.get("province", location)
        doc = _build_municipality_doc(municipality, scores, intel)

        muni_slug = (
            municipality.lower()
            .replace(" ", "_")
            .replace(",", "")
            .replace(".", "")
            .replace("/", "_")
        )
        filename = f"{slug}__{muni_slug}__{run_id}.md"
        path = config.KB_INTEL / filename
        path.write_text(doc, encoding="utf-8")
        saved.append(path)
        logger.debug(f"KB doc saved: {path.name}")

        municipality_id = db_store.get_municipality_id(municipality, province)
        if municipality_id is None:
            logger.warning(
                f"kb_builder: no municipality_id for {municipality!r}, {province!r} — kb_doc not registered"
            )
            continue
        superseded = db_store.register_kb_doc(municipality_id, province, path.name, run_id)
        for old_name in superseded:
            try:
                (config.KB_INTEL / old_name).unlink(missing_ok=True)
            except OSError as e:
                logger.warning(f"kb_builder: failed to remove superseded doc {old_name}: {e}")

    logger.info(f"[KB Builder] Saved {len(saved)} municipality documents to kb/intel/")
    return saved
