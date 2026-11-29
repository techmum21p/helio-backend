"""POST /visit — anonymous daily visitor ping (no auth, idempotent per day)."""
from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from app.db import store

router = APIRouter()


class VisitRequest(BaseModel):
    visitor_id: str = Field(min_length=1, max_length=64)


@router.post("/visit", status_code=204)
def post_visit(payload: VisitRequest) -> Response:
    store.record_visit(payload.visitor_id)
    return Response(status_code=204)
