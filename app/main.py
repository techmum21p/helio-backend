"""
FastAPI entrypoint — thin read/query layer over data/helio.db + the chatbot.
See MIGRATION_PLAN.md §0/§2: this deliberately does NOT run the LangGraph
pipeline per request; it only reads pre-scored data and does on-demand,
Places/Tavily-free LLM re-synthesis via app.services.refresh.
"""
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from app import config
from app.db import store
from app.routers import municipalities, reports, chat, admin, me, visits

# The privacy notice promises IP/visit records are deleted after this many days.
RETENTION_DAYS = 90


@asynccontextmanager
async def lifespan(app: FastAPI):
    if config.cors_default_in_production(os.getenv("CORS_ALLOW_ORIGINS"), os.getenv("DATABASE_URL")):
        logger.warning(
            "CORS_ALLOW_ORIGINS is not set, so only http://localhost:3000 is allowed: "
            "signed-out browsing from a deployed frontend will fail CORS until it is set.")
    try:
        result = store.purge_old_records(RETENTION_DAYS)
        logger.info(f"startup purge ({RETENTION_DAYS} days): {result}")
    except Exception as e:  # never block startup on housekeeping
        logger.error(f"startup purge failed: {type(e).__name__}: {e}")
    yield


app = FastAPI(title="Helio API", version="0.1.0", lifespan=lifespan)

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
