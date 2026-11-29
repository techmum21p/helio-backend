"""POST /chat — MIGRATION_PLAN.md §2. Backend owns conversation history,
keyed by the client-generated conversation_id.

Every route here requires a signed-in user (guest, registered or admin) and
only touches conversations that user owns. Message limits are checked and
counted in _accept(), before the conversation is claimed and before any LLM work — see
docs/superpowers/specs/2026-11-29-chat-auth-gate-design.md."""
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from loguru import logger

from app.auth import CurrentUser, current_user
from app.services.chatbot import chat as run_chat, chat_stream
from app.db import store
from app.models.chat import (
    ChatRequest,
    ChatResponse,
    ChatMessage,
    ChatHistoryResponse,
    ChatSummariesResponse,
    ConversationSummary,
)

router = APIRouter()

_LIMIT_MESSAGES = {
    "guest_limit": "You've used all your guest messages. Sign in with email to keep chatting.",
    "ip_limit": "Too many guest messages from your network today. Sign in with email to keep chatting.",
    "daily_limit": "You've reached today's message limit. Please come back tomorrow.",
}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


_FORBIDDEN = {
    "code": "forbidden_conversation",
    "message": "This conversation belongs to someone else. Start a new chat.",
}


def _accept(user: CurrentUser, conversation_id: str) -> None:
    """Verify the conversation is the caller's or unclaimed, check and count
    the message against the caller's limits (admins are exempt), and only
    then claim the row — so a limit-rejected request leaves no row behind.
    Raises HTTPException 403/429/503; returns only if the turn may proceed."""
    try:
        owner = store.conversation_owner(conversation_id)
        if owner != user.user_id and (owner is not None or store.conversation_exists(conversation_id)):
            # Someone else's, or a legacy row with no owner.
            raise HTTPException(status_code=403, detail=_FORBIDDEN)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"chat: ownership check failed: {type(e).__name__}: {e}")
        raise HTTPException(status_code=503, detail="Chat is temporarily unavailable")
    if not user.is_admin:
        try:
            code = store.try_consume_message(user.user_id, user.ip, user.is_anonymous)
        except Exception as e:
            logger.error(f"chat: usage check failed: {type(e).__name__}: {e}")
            raise HTTPException(status_code=503, detail="Chat is temporarily unavailable")
        if code is not None:
            raise HTTPException(status_code=429, detail={
                "code": code,
                "message": _LIMIT_MESSAGES.get(code, "Message limit reached."),
            })
    # Atomic claim (INSERT ... ON CONFLICT DO NOTHING), then re-read: if another
    # user claimed the id between the check above and here, this is a 403 (the
    # message was already counted in that rare race).
    store.create_conversation(conversation_id, user.user_id)
    if store.conversation_owner(conversation_id) != user.user_id:
        raise HTTPException(status_code=403, detail=_FORBIDDEN)


@router.post("/chat", response_model=ChatResponse)
def post_chat(payload: ChatRequest, user: CurrentUser = Depends(current_user)):
    _accept(user, payload.conversation_id)
    reply, updated_history = run_chat(payload.message, payload.conversation_id)
    return ChatResponse(
        reply=reply,
        history=[ChatMessage(**m) for m in updated_history],
    )


@router.post("/chat/stream")
def post_chat_stream(payload: ChatRequest, user: CurrentUser = Depends(current_user)):
    """Same turn as POST /chat, streamed as Server-Sent Events:
    status {tool}, delta {text}, then done {history} or error {message}.
    Auth/ownership/limit failures are plain JSON errors, raised before the
    stream starts."""
    _accept(user, payload.conversation_id)

    def events():
        for kind, value in chat_stream(payload.message, payload.conversation_id):
            if kind == "status":
                yield _sse("status", {"tool": value})
            elif kind == "delta":
                yield _sse("delta", {"text": value})
            elif kind == "done":
                yield _sse("done", {"history": value})
            else:
                yield _sse("error", {"message": value})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/chat/{conversation_id}", response_model=ChatHistoryResponse)
def get_chat_history(conversation_id: str, user: CurrentUser = Depends(current_user)):
    """Owner: their history. No owner and no messages (a fresh id the client
    hasn't sent to yet): empty history — never creates or claims the row.
    Anything else (another user's, or a legacy NULL-owner row with
    messages): 404."""
    owner = store.conversation_owner(conversation_id)
    if owner == user.user_id:
        history = store.load_chat_history(conversation_id)
    elif owner is None and not store.load_chat_history(conversation_id):
        history = []
    else:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return ChatHistoryResponse(history=[ChatMessage(**m) for m in history])


@router.post("/chat/summaries", response_model=ChatSummariesResponse)
def post_chat_summaries(user: CurrentUser = Depends(current_user)):
    """Read-only: summaries of the caller's own conversations, newest
    activity first. No body (any body sent is ignored). Conversations with no
    stored messages are omitted."""
    try:
        ids = store.list_conversation_ids_for_user(user.user_id)
        summaries = store.get_conversation_summaries(ids) if ids else []
    except Exception:
        raise HTTPException(status_code=503, detail="Chat history is temporarily unavailable")
    return ChatSummariesResponse(
        conversations=[ConversationSummary(**s) for s in summaries]
    )
