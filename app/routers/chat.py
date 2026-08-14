"""POST /chat — MIGRATION_PLAN.md §2. Stateless: the client owns/replays history."""
from fastapi import APIRouter

from app.services.chatbot import chat as run_chat
from app.models.chat import ChatRequest, ChatResponse, ChatMessage

router = APIRouter()


@router.post("/chat", response_model=ChatResponse)
def post_chat(payload: ChatRequest):
    history = [m.model_dump() for m in payload.history]
    reply, updated_history = run_chat(payload.message, history, run_id=payload.run_id)
    return ChatResponse(
        reply=reply,
        history=[ChatMessage(**m) for m in updated_history],
    )
