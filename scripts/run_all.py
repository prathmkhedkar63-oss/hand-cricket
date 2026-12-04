import sys
from pathlib import Path

# Add project root directory to sys.path so modules like config, database, bot can be imported
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import asyncio
import logging
import os
import httpx
import uvicorn
from aiogram import Bot
from config.settings import settings
from database.json_manager import db
from bot import setup_bot
from bot.services.solo_tournament_service import SoloTournamentService
from backend.main import app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("main_runner")

async def run_fastapi():
    config = uvicorn.Config(app=app, host=settings.API_HOST, port=settings.API_PORT, log_level="info")
    server = uvicorn.Server(config)
    logger.info(f"Starting FastAPI Server on {settings.API_HOST}:{settings.API_PORT}")
    await server.serve()

async def run_bot(bot: Bot, dp):
    logger.info("Initializing Hand Cricket Bot...")
    # Register native Telegram command list popups
    from bot.bot_instance import setup_bot_commands
    await setup_bot_commands(bot)

    # Recover any in-progress matches & solo tournament countdowns interrupted by restart
    from bot.services.game_service import GameService
    await GameService.recover_active_matches()
    await SoloTournamentService.recover_active_countdowns(bot)

    webhook_url = settings.resolve_webhook_url()
    if webhook_url:
        secret = settings.resolve_webhook_secret()
        app.state.webhook_secret = secret
        await asyncio.sleep(2)
        registered = False
        for attempt in range(1, 4):
            try:
                await bot.set_webhook(url=webhook_url, secret_token=secret, drop_pending_updates=False)
                app.state.webhook_enabled = True
                registered = True
                logger.info(f"Telegram Webhook enabled: {webhook_url}")
                break
            except Exception as e:
                logger.warning(f"Webhook registration attempt {attempt}/3 failed: {e}")
                await asyncio.sleep(3)
        if registered:
            return
        logger.warning("Falling back to Telegram long polling after webhook registration failures.")

    app.state.webhook_enabled = False
    try:
        await bot.delete_webhook(drop_pending_updates=False)
    except Exception:
        pass
    logger.info("Starting Telegram Bot Polling...")
    await dp.start_polling(bot)

async def keep_alive_worker():
    """
    Periodically pings the public /health endpoint (if KEEP_ALIVE_URL, RENDER_EXTERNAL_URL,
    or SPACE_HOST is set) so free-tier cloud containers stay awake.
    """
    url = os.environ.get("KEEP_ALIVE_URL")
    if not url:
        render_url = os.environ.get("RENDER_EXTERNAL_URL")
        space_host = os.environ.get("SPACE_HOST")
        if render_url:
            url = f"{render_url.rstrip('/')}/health"
        elif space_host:
            url = f"https://{space_host}/health"
    if not url:
        return

    await asyncio.sleep(30)
    logger.info(f"Keep-alive pinger enabled for: {url}")
    async with httpx.AsyncClient(timeout=10.0) as client:
        while True:
            try:
                await client.get(url)
            except Exception as e:
                logger.debug(f"Keep-alive ping failed: {e}")
            await asyncio.sleep(600)  # Every 10 minutes (keeps Render free tier awake)

async def memory_cleanup_worker():
    """Periodically prunes bounded in-memory image/avatar caches and collects garbage for Render 512MB RAM."""
    from bot.services.media_service import MediaService
    while True:
        await asyncio.sleep(1200)  # Every 20 minutes
        try:
            MediaService.prune_caches(force_gc=True)
        except Exception as e:
            logger.debug(f"Memory cleanup error: {e}")

async def main():
    # 1. Initialize local tables & connect external PostgreSQL DB (if DATABASE_URL is set)
    db.initialize_tables()
    ext_connected = await db.init_external_db()
    logger.info(f"Database ready (mode={'postgresql' if ext_connected else 'local_json'}).")

    # 2. Setup Bot and attach to FastAPI state for Webhook + Admin Broadcast
    bot, dp = setup_bot()
    app.state.bot = bot
    app.state.dp = dp
    app.state.webhook_secret = settings.resolve_webhook_secret()
    app.state.webhook_enabled = bool(settings.resolve_webhook_url())

    # 3. Concurrently run FastAPI Admin API, Aiogram Bot, Keep-Alive Pinger, and Periodic RAM Cleanup
    from bot.services.game_service import GameService
    try:
        await asyncio.gather(
            run_fastapi(),
            run_bot(bot, dp),
            keep_alive_worker(),
            memory_cleanup_worker()
        )
    finally:
        await GameService.flush_pending_balls()
        await db.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot & API service stopped.")
