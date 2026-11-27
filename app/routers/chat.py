"""POST /chat — MIGRATION_PLAN.md §2. Backend owns conversation history,
keyed by the client-generated conversation_id."""
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.services.chatbot import chat as run_chat, chat_stream
from app.db.store import create_conversation, load_chat_history, get_conversation_summaries
from app.models.chat import (
    ChatRequest,
    ChatResponse,
    ChatMessage,
    ChatHistoryResponse,
    ChatSummariesRequest,
    ChatSummariesResponse,
    ConversationSummary,
)

router = APIRouter()


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat", response_model=ChatResponse)
def post_chat(payload: ChatRequest):
    create_conversation(payload.conversation_id)
    reply, updated_history = run_chat(payload.message, payload.conversation_id)
    return ChatResponse(
        reply=reply,
        history=[ChatMessage(**m) for m in updated_history],
    )


@router.post("/chat/stream")
def post_chat_stream(payload: ChatRequest):
    """Same turn as POST /chat, streamed as Server-Sent Events:
    status {tool}, delta {text}, then done {history} or error {message}."""
    create_conversation(payload.conversation_id)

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
def get_chat_history(conversation_id: str):
    history = load_chat_history(conversation_id)
    return ChatHistoryResponse(history=[ChatMessage(**m) for m in history])


@router.post("/chat/summaries", response_model=ChatSummariesResponse)
def post_chat_summaries(payload: ChatSummariesRequest):
    """Read-only: summaries for the conversation ids the browser supplies.
    POST only because a list of UUIDs can exceed URL length. Ids with no
    stored messages are omitted."""
    try:
        summaries = get_conversation_summaries(payload.conversation_ids)
    except Exception:
        raise HTTPException(status_code=503, detail="Chat history is temporarily unavailable")
    return ChatSummariesResponse(
        conversations=[ConversationSummary(**s) for s in summaries]
    )
