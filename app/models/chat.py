"""
Minimal chat-history model for the chatbot, replacing graph.state.SolarLeadState
for this narrow use — see MIGRATION_PLAN.md task notes: SolarLeadState pulls in
geopandas at module level (graph/state.py imports it for other pipeline fields),
which we must not import into the live API's dependency graph.
"""
from pydantic import BaseModel


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str
    conversation_id: str


class ChatResponse(BaseModel):
    reply: str
    history: list[ChatMessage]


class ChatHistoryResponse(BaseModel):
    history: list[ChatMessage]
