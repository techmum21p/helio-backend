"""
/admin/* — operator-only routes, gated by the `X-Admin-Token` header against
the ADMIN_TOKEN env var. When ADMIN_TOKEN is unset or empty the whole router
answers 404 (it effectively does not exist); a missing/wrong header is 401.
The gate is a router-level dependency so every route added here inherits it.
"""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException

from app import config
from app.db import store as db_store
from app.routers.reports import _is_stale


def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    expected = config.ADMIN_TOKEN  # read at call time (monkeypatchable)
    if not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    if x_admin_token is None or not hmac.compare_digest(
        x_admin_token.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing admin token.")


router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


@router.get("/reports")
def list_report_status() -> list[dict]:
    provinces = sorted(
        {m["province"] for m in db_store.get_latest_scored_municipalities() if m.get("province")}
    )
    statuses = []
    for province in provinces:
        report = db_store.get_latest_report_for_province(province)
        statuses.append({
            "province": province,
            "available": report is not None,
            "created_at": report.get("created_at") if report else None,
            "stale": _is_stale(province, report),
        })
    return statuses
