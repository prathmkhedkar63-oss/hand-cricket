import sys
from pathlib import Path

# Add project root directory to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import os
import asyncio
import logging
import time
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config.settings import settings
from backend.authentication.auth import create_access_token
from backend.api.players import router as players_router
from backend.api.tournaments import router as tournaments_router
from backend.api.matches import router as matches_router
from backend.api.hosts import router as hosts_router
from backend.api.settings import router as settings_router
from database.json_manager import db

try:
    import orjson as _orjson
except ImportError:
    _orjson = None

_enable_docs = os.environ.get("ENABLE_API_DOCS", "0").strip().lower() in {"1", "true", "yes"}
app = FastAPI(
    title="Hand Cricket Bot - Admin API",
    version="1.0.0",
    description="Production-grade REST API powering the Hand Cricket Bot & Tournament Management System",
    docs_url="/docs" if _enable_docs else None,
    redoc_url="/redoc" if _enable_docs else None,
    openapi_url="/openapi.json" if _enable_docs else None,
)
app.state.bot = None
app.state.dp = None
app.state.webhook_enabled = False
app.state.webhook_secret = None

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class LoginRequest(BaseModel):
    username: str
    password: str

@app.post("/api/auth/login", tags=["Auth"])
async def login(req: LoginRequest):
    if req.username == settings.ADMIN_USERNAME and req.password == settings.ADMIN_PASSWORD:
        token = create_access_token({"sub": req.username, "role": "superadmin"})
        return {
            "access_token": token,
            "token_type": "bearer",
            "username": req.username
        }
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

# Include Routers
app.include_router(players_router)
app.include_router(tournaments_router)
app.include_router(matches_router)
app.include_router(hosts_router)
app.include_router(settings_router)

_webhook_logger = logging.getLogger("telegram_webhook")
_bg_webhook_tasks: set = set()


def _on_webhook_task_done(task: asyncio.Task) -> None:
    _bg_webhook_tasks.discard(task)
    try:
        exc = task.exception()
        if exc is not None:
            _webhook_logger.error(f"Unhandled webhook update error: {exc}", exc_info=exc)
    except asyncio.CancelledError:
        pass


@app.post(settings.WEBHOOK_PATH, tags=["Telegram"])
async def telegram_webhook(request: Request):
    """Receives Telegram webhook updates and ACKs fast so heavy sends never stall Telegram's queue."""
    expected_secret = getattr(request.app.state, "webhook_secret", None)
    if expected_secret:
        got_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if got_secret != expected_secret:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid webhook secret")

    bot = getattr(request.app.state, "bot", None)
    dp = getattr(request.app.state, "dp", None)
    if bot is None or dp is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Bot dispatcher not ready")

    from aiogram.types import Update
    if _orjson is not None:
        payload = _orjson.loads(await request.body())
    else:
        payload = await request.json()
    update = Update.model_validate(payload, context={"bot": bot})
    task = asyncio.create_task(dp.feed_update(bot, update))
    _bg_webhook_tasks.add(task)
    task.add_done_callback(_on_webhook_task_done)
    # Wait up to 25ms so lightweight updates/tests settle immediately while heavy uploads/DB calls return 200 OK cleanly
    await asyncio.wait({task}, timeout=0.025)
    return {"ok": True}

_health_prev_cpu = None
_health_prev_wall = None


@app.get("/health", tags=["Health"])
async def health_check():
    global _health_prev_cpu, _health_prev_wall
    from bot.services.system_metrics import collect_runtime_metrics

    snap = collect_runtime_metrics(_health_prev_cpu, _health_prev_wall)
    _health_prev_cpu = snap["cpu_time"]
    _health_prev_wall = snap["wall_time"]
    return {
        "status": "healthy",
        "storage": "postgresql" if db.using_external_db else "json",
        "bot_mode": "webhook" if getattr(app.state, "webhook_enabled", False) else "polling",
        "timestamp": time.time(),
        "ram_mb": snap["ram_mb"],
        "peak_ram_mb": snap["peak_ram_mb"],
        "cpu_pct": snap["cpu_pct"],
        "cpu_norm_pct": snap["cpu_norm_pct"],
        "db_cached_tables": snap["db_cached_tables"],
        "active_matches": snap["active_matches"],
        "pending_balls": snap["pending_balls"],
        "avatar_cache": snap["avatar_cache"],
    }

# Mount admin panel static files if built
admin_dist_path = Path(__file__).resolve().parent.parent / "admin_panel" / "dist"
if admin_dist_path.exists():
    app.mount("/", StaticFiles(directory=str(admin_dist_path), html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host=settings.API_HOST, port=settings.API_PORT, reload=False)
