import sys
from pathlib import Path

# Add project root directory to sys.path so modules like config, database, bot can be imported
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import asyncio
from concurrent.futures import ThreadPoolExecutor
import gc
import logging
import os
from aiogram import Bot
from config.settings import settings
from database.json_manager import db
from bot import setup_bot
from bot.services.solo_tournament_service import SoloTournamentService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("main_runner")

async def run_fastapi():
    import uvicorn
    from backend.main import app
    config = uvicorn.Config(
        app=app,
        host=settings.API_HOST,
        port=settings.API_PORT,
        log_level="warning",
        access_log=False,
        backlog=64,
        limit_concurrency=32,
        timeout_keep_alive=5,
        h11_max_incomplete_event_size=16384,
    )
    server = uvicorn.Server(config)
    logger.info(f"Starting FastAPI Server on {settings.API_HOST}:{settings.API_PORT}")
    await server.serve()

async def run_bot(bot: Bot, dp):
    logger.info("Initializing Hand Cricket Bot...")
    try:
        await bot.me()
    except Exception:
        pass
    # Register native Telegram command list popups (skips redundant API sync if schema hash matches)
    from bot.bot_instance import setup_bot_commands
    await setup_bot_commands(bot, skip_if_unchanged=True)

    # Recover any in-progress matches & solo tournament countdowns interrupted by restart
    from bot.services.game_service import GameService
    await GameService.recover_active_matches()
    await SoloTournamentService.recover_active_countdowns(bot)

    webhook_url = settings.resolve_webhook_url() if settings.API_ENABLED else None
    used_updates = dp.resolve_used_update_types()
    if webhook_url:
        from backend.main import app
        secret = settings.resolve_webhook_secret()
        app.state.webhook_secret = secret
        await asyncio.sleep(2)
        registered = False
        for attempt in range(1, 4):
            try:
                await bot.set_webhook(
                    url=webhook_url,
                    secret_token=secret,
                    allowed_updates=used_updates,
                    drop_pending_updates=False,
                )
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

    if settings.API_ENABLED:
        from backend.main import app
        app.state.webhook_enabled = False
    try:
        await bot.delete_webhook(drop_pending_updates=False)
    except Exception:
        pass
    logger.info("Starting Telegram Bot Polling...")
    await dp.start_polling(bot, allowed_updates=used_updates)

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
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=10.0)
    while True:
        try:
            async with aiohttp.ClientSession(timeout=timeout) as client:
                async with client.get(url):
                    pass
        except Exception as e:
            logger.debug(f"Keep-alive ping failed: {e}")
        await asyncio.sleep(600)  # Every 10 minutes (keeps Render free tier awake)

def _trim_process_memory() -> None:
    """Runs garbage collection and returns freed heap pages to the OS on Linux."""
    from bot.services.system_metrics import trim_os_memory

    trim_os_memory()


async def memory_cleanup_worker():
    """Adaptive background memory cleaner: sweeps in 30s during bursts/high RAM, relaxes to 90s when idle."""
    from bot.services.system_metrics import perform_ram_cleanup

    idle_streak = 0
    sleep_secs = 30.0
    while True:
        await asyncio.sleep(sleep_secs)
        try:
            res = perform_ram_cleanup(aggressive=False)
            did_work = res["over_watermark"] or res["evicted"] > 0 or res["pruned"] > 0 or res["cleared_pil"]
            if not res["is_idle"] or did_work:
                idle_streak = 0
                sleep_secs = 30.0
            else:
                idle_streak += 1
                sleep_secs = 45.0 if idle_streak == 1 else 90.0
        except Exception as e:
            logger.debug(f"Memory cleanup error: {e}")
            sleep_secs = 45.0

async def main():
    # Cap default thread pool executor to save thread stack/glibc arena RAM on 0.1 vCPU containers
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jpl-worker")
    loop.set_default_executor(executor)

    # 1. Initialize local tables & connect external PostgreSQL DB (if DATABASE_URL is set)
    db.initialize_tables()
    ext_connected = await db.init_external_db()
    logger.info(f"Database ready (mode={'postgresql' if ext_connected else 'local_json'}).")

    # 2. Setup Bot and conditionally attach to FastAPI state for Webhook + Admin Broadcast
    bot, dp = setup_bot()
    if settings.API_ENABLED:
        from backend.main import app
        app.state.bot = bot
        app.state.dp = dp
        app.state.webhook_secret = settings.resolve_webhook_secret()
        app.state.webhook_enabled = bool(settings.resolve_webhook_url())
    _trim_process_memory()
    # Freeze permanent startup module/schema objects and slightly widen gen0 GC threshold to reduce pauses
    gc.freeze()
    gc.set_threshold(1200, 12, 12)

    # 3. Concurrently run Bot, optional FastAPI Admin API, Keep-Alive Pinger, and Periodic RAM Cleanup
    from bot.services.game_service import GameService
    tasks = [
        run_bot(bot, dp),
        keep_alive_worker(),
        memory_cleanup_worker(),
    ]
    if settings.API_ENABLED:
        tasks.insert(0, run_fastapi())
    try:
        await asyncio.gather(*tasks)
    finally:
        await GameService.flush_pending_balls()
        await db.close()
        executor.shutdown(wait=False)

if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        try:
            import uvloop
            uvloop.install()
        except Exception:
            pass
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot & API service stopped.")
