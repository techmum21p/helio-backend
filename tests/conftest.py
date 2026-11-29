"""Session-wide test isolation: no test run may touch the committed seed
data/helio.db, regardless of which test file imports app.db.store first
(its module-level init runs _create_schema()/_migrate() against whatever
config.HELIO_DB points to at import time).

The reassignment below happens at module level (not inside a fixture) so it
executes the moment pytest imports this conftest.py during collection —
before any test module's own imports (including transitive ones like
`from app.db import store` in app/services/*.py) can resolve against the
real HELIO_DB path. A session-scoped fixture would run too late for a test
file that imports app.db.store at module scope, since pytest imports all
test modules during collection, before any fixture (even session-scoped)
executes.
"""
import os
import tempfile
from pathlib import Path

from app import config

# config.py runs load_dotenv(), so a developer's DATABASE_URL (Supabase) would
# otherwise be picked up by app.db.store and the suite would write to the real
# Postgres. Tests are SQLite-only; the dialect tests set it explicitly.
os.environ.pop("DATABASE_URL", None)

_session_db_dir = Path(tempfile.mkdtemp(prefix="helio_test_db_"))
config.HELIO_DB = _session_db_dir / "helio.db"


import pytest  # noqa: E402


@pytest.fixture
def auth_keys(monkeypatch):
    """Make app.auth verify tokens from tests.auth_helpers.make_token()."""
    import app.auth as auth
    from tests.auth_helpers import PUBLIC_KEY, TEST_SUPABASE_URL

    monkeypatch.setattr(config, "SUPABASE_URL", TEST_SUPABASE_URL)
    monkeypatch.setattr(auth, "_signing_key", lambda token: PUBLIC_KEY)
    return PUBLIC_KEY
