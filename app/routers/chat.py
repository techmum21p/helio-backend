"""POST /chat — MIGRATION_PLAN.md §2. Backend owns conversation history,
keyed by the client-generated conversation_id."""
from fastapi import APIRouter

from app.services.chatbot import chat as run_chat
from app.db.store import create_conversation, load_chat_history
from app.models.chat import ChatRequest, ChatResponse, ChatMessage, ChatHistoryResponse

router = APIRouter()


@router.post("/chat", response_model=ChatResponse)
def post_chat(payload: ChatRequest):
    create_conversation(payload.conversation_id)
    reply, updated_history = run_chat(payload.message, payload.conversation_id)
    return ChatResponse(
        reply=reply,
        history=[ChatMessage(**m) for m in updated_history],
    )


@router.get("/chat/{conversation_id}", response_model=ChatHistoryResponse)
def get_chat_history(conversation_id: str):
    history = load_chat_history(conversation_id)
    return ChatHistoryResponse(history=[ChatMessage(**m) for m in history])
