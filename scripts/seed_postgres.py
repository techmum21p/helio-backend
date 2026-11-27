"""
One-off script to load the committed backend/data/helio.db seed data into
a Supabase Postgres database, via DATABASE_URL. Run manually:
- Once, to initialize a fresh Supabase database.
- Again, manually, whenever data/helio.db changes (e.g. after an offline
  pipeline refresh) — never run automatically on deploy or backend startup.

Usage:
    DATABASE_URL=postgresql://... python -m backend.scripts.seed_postgres
    (run from the repo root, or `cd backend && DATABASE_URL=... python scripts/seed_postgres.py`)
"""
import os
import sqlite3
import sys
from pathlib import Path

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))

load_dotenv()

SQLITE_DB = BACKEND_ROOT / "data" / "helio.db"

TABLES_IN_ORDER = [
    # (table, columns) — order matters: municipalities before geo_scores/
    # run_results/web_intel_cache/kb_docs (FK dependency), runs before
    # run_results/reports.
    ("municipalities", ["id", "name", "province", "region", "lat", "lon",
                         "area_km2", "population", "income_class"]),
    ("geo_scores", ["id", "municipality_id", "solar_irradiance", "solar_norm",
                     "income_score", "pop_density", "pop_density_norm",
                     "geo_score", "computed_at"]),
    ("runs", ["id", "location", "province", "status", "created_at",
              "completed_at", "error"]),
    ("run_results", ["id", "run_id", "municipality_id", "geo_score", "web_score",
                      "final_score", "tier", "assessment", "opportunities", "risks",
                      "solar_irradiance", "solar_yield_kwh", "pop_density"]),
    ("web_intel_cache", ["id", "municipality_id", "business_count", "avg_price_level",
                          "places_data", "tavily_snippets", "fetched_at", "expires_at",
                          "web_score"]),
    ("reports", ["id", "run_id", "province", "municipality", "slug", "markdown",
                 "file_path", "created_at"]),
    ("kb_docs", ["id", "municipality_id", "province", "file_path", "run_id",
                 "generated_at", "is_current"]),
]


def main() -> None:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is not set — refusing to run (this script only targets Postgres).")
        sys.exit(1)
    if not SQLITE_DB.exists():
        print(f"Source SQLite DB not found at {SQLITE_DB}")
        sys.exit(1)

    os.environ.setdefault("DATABASE_URL", database_url)
    from app.db import store
    store._create_schema()
    print("Schema created (idempotent).")

    sqlite_conn = sqlite3.connect(str(SQLITE_DB))
    sqlite_conn.row_factory = sqlite3.Row
    pg_conn = psycopg2.connect(database_url)
    pg_cur = pg_conn.cursor()

    for table, columns in TABLES_IN_ORDER:
        rows = sqlite_conn.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall()
        if not rows:
            print(f"{table}: 0 rows, skipping")
            continue
        placeholders = ", ".join(["%s"] * len(columns))
        col_list = ", ".join(columns)
        upsert_sql = (
            f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "
            f"ON CONFLICT (id) DO UPDATE SET "
            + ", ".join(f"{c}=EXCLUDED.{c}" for c in columns if c != "id")
        )
        values = [tuple(row[c] for c in columns) for row in rows]
        psycopg2.extras.execute_batch(pg_cur, upsert_sql, values)
        pg_conn.commit()
        print(f"{table}: seeded {len(rows)} rows")

    SERIAL_TABLES = ["municipalities", "geo_scores", "run_results", "web_intel_cache", "reports", "kb_docs"]
    for table in SERIAL_TABLES:
        pg_cur.execute(
            f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
            f"COALESCE((SELECT MAX(id) FROM {table}), 1))"
        )
    pg_conn.commit()
    print("Sequences reset for all SERIAL tables.")

    pg_cur.close()
    pg_conn.close()
    sqlite_conn.close()
    print("Seed complete.")


if __name__ == "__main__":
    main()
