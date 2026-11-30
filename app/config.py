"""
Config for the live FastAPI service — ported from the original helio repo's
config.py (see MIGRATION_PLAN.md §1).

Deliberately narrower than the source config.py: this app is a thin read/query
layer over data/helio.db + the chatbot, not the LangGraph pipeline, so we don't
carry over paths/keys that only the offline pipeline needs:
- DATA_RAW / DATA_PROCESSED (agents/geocoder.py cache — offline/geocoding only)
- SESSIONS_DIR (agents/session_store.py — not imported by any ported module)
- LOCATION_DB / ph_locations.db (agents/location_db.py is dead code — grepped
  the source repo, only tests/ and scripts/ reference it; config.py's own
  comment says helio.db already replaced it for structured data)
- GEE_PROJECT_ID, TAVILY_API_KEY, GOOGLE_PLACES_API_KEY (only used by the
  offline geo_scoring compute path / web_intel.py — never called live, and
  we must never make live Places/Tavily calls per the hard cost constraint)
"""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# LLM — any Anthropic-compatible endpoint (Xiaomi MiMo, LiteLLM, OpenRouter...).
# Provider details live in .env / the deploy environment, never in code.
# XIAOMI_TOKEN_PLAN_KEY is the legacy name for the key, still honored as a fallback.
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("XIAOMI_TOKEN_PLAN_KEY")
LLM_BASE_URL = os.getenv("LLM_BASE_URL")

# Paths — backend/ is the app root (one level up from this file's app/ package)
BACKEND_ROOT = Path(__file__).resolve().parent.parent
KB_DIR = BACKEND_ROOT / "kb"
KB_REPORTS = KB_DIR / "reports"
KB_INTEL = KB_DIR / "intel"
REPORTS_DIR = BACKEND_ROOT / "reports"
HELIO_DB = BACKEND_ROOT / "data" / "helio.db"

# Create dirs if missing (mirrors source config.py; HELIO_DB's parent must
# already exist since it's committed seed data, not created fresh)
for d in [KB_REPORTS, KB_INTEL, REPORTS_DIR]:
    d.mkdir(parents=True, exist_ok=True)

# Model config — names live in .env / the deploy environment, never in code.
# No defaults on purpose: a missing value fails loudly at the API call.
REPORT_MODEL = os.getenv("REPORT_MODEL")
CHATBOT_MODEL = os.getenv("CHATBOT_MODEL")

# Scoring weights (must sum to 1.0)
WEIGHTS = {
    "solar":      0.35,
    "income":     0.45,
    "population": 0.20,
}

# Final score blend weights
FINAL_GEO_WEIGHT = 0.70
FINAL_WEB_WEIGHT = 0.30

# Chat usage limits (see docs/superpowers/specs/2026-11-29-chat-auth-gate-design.md)
GUEST_MESSAGE_LIMIT = int(os.getenv("GUEST_MESSAGE_LIMIT") or "5")      # lifetime, per guest
GUEST_IP_DAILY_LIMIT = int(os.getenv("GUEST_IP_DAILY_LIMIT") or "15")   # per IP per day, guests only
USER_DAILY_LIMIT = int(os.getenv("USER_DAILY_LIMIT") or "30")           # per registered user per day

# Supabase Auth (see docs/superpowers/specs/2026-11-29-chat-auth-gate-design.md).
# Tokens are verified against {SUPABASE_URL}/auth/v1/.well-known/jwks.json.
# Unset => every gated route answers 401 (no dev bypass).
SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/") or None


def split_csv(value: str | None) -> list[str]:
    """Comma-separated string -> list of stripped, non-empty items."""
    return [p.strip() for p in (value or "").split(",") if p.strip()]


def parse_admin_emails(raw: str | None) -> set[str]:
    """Comma-separated emails -> lowercased set (blanks dropped)."""
    return {e.lower() for e in split_csv(raw)}


# Registered users whose verified JWT email is listed here are admins.
ADMIN_EMAILS = parse_admin_emails(os.getenv("ADMIN_EMAILS"))

# How many reverse proxies in front of us append to X-Forwarded-For; the
# client IP is this many entries from the right (Render = 1).
TRUSTED_PROXY_HOPS = int(os.getenv("TRUSTED_PROXY_HOPS") or "1")

# Browser origins allowed by CORS (comma-separated). Default is local dev only.
CORS_ALLOW_ORIGINS = split_csv(os.getenv("CORS_ALLOW_ORIGINS")) or ["http://localhost:3000"]


def cors_default_in_production(cors_env: str | None, database_url: str | None) -> bool:
    """True when CORS_ALLOW_ORIGINS is unset/blank (localhost default in use)
    while DATABASE_URL is set, i.e. a production-like deploy that a deployed
    frontend can't reach from the browser."""
    return not split_csv(cors_env) and bool(database_url)
