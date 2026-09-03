"""CASHGUARD FastAPI application entrypoint."""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.repositories.financial_repository import init_db
from app.api import routes as routes_module
from app.api.routes import router


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # Restores investigation cases, the allocation ledger, and label
    # counters from SQLite so a server restart does not erase prior
    # results (see routes.load_persisted_state for details).
    routes_module.load_persisted_state()
    yield


app = FastAPI(
    title="CASHGUARD",
    description="An evidence-bounded AI finance controller — Explain Every Rupee.",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(router)

# Static frontend (SPA), mounted AFTER the API router so every existing
# API path above still takes priority -- this mount only ever serves
# paths the router doesn't already handle (e.g. "/", "/app.js", "/styles.css").
# No API route, schema, or financial logic is touched by this addition.
_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if _FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")
