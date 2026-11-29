"""GET /me — who the caller is and how many chat messages they have left.

Guests: lifetime count against GUEST_MESSAGE_LIMIT. Registered: today's count
against USER_DAILY_LIMIT. Admins are exempt (limit/remaining are null)."""
from fastapi import APIRouter, Depends

from app import config
from app.auth import CurrentUser, current_user
from app.db import store
from app.models.chat import MeResponse

router = APIRouter()


@router.get("/me", response_model=MeResponse)
def get_me(user: CurrentUser = Depends(current_user)):
    used = store.get_usage(user.user_id, user.is_anonymous)
    if user.is_admin:
        limit = None
    elif user.is_anonymous:
        limit = config.GUEST_MESSAGE_LIMIT
    else:
        limit = config.USER_DAILY_LIMIT
    return MeResponse(
        user_id=user.user_id,
        email=user.email,
        is_anonymous=user.is_anonymous,
        is_admin=user.is_admin,
        used=used,
        limit=limit,
        remaining=None if limit is None else max(0, limit - used),
    )
