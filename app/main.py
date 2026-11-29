"""
FastAPI entrypoint — thin read/query layer over data/helio.db + the chatbot.
See MIGRATION_PLAN.md §0/§2: this deliberately does NOT run the LangGraph
pipeline per request; it only reads pre-scored data and does on-demand,
Places/Tavily-free LLM re-synthesis via app.services.refresh.
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.routers import municipalities, reports, chat, admin, me

app = FastAPI(title="Helio API", version="0.1.0")

# Wide-open CORS for now — the frontend origin isn't finalized yet (separate
# repo, per MIGRATION_PLAN.md §4). Tighten to an explicit allow-list once a
# deploy target is picked.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(municipalities.router)
app.include_router(reports.router)
app.include_router(chat.router)
app.include_router(admin.router)
app.include_router(me.router)


@app.get("/health")
def health():
    return {"status": "ok"}
