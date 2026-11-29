"""
FastAPI entrypoint — thin read/query layer over data/helio.db + the chatbot.
See MIGRATION_PLAN.md §0/§2: this deliberately does NOT run the LangGraph
pipeline per request; it only reads pre-scored data and does on-demand,
Places/Tavily-free LLM re-synthesis via app.services.refresh.
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import config
from app.routers import municipalities, reports, chat, admin, me, visits

app = FastAPI(title="Helio API", version="0.1.0")

# Explicit origins only. "Authorization" must be listed by name: a "*" in
# allow_headers does not cover it in CORS preflight.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ALLOW_ORIGINS,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(municipalities.router)
app.include_router(reports.router)
app.include_router(chat.router)
app.include_router(admin.router)
app.include_router(me.router)
app.include_router(visits.router)


@app.get("/health")
def health():
    return {"status": "ok"}
