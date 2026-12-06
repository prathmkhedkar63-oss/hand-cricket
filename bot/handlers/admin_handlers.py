import asyncio
import html
import inspect
import logging
import os
import sys
import time
import uuid
from typing import Dict, List, Optional, Tuple
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, BufferedInputFile, InlineKeyboardMarkup, InlineKeyboardButton
from bot.handlers import Command
from config.settings import settings
from database.json_manager import db
from bot.services.tournament_service import TournamentService
from bot.services.solo_tournament_service import SoloTournamentService
from bot.services.host_tournament_service import HostTournamentService
from bot.services.media_service import reply_command
from bot.services.settings_service import AdminSettingsService, SETTING_SPECS
from bot.services.admin_panel_service import AdminPanelService
from bot.keyboards.admin_keyboards import (
    get_admin_dashboard_keyboard,
    get_health_stop_keyboard,
    get_prompt_cancel_keyboard,
    get_systemstats_keyboard,
)
from bot.middlewares.auth_middleware import is_admin_user, is_super_admin

router = Router(name="admin_handlers")
logger = logging.getLogger("admin_handlers")

# Bounded pending custom-input prompts: (user_id, chat_id) -> {"kind": str, "target": str, "expires_at": float}
_pending_admin_inputs: Dict[Tuple[int, int], Dict[str, object]] = {}
_MAX_PENDING_ADMIN_INPUTS = 32
_PENDING_INPUT_TTL_SECONDS = 120.0


def _set_pending_admin_input(user_id: int, chat_id: int, kind: str, target: str = "") -> None:
    now = time.monotonic()
    stale = [k for k, v in _pending_admin_inputs.items() if now >= float(v.get("expires_at", 0.0))]
    for k in stale:
        _pending_admin_inputs.pop(k, None)
    while len(_pending_admin_inputs) >= _MAX_PENDING_ADMIN_INPUTS:
        oldest = next(iter(_pending_admin_inputs))
        _pending_admin_inputs.pop(oldest, None)
    _pending_admin_inputs[(user_id, chat_id)] = {
        "kind": kind,
        "target": target,
        "expires_at": now + _PENDING_INPUT_TTL_SECONDS,
    }


def _clear_pending_admin_input(user_id: int, chat_id: int) -> None:
    _pending_admin_inputs.pop((user_id, chat_id), None)


def _has_pending_admin_input(message: Message) -> bool:
    if not message.from_user or not isinstance(getattr(message, "text", None), str):
        return False
    txt = message.text.strip()
    if not txt or txt.startswith("/"):
        return False
    entry = _pending_admin_inputs.get((message.from_user.id, message.chat.id))
    if not entry:
        return False
    if time.monotonic() >= float(entry.get("expires_at", 0.0)):
        _pending_admin_inputs.pop((message.from_user.id, message.chat.id), None)
        return False
    return True


async def _edit_or_reply_admin(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    msg = getattr(callback, "message", None)
    if msg is None:
        return
    edit_fn = getattr(msg, "edit_text", None)
    if inspect.iscoroutinefunction(edit_fn):
        try:
            await edit_fn(text, reply_markup=reply_markup, parse_mode="HTML")
            return
        except Exception as e:
            if "message is not modified" in str(e).lower():
                return
    await msg.reply(text, reply_markup=reply_markup, parse_mode="HTML")

async def is_admin(user_id: int, username: str = None) -> bool:
    return await is_admin_user(user_id, username)


async def _resolve_target_user(message: Message):
    """Resolve target (user_id, clean_username) from reply or command argument."""
    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        uname = (u.username or u.first_name or str(u.id)).lstrip("@")
        return u.id, uname

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        return None, None

    arg = parts[1].strip().lstrip("@")
    clean_lower = arg.lower()
    users = await db.load("users")
    for uid_str, u_data in users.items():
        if isinstance(u_data, dict) and (u_data.get("username") or "").lstrip("@").lower() == clean_lower:
            return int(uid_str), (u_data.get("username") or arg).lstrip("@")
    if arg.isdigit():
        return int(arg), arg
    return None, arg


@router.message(Command("administrator"))
async def cmd_administrator(message: Message):
    if not message.from_user:
        return
    if not await is_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Only Bot Admins can promote administrators.")
        return

    target_id, target_uname = await _resolve_target_user(message)
    if not target_uname:
        await reply_command(message, "ℹ️ Usage: <code>/administrator @username</code> or reply to a user's message.", parse_mode="HTML")
        return

    clean_lower = target_uname.lower()
    admins = await db.load("admins")
    key = str(target_id) if target_id is not None else f"uname:{clean_lower}"
    admins[key] = {
        "user_id": target_id,
        "username": target_uname,
        "role": "admin",
        "is_active": True,
        "added_at": time.time()
    }
    await db.save("admins", admins)

    await db.append("audit_logs", {
        "actor_id": message.from_user.id,
        "actor": message.from_user.username or str(message.from_user.id),
        "action": "grant_admin",
        "target": target_uname,
        "timestamp": time.time()
    })
    await reply_command(message, f"✅ @{target_uname} is admin now")


@router.message(Command("revoke_admin"))
async def cmd_revoke_admin(message: Message):
    if not message.from_user:
        return
    if not await is_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Only Bot Admins can revoke admin rights.")
        return

    target_id, target_uname = await _resolve_target_user(message)
    if not target_uname:
        await reply_command(message, "ℹ️ Usage: <code>/revoke_admin @username</code> or reply to a user's message.", parse_mode="HTML")
        return

    clean_lower = target_uname.lower()
    super_uname = settings.SUPER_ADMIN_USERNAME.lstrip("@").lower()
    if (target_id is not None and target_id == settings.SUPER_ADMIN_ID) or clean_lower == super_uname:
        await reply_command(message, "🚫 Cannot revoke Super Admin rights.")
        return

    admins = await db.load("admins")
    removed = False
    if target_id is not None and str(target_id) in admins:
        admins.pop(str(target_id), None)
        removed = True
    if f"uname:{clean_lower}" in admins:
        admins.pop(f"uname:{clean_lower}", None)
        removed = True
    for k in [k for k, v in admins.items() if isinstance(v, dict) and (v.get("username") or "").lstrip("@").lower() == clean_lower]:
        admins.pop(k, None)
        removed = True

    if not removed:
        await reply_command(message, f"ℹ️ @{target_uname} is not an admin.")
        return

    await db.save("admins", admins)
    await db.append("audit_logs", {
        "actor_id": message.from_user.id,
        "actor": message.from_user.username or str(message.from_user.id),
        "action": "revoke_admin",
        "target": target_uname,
        "timestamp": time.time()
    })
    await reply_command(message, f"🚫 @{target_uname} admin rights revoked.")


@router.message(Command("messege_push", "message_push"))
async def cmd_messege_push(message: Message, bot: Bot):
    if not message.from_user:
        return
    if not await is_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Only Bot Admins can push broadcast messages.")
        return

    parts = (message.text or "").split(maxsplit=1)
    push_text = parts[1].strip() if len(parts) > 1 else ""
    reply_msg = message.reply_to_message

    if not push_text and not reply_msg:
        await reply_command(
            message,
            "ℹ️ <b>Usage:</b>\n"
            "• <code>/messege_push Your message here</code>\n"
            "• Or reply to any text/photo/video with <code>/messege_push</code>",
            parse_mode="HTML"
        )
        return

    dm_sent, grp_sent, failed = await AdminPanelService.deliver_broadcast(
        bot=bot,
        target="all",
        push_text=push_text,
        from_chat_id=message.chat.id,
        copy_message_id=reply_msg.message_id if (reply_msg and not push_text) else None,
        actor_id=message.from_user.id,
        actor_name=message.from_user.username or str(message.from_user.id),
        action_name="messege_push",
    )
    await reply_command(
        message,
        f"📢 <b>MESSAGE PUSH COMPLETE!</b>\n"
        f"✅ Delivered: <b>{dm_sent + grp_sent}</b> (👤 {dm_sent} DMs • 👥 {grp_sent} Groups)\n"
        f"❌ Failed: <b>{failed}</b>",
        parse_mode="HTML"
    )


@router.message(Command("delete"))
async def cmd_delete_bot_message(message: Message, bot: Bot):
    if not message.from_user or not await is_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Only Bot Admins can delete bot messages.")
        return

    reply_msg = message.reply_to_message
    if not reply_msg:
        await reply_command(message, "ℹ️ Reply to any bot message with <code>/delete</code> to remove it.", parse_mode="HTML")
        return

    if not reply_msg.from_user or reply_msg.from_user.id != bot.id:
        await reply_command(message, "⚠️ You can only delete messages sent by the bot.")
        return

    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=reply_msg.message_id)
    except Exception as e:
        await reply_command(message, f"⚠️ Could not delete message: {e}")
        return

    try:
        await message.delete()
    except Exception:
        pass

def _get_process_ram_mb() -> Optional[float]:
    """Return current process RSS memory in MB via lightweight stdlib metrics helper."""
    from bot.services.system_metrics import get_process_memory_mb

    ram_mb, _ = get_process_memory_mb()
    return None if ram_mb is None else round(ram_mb, 1)


_HEALTH_TICK_INTERVAL_SECONDS: float = 0.5
_HEALTH_MAX_TICKS: Optional[int] = None
_HEALTH_ERROR_BACKOFF_BASE_SECONDS: float = 2.0
_active_health_monitors: dict[int, dict] = {}


def has_active_health_monitor(user_id: int) -> bool:
    """Return True if an owner live /health ticker is active for `user_id`."""
    entry = _active_health_monitors.get(user_id)
    if not entry:
        return False
    task = entry.get("task")
    return bool(task and not task.done())


_BAR_FILL = "██████████"
_BAR_EMPTY = "░░░░░░░░░░"
_RAM_SOFT_BUDGET_MB = 512.0


def _bar_3d(pct: float, width: int = 10) -> str:
    """Zero-allocation tactile bar meter for 3D monospace health cards."""
    clamped = 0.0 if pct < 0.0 else (100.0 if pct > 100.0 else pct)
    filled = round((clamped / 100.0) * width)
    return f"{_BAR_FILL[:filled]}{_BAR_EMPTY[:width - filled]}"


def _format_live_health_text(snap: dict, tick: int, active: bool = True, stop_reason: str = "") -> str:
    """Format a compact 3D-boxed text RAM & CPU monitor with fixed-width alignment."""
    ram_val = snap.get("ram_mb")
    peak_val = snap.get("peak_ram_mb")
    if isinstance(ram_val, (int, float)):
        ram_s = f"{ram_val:.1f} MB"
        ram_pct = min(100, max(0, round((float(ram_val) / _RAM_SOFT_BUDGET_MB) * 100.0)))
    else:
        ram_s = "N/A"
        ram_pct = 0
    peak_s = f"Pk {peak_val:.1f} MB" if isinstance(peak_val, (int, float)) else "Pk N/A"
    cpu_pct = float(snap.get("cpu_pct") or 0.0)
    cpu_norm = float(snap.get("cpu_norm_pct") or 0.0)

    pulse = "🟢" if (tick % 2 == 1) else "🔵"
    if active:
        header = f"⚡ <b>JPL LIVE HEALTH</b> • {pulse} LIVE (Tick #{tick})"
    else:
        safe_reason = html.escape(stop_reason or "Done")
        header = f"⚡ <b>JPL LIVE HEALTH</b> • ⏸️ STOPPED ({safe_reason})"

    r1 = f" ▸ RAM  [{_bar_3d(ram_pct)}] {ram_pct:3d}%".ljust(30)[:30]
    r2 = f"   {ram_s} / {peak_s}".ljust(30)[:30]
    c1 = f" ▸ CPU  [{_bar_3d(min(100.0, cpu_pct))}] {min(999.9, cpu_pct):4.1f}%".ljust(30)[:30]
    c2 = f"   Core {cpu_pct:4.1f}% • Sys {cpu_norm:4.1f}%".ljust(30)[:30]
    e1 = f" ▸ BOT  Live:{snap.get('active_matches', 0):>2} • Buf:{snap.get('pending_balls', 0):>3}".ljust(30)[:30]
    e2 = (
        f"   Tmr:{snap.get('turn_timers', 0):>2} • "
        f"Tbl:{snap.get('db_cached_tables', 0):>2} • "
        f"Av:{snap.get('avatar_cache', 0):>2}"
    ).ljust(30)[:30]
    interval_lbl = f"{_HEALTH_TICK_INTERVAL_SECONDS:g}s"

    return (
        f"{header}\n"
        f"<pre>"
        f"╔══════════════════════════════╗░\n"
        f"║{r1}║▓\n"
        f"║{r2}║▓\n"
        f"╠══════════════════════════════╣▓\n"
        f"║{c1}║▓\n"
        f"║{c2}║▓\n"
        f"╠══════════════════════════════╣▓\n"
        f"║{e1}║▓\n"
        f"║{e2}║▓\n"
        f"╚══════════════════════════════╝▓\n"
        f" ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓"
        f"</pre>\n"
        f"<i>↻ Updates every {interval_lbl} • Tap Stop or send any /command</i>"
    )


async def stop_health_monitor(user_id: int, reason: str = "Stopped on new command") -> bool:
    """Stop any live /health monitor task for `user_id` and mark its message stopped."""
    entry = _active_health_monitors.pop(user_id, None)
    if not entry:
        return False
    task = entry.get("task")
    cur_task = None
    try:
        cur_task = asyncio.current_task()
    except RuntimeError:
        pass
    if task and not task.done() and task is not cur_task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    bot = entry.get("bot")
    chat_id = entry.get("chat_id")
    message_id = entry.get("message_id")
    if bot is not None and chat_id is not None and message_id is not None:
        from bot.services.system_metrics import collect_runtime_metrics

        snap = collect_runtime_metrics(entry.get("prev_cpu"), entry.get("prev_wall"))
        stopped_text = _format_live_health_text(snap, entry.get("tick", 0), active=False, stop_reason=reason)
        try:
            await asyncio.wait_for(
                bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=stopped_text,
                    parse_mode="HTML",
                    reply_markup=None,
                ),
                timeout=2.5,
            )
        except Exception:
            pass
    return True

async def _build_system_health_report(bot: Optional[Bot] = None) -> str:
    """Performs a single lightweight health check across all bot, DB, API, engine, and asset subsystems."""
    from bot.services.game_service import GameService
    from bot.services.media_service import MediaService, VIDEOS_DIR

    backend_mod = sys.modules.get("backend.main")
    app = getattr(backend_mod, "app", None)
    if app is None and settings.API_ENABLED:
        from backend.main import app as _full_app
        app = _full_app

    issues: List[str] = []
    sys_settings = await db.load("settings")
    bot_enabled = bool(sys_settings.get("bot_enabled", True))
    matchmaking = bool(sys_settings.get("matchmaking_enabled", True))

    # 1. Telegram API & Transport
    if bot is not None and callable(getattr(bot, "get_me", None)):
        try:
            t0 = time.perf_counter()
            res = bot.get_me()
            if inspect.isawaitable(res):
                await res
            tg_ms = int((time.perf_counter() - t0) * 1000)
            tg_line = f"✅ Telegram API: Connected ({tg_ms} ms)"
        except Exception as e:
            err = str(e)[:45]
            tg_line = f"❌ Telegram API: Error ({err})"
            issues.append(f"Telegram API error: {err}")
    else:
        tg_line = "✅ Bot Handler: Active"

    webhook_active = bool(
        getattr(bot, "_jpl_webhook_enabled", False)
        or (app is not None and getattr(app.state, "webhook_enabled", False))
    )
    transport_line = (
        "✅ Transport: Render HTTPS Webhook"
        if webhook_active
        else "✅ Transport: Long Polling"
    )
    bot_state_line = "✅ Bot State: Enabled (Accepting Users)" if bot_enabled else "🛑 Bot State: Stopped (Maintenance)"
    if not bot_enabled:
        issues.append("Bot is currently stopped (/start_bot to enable)")

    # 2. Database / Supabase PostgreSQL
    if db.using_external_db:
        if db._pg_pool is not None:
            try:
                t0 = time.perf_counter()
                async with db._pg_pool.acquire() as conn:
                    await conn.fetchval("SELECT 1")
                pg_ms = int((time.perf_counter() - t0) * 1000)
                db_line = f"✅ Database: Supabase PostgreSQL ({pg_ms} ms)"
            except Exception as e:
                db_line = f"❌ Database: PostgreSQL Ping Failed ({str(e)[:35]})"
                issues.append("PostgreSQL query failed")
        else:
            db_line = "⚠️ Database: PostgreSQL Configured (Pool Initializing)"
            issues.append("PostgreSQL pool not yet initialized")
    elif db.database_url and db._pg_failed:
        db_line = "⚠️ Database: Local JSON Fallback (PG Unreachable)"
        issues.append("External PostgreSQL failed — using Local JSON fallback")
    else:
        db_line = "✅ Database: Local Atomic JSON Active"

    # 3. Web Health Server / Optional Admin Panel API
    if settings.API_ENABLED and app is not None:
        api_attached = getattr(app.state, "bot", None) is not None
        dist_ready = (settings.BASE_DIR / "admin_panel" / "dist" / "index.html").exists()
        web_parts = [
            "API Linked" if api_attached else "API Standalone",
            "UI Built" if dist_ready else "UI Not Built",
        ]
        web_line = f"{'✅' if dist_ready else '⚠️'} Web Panel & API: {' • '.join(web_parts)}"
        if not dist_ready:
            issues.append("Admin panel frontend dist/index.html missing")
    else:
        web_line = "✅ Web Panel & API: Lite /health Active"

    # 4. Game Engine & Live Sessions
    from bot.services.system_metrics import collect_runtime_metrics

    snap = collect_runtime_metrics()
    active_matches = snap["active_matches"]
    turn_timers = snap["turn_timers"]
    countdowns = len(SoloTournamentService._running_countdowns)
    pending_balls = snap["pending_balls"]
    engine_line = (
        f"✅ Game Engine: Ready ({active_matches} Live • {turn_timers} Timers • "
        f"{countdowns} Countdowns • {pending_balls} Buffered Balls)"
    )
    mm_line = "✅ Matchmaking: Open" if matchmaking else "⚠️ Matchmaking: Paused in Settings"
    if not matchmaking:
        issues.append("Public matchmaking is disabled in Admin Settings")

    # 5. Media Assets & Scoreboard Image Renderer
    imgs_total = len(MediaService.IMAGES)
    imgs_ok = sum(1 for p in MediaService.IMAGES.values() if p.exists())
    all_clips = {clip for clips in MediaService.VIDEOS.values() for clip in clips}
    clips_ok = sum(1 for clip in all_clips if (VIDEOS_DIR / clip).exists())
    try:
        from game_engine.scoreboard_image import ScoreboardImageGenerator  # noqa: F401
        pillow_ok = True
    except Exception:
        pillow_ok = False
    media_ok = (imgs_ok == imgs_total) and (clips_ok == len(all_clips)) and pillow_ok
    media_line = (
        f"{'✅' if media_ok else '⚠️'} Media & Pillow: "
        f"{imgs_ok}/{imgs_total} Images • {clips_ok}/{len(all_clips)} MP4s • "
        f"{'Pillow OK' if pillow_ok else 'Pillow Missing'}"
    )
    if not media_ok:
        issues.append("Some media assets or Pillow renderer unavailable")

    # 6. Background & Counts
    users = await db.load("users")
    tournaments = await db.load("tournaments")
    matches = await db.load("active_matches")
    known_groups = len(sys_settings.get("known_groups", []))
    keep_alive_set = bool(
        os.environ.get("KEEP_ALIVE_URL")
        or os.environ.get("RENDER_EXTERNAL_URL")
        or os.environ.get("SPACE_HOST")
    )
    ram_mb = snap.get("ram_mb")
    peak_mb = snap.get("peak_ram_mb")
    ram_txt = (
        f" • RAM: <b>{ram_mb:.1f} MB</b>" + (f" (Peak {peak_mb:.1f} MB)" if peak_mb is not None else "")
        if ram_mb is not None
        else ""
    )
    bg_line = (
        f"✅ Background: Keep-Alive {'On' if keep_alive_set else 'Local'} • "
        f"Avatar Cache: {len(MediaService._avatar_cache)}/{MediaService.MAX_AVATAR_CACHE} • "
        f"DB Cache: {snap.get('db_cached_tables', 0)} tbls{ram_txt}"
    )

    verdict = (
        "🟢 <b>All Systems Running Normally!</b>"
        if not issues
        else "⚠️ <b>Attention Needed:</b>\n" + "\n".join(f"  • {item}" for item in issues)
    )

    return (
        f"🖥️ <b>SYSTEM HEALTH CHECK</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{bot_state_line}\n"
        f"{tg_line}\n"
        f"{transport_line}\n"
        f"{db_line}\n"
        f"{web_line}\n"
        f"{engine_line}\n"
        f"{mm_line}\n"
        f"{media_line}\n"
        f"{bg_line}\n"
        f"📊 Data: <b>{len(users)}</b> Players • <b>{known_groups}</b> Groups • "
        f"<b>{len(tournaments)}</b> Cups • <b>{len(matches)}</b> Matches\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{verdict}"
    )


@router.message(Command("start_bot"))
async def cmd_start_bot(message: Message):
    if not is_super_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Only the Bot Owner can start the bot.")
        return

    sys_settings = await db.load("settings")
    sys_settings["bot_enabled"] = True
    await db.save("settings", sys_settings)

    await db.append("audit_logs", {
        "actor_id": message.from_user.id,
        "actor": message.from_user.username or str(message.from_user.id),
        "action": "start_bot",
        "target": "system",
        "timestamp": time.time()
    })
    health_report = await _build_system_health_report(getattr(message, "bot", None))
    await reply_command(
        message,
        f"✅ <b>BOT STARTED!</b>\n"
        f"The bot is now active and accepting commands from all players.\n\n"
        f"{health_report}",
        parse_mode="HTML"
    )

@router.message(Command("stop_bot"))
async def cmd_stop_bot(message: Message, bot: Bot):
    if not is_super_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Only the Bot Owner can stop the bot.")
        return

    sys_settings = await db.load("settings")
    sys_settings["bot_enabled"] = False
    await db.save("settings", sys_settings)

    await db.append("audit_logs", {
        "actor_id": message.from_user.id,
        "actor": message.from_user.username or str(message.from_user.id),
        "action": "stop_bot",
        "target": "system",
        "timestamp": time.time()
    })

    # Cancel all active turn timers and solo countdowns so nothing runs while stopped
    from bot.services.game_service import GameService
    from game_engine.scoreboard import ScoreboardFormatter
    for mid in list(GameService._turn_timers.keys()):
        GameService.cancel_turn_timer(mid)
    for tid, task in list(SoloTournamentService._running_countdowns.items()):
        if task and not task.done():
            task.cancel()
        SoloTournamentService._running_countdowns.pop(tid, None)

    # Display current scorecards for any ongoing matches even while stopping
    for m in list(GameService.active_matches.values()):
        sb = ScoreboardFormatter.format_live_scoreboard(m)
        if m.group_chat_id:
            try:
                await bot.send_message(chat_id=m.group_chat_id, text=sb, parse_mode="HTML")
            except Exception:
                pass

    await reply_command(message, "🛑 <b>BOT STOPPED!</b>\n\nMaintenance mode enabled. Scorecards for ongoing matches have been displayed. Regular players cannot interact until you run /start_bot.", parse_mode="HTML")

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if not await is_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Super Admin privileges required.")
        return

    _clear_pending_admin_input(message.from_user.id, message.chat.id)
    text, kb = await AdminPanelService.render_dashboard()
    await reply_command(message, text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("settings"))
async def cmd_admin_settings(message: Message):
    if not message.from_user or not await is_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Bot Admin privileges required.")
        return
    args = (message.text or "").split(maxsplit=1)
    cat = args[1].strip().lower() if len(args) > 1 else "modes"
    text, kb = await AdminPanelService.render_settings_tab(cat)
    await reply_command(message, text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("set"))
async def cmd_set_setting(message: Message):
    if not message.from_user or not await is_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Access denied. Bot Admin privileges required.")
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        s = await AdminSettingsService.load_settings()
        lines = ["⚙️ <b>ALL CONFIGURABLE SETTINGS</b> (<code>/set &lt;key&gt; &lt;value&gt;</code>)\n"]
        for spec in SETTING_SPECS.values():
            cur = AdminSettingsService.format_value(spec, s.get(spec.key, spec.default))
            lines.append(f"• <code>{spec.key}</code> = <b>{html.escape(cur)}</b>")
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⚙️ Open Interactive Settings", callback_data="admin:settings")]])
        await reply_command(message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
        return

    key = parts[1].strip().lower()
    raw_val = parts[2].strip()
    spec = SETTING_SPECS.get(key)
    if not spec:
        await reply_command(message, f"❌ Unknown setting <code>{html.escape(key)}</code>. Run <code>/set</code> to see all keys.", parse_mode="HTML")
        return
    if spec.owner_only and not is_super_admin(message.from_user.id, message.from_user.username):
        await reply_command(message, "🚫 Only the Bot Owner can change this setting.")
        return
    try:
        _, saved_val = await AdminSettingsService.set_setting(
            key,
            raw_val,
            actor_id=message.from_user.id,
            actor_name=message.from_user.username or str(message.from_user.id),
        )
    except ValueError as exc:
        await reply_command(message, f"⚠️ {html.escape(str(exc))}")
        return
    fmt = AdminSettingsService.format_value(spec, saved_val)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⚙️ Open Category", callback_data=f"admin:st:{spec.category}")]])
    await reply_command(
        message,
        f"✅ Updated <b>{html.escape(spec.label)}</b> (<code>{spec.key}</code>) → <b>{html.escape(fmt)}</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )

@router.message(Command("createtournament"))
async def cmd_create_tournament(message: Message):
    if not await is_admin(message.from_user.id, message.from_user.username):
        return

    args = message.text.split(maxsplit=2)
    mode = "solo"
    if len(args) > 1 and args[1].lower() in ["solo", "host"]:
        mode = args[1].lower()
    name = args[2] if len(args) > 2 else f"Hand Cricket Cup ({mode.upper()})"

    t_id = f"trn_{uuid.uuid4().hex[:6]}"
    is_group = message.chat.type in ["group", "supergroup"]
    group_id = message.chat.id if is_group else None

    t = await TournamentService.create_tournament(
        tournament_id=t_id,
        name=name,
        description=f"Official {mode} hand cricket championship",
        mode=mode,
        group_chat_id=group_id,
        creator_id=message.from_user.id
    )

    arena_note = (
        f"🏟️ <b>Playing Group:</b> This group (<code>{message.chat.id}</code>)\n"
        if is_group else
        f"ℹ️ <i>To link this tournament to a specific group, go to that group and type:</i>\n<code>/setgroup {t_id}</code>\n"
    )

    await reply_command(
        message,
        f"✅ <b>Tournament Created!</b>\n\n"
        f"🏆 Name: <b>{t['name']}</b>\n"
        f"🆔 ID: <code>{t_id}</code>\n"
        f"⚙️ Mode: <b>{mode.upper()}</b>\n"
        f"{arena_note}\n"
        f"Players can join with <code>/tournaments</code> or register buttons in the group.",
        parse_mode="HTML"
    )

@router.message(Command("setgroup"))
async def cmd_set_group(message: Message):
    """
    Dynamically binds a tournament to the current Telegram group!
    Allows playing tournaments in any group on demand.
    """
    if message.chat.type not in ["group", "supergroup"]:
        await reply_command(message, "⚠️ This command must be used inside the Telegram group where you want to play.")
        return

    args = message.text.split()
    if len(args) < 2:
        await reply_command(message, "Usage: <code>/setgroup &lt;tournament_id&gt;</code>", parse_mode="HTML")
        return

    t_id = args[1]
    tournaments = await db.load("tournaments")
    t = tournaments.get(t_id)
    if not t:
        await reply_command(message, "❌ Tournament not found.")
        return

    # Check permission (Super Admin or authorized host)
    user_id = message.from_user.id
    is_auth_host = await HostTournamentService.is_host_authorized(user_id, t_id)
    if not await is_admin(user_id, message.from_user.username) and not is_auth_host:
        await reply_command(message, "🚫 You are not authorized to configure this tournament.")
        return

    t["group_chat_id"] = message.chat.id
    await db.save("tournaments", tournaments)

    await reply_command(
        message,
        f"🏟️ <b>ARENA SET SUCCESSFULLY!</b>\n\n"
        f"🏆 Tournament: <b>{t['name']}</b> (<code>{t_id}</code>)\n"
        f"📍 Group: <b>{message.chat.title or message.chat.id}</b>\n\n"
        f"All batting deliveries, scoreboards, and announcements for this tournament will now take place in this group!",
        parse_mode="HTML"
    )

@router.message(Command("startsolo"))
async def cmd_start_solo(message: Message, bot: Bot):
    """
    Triggers the 120-second automated solo tournament countdown.
    Automatically detects the tournament for this group if none specified.
    """
    if not message.from_user:
        return
    if not await is_admin(message.from_user.id, message.from_user.username):
        return

    tournaments = await db.load("tournaments")
    args = (message.text or "").split()
    t_id = None

    if len(args) >= 2:
        t_id = args[1]
    else:
        # If in a group, look for active solo tournament for this group (most recent first)
        if message.chat.type in ["group", "supergroup"]:
            for tid, t in reversed(list(tournaments.items())):
                if t.get("mode") == "solo" and t.get("status") in ["registration", "countdown"] and t.get("group_chat_id") == message.chat.id:
                    t_id = tid
                    break

    if not t_id:
        await reply_command(message, "Usage: <code>/startsolo &lt;tournament_id&gt;</code> (or run in a group that has an active solo tournament)", parse_mode="HTML")
        return

    t = tournaments.get(t_id)
    if not t:
        await reply_command(message, "Tournament not found.")
        return

    # If run in group and tournament had no group set, bind it now!
    if message.chat.type in ["group", "supergroup"]:
        t["group_chat_id"] = message.chat.id
        await db.save("tournaments", tournaments)

    group_id = t.get("group_chat_id", message.chat.id)
    success, msg = await SoloTournamentService.start_countdown(t_id, bot, group_id)
    await reply_command(message, msg)

@router.message(Command("cancelsolo"))
async def cmd_cancel_solo(message: Message, bot: Bot):
    if not message.from_user:
        return
    if not await is_admin(message.from_user.id, message.from_user.username):
        return

    tournaments = await db.load("tournaments")
    args = (message.text or "").split()
    t_id = None
    if len(args) >= 2:
        t_id = args[1]
    elif message.chat.type in ["group", "supergroup"]:
        for tid, t in reversed(list(tournaments.items())):
            if t.get("mode") == "solo" and t.get("status") == "countdown" and t.get("group_chat_id") == message.chat.id:
                t_id = tid
                break

    if not t_id:
        await reply_command(message, "Usage: <code>/cancelsolo &lt;tournament_id&gt;</code>", parse_mode="HTML")
        return

    success, msg = await SoloTournamentService.cancel_countdown(t_id, bot, message.from_user.id)
    await reply_command(message, msg)

@router.message(Command("players"))
async def cmd_admin_players(message: Message):
    if not message.from_user or not await is_admin(message.from_user.id, message.from_user.username):
        return
    text, kb = await AdminPanelService.render_players_page(0)
    await reply_command(message, text, reply_markup=kb, parse_mode="HTML")

@router.message(Command("hosts"))
async def cmd_admin_hosts(message: Message):
    if not message.from_user or not await is_admin(message.from_user.id, message.from_user.username):
        return
    text, kb = await AdminPanelService.render_hosts_admins()
    await reply_command(message, text, reply_markup=kb, parse_mode="HTML")

@router.message(Command("matches"))
async def cmd_admin_matches(message: Message):
    if not message.from_user or not await is_admin(message.from_user.id, message.from_user.username):
        return
    text, kb = await AdminPanelService.render_matches_page(0)
    await reply_command(message, text, reply_markup=kb, parse_mode="HTML")

@router.message(Command("systemstats"))
async def cmd_systemstats(message: Message):
    if not message.from_user or not await is_admin(message.from_user.id, message.from_user.username):
        return

    report = await _build_system_health_report(getattr(message, "bot", None))
    is_owner = is_super_admin(message.from_user.id, getattr(message.from_user, "username", None))
    await reply_command(message, report, reply_markup=get_systemstats_keyboard(is_owner), parse_mode="HTML")


async def _run_health_monitor_loop(user_id: int, chat_id: int, message_id: int, bot: Bot) -> None:
    """Background low-RAM ticker that edits owner's text /health message until stopped."""
    from bot.services.system_metrics import collect_runtime_metrics

    try:
        from aiogram.exceptions import (
            TelegramBadRequest,
            TelegramForbiddenError,
            TelegramNetworkError,
            TelegramRetryAfter,
        )
    except Exception:
        TelegramBadRequest = TelegramForbiddenError = TelegramNetworkError = TelegramRetryAfter = ()

    stop_kb = get_health_stop_keyboard(user_id)
    transient_errors = 0
    try:
        tick = 1
        next_tick_at = time.monotonic() + _HEALTH_TICK_INTERVAL_SECONDS
        while True:
            tick += 1
            sleep_for = next_tick_at - time.monotonic()
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)
            else:
                await asyncio.sleep(0)
            next_tick_at = time.monotonic() + _HEALTH_TICK_INTERVAL_SECONDS
            entry = _active_health_monitors.get(user_id)
            if not entry or entry.get("message_id") != message_id:
                return
            snap = collect_runtime_metrics(entry.get("prev_cpu"), entry.get("prev_wall"))
            entry["prev_cpu"] = snap["cpu_time"]
            entry["prev_wall"] = snap["wall_time"]
            entry["tick"] = tick
            text = _format_live_health_text(snap, tick=tick, active=True)
            try:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=stop_kb,
                )
                transient_errors = 0
            except TelegramRetryAfter as e:
                wait_s = min(float(getattr(e, "retry_after", 2.0)) + 0.5, max(0.05, _HEALTH_ERROR_BACKOFF_BASE_SECONDS * 30.0))
                await asyncio.sleep(wait_s)
                next_tick_at = time.monotonic() + _HEALTH_TICK_INTERVAL_SECONDS
            except TelegramForbiddenError:
                _active_health_monitors.pop(user_id, None)
                return
            except TelegramBadRequest as e:
                err_low = str(e).lower()
                if "not modified" in err_low:
                    continue
                if any(tok in err_low for tok in ("message to edit not found", "message_id_invalid", "chat not found")):
                    logger.warning(f"Live /health monitor stopped because message is unavailable: {e}")
                    _active_health_monitors.pop(user_id, None)
                    return
                logger.warning(f"Transient /health monitor BadRequest (continuing): {e}")
                await asyncio.sleep(_HEALTH_ERROR_BACKOFF_BASE_SECONDS)
                next_tick_at = time.monotonic() + _HEALTH_TICK_INTERVAL_SECONDS
            except (TelegramNetworkError, asyncio.TimeoutError, OSError):
                transient_errors += 1
                await asyncio.sleep(min(10.0, _HEALTH_ERROR_BACKOFF_BASE_SECONDS * transient_errors))
                next_tick_at = time.monotonic() + _HEALTH_TICK_INTERVAL_SECONDS
            except Exception as e:
                logger.warning(f"Transient /health monitor error (continuing): {e}", exc_info=True)
                await asyncio.sleep(_HEALTH_ERROR_BACKOFF_BASE_SECONDS)
                next_tick_at = time.monotonic() + _HEALTH_TICK_INTERVAL_SECONDS
    except asyncio.CancelledError:
        return


@router.message(Command("health"))
async def cmd_health(message: Message, bot: Optional[Bot] = None):
    """Owner-only live 3D text RAM & CPU monitor with inline Stop button and auto-stop on any command."""
    if not message.from_user:
        return
    user = message.from_user
    if not is_super_admin(user.id, getattr(user, "username", None)):
        if getattr(message.chat, "type", None) == "private":
            await reply_command(message, "🚫 Access denied. Bot Owner privileges required.")
        return

    bot = bot or getattr(message, "bot", None)
    if bot is None:
        return

    await stop_health_monitor(user.id, reason="Restarted")

    from bot.services.system_metrics import collect_runtime_metrics

    snap = collect_runtime_metrics()
    text = _format_live_health_text(snap, tick=1, active=True)
    stop_kb = get_health_stop_keyboard(user.id)
    sent = await reply_command(message, text, parse_mode="HTML", reply_markup=stop_kb)
    msg_id = getattr(sent, "message_id", None)
    if not isinstance(msg_id, int):
        return

    chat_id = getattr(getattr(sent, "chat", None), "id", None) or message.chat.id
    entry = {
        "bot": bot,
        "chat_id": chat_id,
        "message_id": msg_id,
        "prev_cpu": snap["cpu_time"],
        "prev_wall": snap["wall_time"],
        "tick": 1,
        "task": None,
    }
    _active_health_monitors[user.id] = entry
    entry["task"] = asyncio.create_task(_run_health_monitor_loop(user.id, chat_id, msg_id, bot))


@router.callback_query(F.data.startswith("health_stop:"))
async def on_health_stop_callback(callback: CallbackQuery):
    """Stop the owner's live /health ticker when the inline Stop Monitoring button is clicked."""
    if not callback.from_user:
        return
    user = callback.from_user
    if not is_super_admin(user.id, getattr(user, "username", None)):
        await callback.answer("🚫 Bot Owner only.", show_alert=True)
        return
    parts = (callback.data or "").split(":", 1)
    target_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else user.id
    if target_id != user.id:
        await callback.answer("🚫 Only the monitor owner can stop it.", show_alert=True)
        return
    stopped = await stop_health_monitor(user.id, reason="Stopped by button")
    if stopped:
        await callback.answer("🛑 Live monitoring stopped.")
    else:
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
        await callback.answer("ℹ️ Monitor already stopped.")

@router.message(_has_pending_admin_input)
async def on_pending_admin_input(message: Message, bot: Optional[Bot] = None):
    user = message.from_user
    if not user or not await is_admin(user.id, user.username):
        return
    entry = _pending_admin_inputs.pop((user.id, message.chat.id), None)
    if not entry:
        return
    raw = (message.text or "").strip()
    if raw.lower() == "cancel":
        await reply_command(message, "✖️ Cancelled.")
        return

    kind = str(entry.get("kind") or "")
    target = str(entry.get("target") or "")
    actor_name = user.username or str(user.id)
    bot_inst = bot or getattr(message, "bot", None)

    if kind == "setting":
        spec = SETTING_SPECS.get(target)
        if not spec:
            return
        if spec.owner_only and not is_super_admin(user.id, user.username):
            await reply_command(message, "🚫 Bot Owner only.")
            return
        try:
            await AdminSettingsService.set_setting(target, raw, actor_id=user.id, actor_name=actor_name)
        except ValueError as exc:
            _set_pending_admin_input(user.id, message.chat.id, "setting", target)
            await reply_command(message, f"⚠️ {html.escape(str(exc))}\nTry again or type <code>cancel</code>.", parse_mode="HTML")
            return
        text, kb = await AdminPanelService.render_setting_editor(target)
        await reply_command(message, f"✅ Saved!\n\n{text}", reply_markup=kb, parse_mode="HTML")
        return

    if kind == "search_player":
        found = await AdminPanelService.resolve_user_query(raw)
        if not found:
            await reply_command(message, "❌ No matching player found.", parse_mode="HTML")
            return
        uid_int, _ = found
        text, kb = await AdminPanelService.render_player_detail(str(uid_int), page=0)
        await reply_command(message, text, reply_markup=kb, parse_mode="HTML")
        return

    if kind in {"add_host", "add_admin"}:
        found = await AdminPanelService.resolve_user_query(raw)
        if not found:
            await reply_command(message, "❌ Could not resolve user. Provide a registered @username or numeric user ID.")
            return
        uid_int, uname = found
        if kind == "add_host":
            await HostTournamentService.assign_host(uid_int, uname, assigned_tournaments=["*"], assigned_by=user.id)
            notice = f"🛡️ @{html.escape(uname)} granted Host privileges."
        else:
            admins = await db.load("admins")
            if not isinstance(admins, dict):
                admins = {}
            admins[str(uid_int)] = {"user_id": uid_int, "username": uname.lstrip("@"), "role": "admin", "is_active": True, "added_at": time.time()}
            await db.save("admins", admins)
            await db.append("audit_logs", {"actor_id": user.id, "actor": actor_name, "action": "grant_admin", "target": uname, "timestamp": time.time()})
            notice = f"👑 @{html.escape(uname)} promoted to Bot Admin."
        text, kb = await AdminPanelService.render_hosts_admins()
        await reply_command(message, f"{notice}\n\n{text}", reply_markup=kb, parse_mode="HTML")
        return

    if kind in {"create_solo", "create_host"}:
        mode = "solo" if kind == "create_solo" else "host"
        t_id = f"trn_{uuid.uuid4().hex[:6]}"
        t_name = f"Hand Cricket Cup ({mode.upper()})" if raw in {"-", "default"} else raw[:48]
        is_group = message.chat.type in ["group", "supergroup"]
        sys_s = await AdminSettingsService.load_settings()
        await TournamentService.create_tournament(
            tournament_id=t_id,
            name=t_name,
            description=f"Official {mode} hand cricket championship",
            mode=mode,
            group_chat_id=message.chat.id if is_group else None,
            creator_id=user.id,
            max_balls=int(sys_s.get("max_balls", settings.DEFAULT_MAX_BALLS)),
        )
        text, kb = await AdminPanelService.render_tournament_detail(t_id)
        await reply_command(message, f"✅ Created!\n\n{text}", reply_markup=kb, parse_mode="HTML")
        return

    if kind == "bc" and bot_inst is not None:
        dm_sent, grp_sent, failed = await AdminPanelService.deliver_broadcast(
            bot=bot_inst,
            target=target or "all",
            push_text=raw,
            from_chat_id=message.chat.id,
            actor_id=user.id,
            actor_name=actor_name,
            action_name="admin_broadcast",
        )
        await reply_command(
            message,
            f"📢 <b>BROADCAST SENT ({html.escape(target.upper())})!</b>\n"
            f"✅ Delivered: <b>{dm_sent + grp_sent}</b> (👤 {dm_sent} DMs • 👥 {grp_sent} Groups)\n"
            f"❌ Failed: <b>{failed}</b>",
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("admin:"))
async def on_admin_callback(callback: CallbackQuery, bot: Optional[Bot] = None):
    if not callback.from_user:
        return
    if not await is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Unauthorized.", show_alert=True)
        return

    user = callback.from_user
    actor_name = user.username or str(user.id)
    chat_id = callback.message.chat.id if getattr(callback, "message", None) and getattr(callback.message, "chat", None) else user.id
    bot_inst = bot or getattr(callback, "bot", None)
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else "dash"

    # Immediate snapshot backup (exact answer string preserved)
    if action == "backup":
        path = await db.create_backup("admin_manual")
        await callback.answer(f"Backup created: {os.path.basename(path)}", show_alert=True)
        return

    # Top-level menu entries (reply cleanly from dashboard)
    top_renderers = {
        "players": lambda: AdminPanelService.render_players_page(0),
        "hosts": AdminPanelService.render_hosts_admins,
        "tournaments": lambda: AdminPanelService.render_tournaments_page(0),
        "matches": lambda: AdminPanelService.render_matches_page(0),
        "settings": lambda: AdminPanelService.render_settings_tab("modes"),
        "audit": lambda: AdminPanelService.render_audit_page(0),
        "broadcast": AdminPanelService.render_broadcast_menu,
        "backup_menu": AdminPanelService.render_backup_menu,
    }
    if action in top_renderers:
        text, kb = await top_renderers[action]()
        await callback.message.reply(text, reply_markup=kb, parse_mode="HTML")
        await callback.answer()
        return

    if action == "systemstats":
        report = await _build_system_health_report(bot_inst)
        is_owner = is_super_admin(user.id, getattr(user, "username", None))
        await callback.message.reply(report, reply_markup=get_systemstats_keyboard(is_owner), parse_mode="HTML")
        await callback.answer()
        return

    if action == "dash":
        _clear_pending_admin_input(user.id, chat_id)
        text, kb = await AdminPanelService.render_dashboard()
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    # Interactive Settings tabs, toggles, presets & custom prompts
    if action == "st":
        cat = parts[2] if len(parts) > 2 else "modes"
        text, kb = await AdminPanelService.render_settings_tab(cat)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action == "tg" and len(parts) >= 4:
        cat, key = parts[2], parts[3]
        spec = SETTING_SPECS.get(key)
        if not spec:
            await callback.answer("Unknown setting.", show_alert=True)
            return
        if spec.owner_only and not is_super_admin(user.id, getattr(user, "username", None)):
            await callback.answer("🚫 Only Bot Owner can toggle Bot Power.", show_alert=True)
            return
        _, new_val = await AdminSettingsService.toggle_setting(key, actor_id=user.id, actor_name=actor_name)
        text, kb = await AdminPanelService.render_settings_tab(cat)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(f"{spec.label}: {'ON ✅' if new_val else 'OFF ❌'}")
        return

    if action == "ed" and len(parts) >= 3:
        key = parts[2]
        if key not in SETTING_SPECS:
            await callback.answer("Unknown setting.", show_alert=True)
            return
        text, kb = await AdminPanelService.render_setting_editor(key)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action == "sv" and len(parts) >= 4:
        key, raw_val = parts[2], parts[3]
        try:
            _, val = await AdminSettingsService.set_setting(key, raw_val, actor_id=user.id, actor_name=actor_name)
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        spec = SETTING_SPECS[key]
        text, kb = await AdminPanelService.render_setting_editor(key)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(f"{spec.label} = {AdminSettingsService.format_value(spec, val)}")
        return

    if action == "pr" and len(parts) >= 3:
        key = parts[2]
        spec = SETTING_SPECS.get(key)
        if not spec:
            await callback.answer("Unknown setting.", show_alert=True)
            return
        if spec.owner_only and not is_super_admin(user.id, getattr(user, "username", None)):
            await callback.answer("🚫 Bot Owner only.", show_alert=True)
            return
        _set_pending_admin_input(user.id, chat_id, "setting", key)
        await callback.message.reply(
            f"✏️ Send the new value for <b>{html.escape(spec.label)}</b> (<code>{key}</code>), or type <code>cancel</code>:",
            reply_markup=get_prompt_cancel_keyboard(f"admin:ed:{key}"),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if action == "rst_ask":
        text, kb = await AdminPanelService.render_settings_tab("modes", confirm_reset=True)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer("Confirm resetting settings to defaults.")
        return

    if action == "rst_ok":
        await AdminSettingsService.reset_defaults(actor_id=user.id, actor_name=actor_name)
        text, kb = await AdminPanelService.render_settings_tab("modes")
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer("↺ Settings reset to defaults!", show_alert=True)
        return

    if action == "clr_media":
        from bot.services.media_service import MediaService
        MediaService._file_id_cache.clear()
        MediaService._video_file_id_cache.clear()
        MediaService._avatar_cache.clear()
        MediaService.prune_caches(force_gc=True)
        await callback.answer("🧹 Cleared image, video & avatar caches!", show_alert=True)
        return

    # Players management
    if action == "plp":
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        text, kb = await AdminPanelService.render_players_page(page)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action == "pls":
        _set_pending_admin_input(user.id, chat_id, "search_player")
        await callback.message.reply(
            "🔍 Send the player's <code>@username</code> or numeric <code>user_id</code> (or <code>cancel</code>):",
            reply_markup=get_prompt_cancel_keyboard("admin:players"),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if action in {"plv", "plra"} and len(parts) >= 3:
        uid_str = parts[2]
        page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        text, kb = await AdminPanelService.render_player_detail(uid_str, page=page, confirm_reset=(action == "plra"))
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action in {"plb", "plu", "plh", "pla", "plrc"} and len(parts) >= 3:
        uid_str = parts[2]
        page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        if action in {"plb", "plu"}:
            ok, msg = await AdminPanelService.toggle_player_ban(uid_str, user.id, actor_name)
        elif action == "plh":
            ok, msg = await AdminPanelService.toggle_host_role(uid_str, user.id, actor_name)
        elif action == "pla":
            ok, msg = await AdminPanelService.toggle_admin_role(uid_str, user.id, actor_name)
        else:
            ok, msg = await AdminPanelService.reset_player_stats(uid_str, user.id, actor_name)
        text, kb = await AdminPanelService.render_player_detail(uid_str, page=page)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(msg, show_alert=not ok)
        return

    # Hosts & Admins management
    if action in {"hadd", "aadd"}:
        _set_pending_admin_input(user.id, chat_id, "add_host" if action == "hadd" else "add_admin")
        role_lbl = "Host" if action == "hadd" else "Bot Admin"
        await callback.message.reply(
            f"Send the <code>@username</code> or numeric <code>user_id</code> to make {role_lbl} (or <code>cancel</code>):",
            reply_markup=get_prompt_cancel_keyboard("admin:hosts"),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if action == "htog" and len(parts) >= 3:
        ok, msg = await AdminPanelService.toggle_host_role(parts[2], user.id, actor_name)
        text, kb = await AdminPanelService.render_hosts_admins()
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(msg, show_alert=not ok)
        return

    if action == "arev" and len(parts) >= 3:
        key = parts[2]
        ok, msg = await AdminPanelService.toggle_admin_role(key.removeprefix("uname:"), user.id, actor_name)
        text, kb = await AdminPanelService.render_hosts_admins()
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(msg, show_alert=not ok)
        return

    # Tournaments management
    if action == "trp":
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        text, kb = await AdminPanelService.render_tournaments_page(page)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action == "trnew" and len(parts) >= 3:
        mode = "solo" if parts[2] == "solo" else "host"
        _set_pending_admin_input(user.id, chat_id, f"create_{mode}")
        await callback.message.reply(
            f"🏆 Send the <b>{mode.upper()}</b> tournament name (or send <code>-</code> for default, <code>cancel</code> to abort):",
            reply_markup=get_prompt_cancel_keyboard("admin:tournaments"),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if action == "trv" and len(parts) >= 3:
        text, kb = await AdminPanelService.render_tournament_detail(parts[2])
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action in {"trgo", "trstop", "tract", "trarc"} and len(parts) >= 3:
        tid = parts[2]
        msg = "Done."
        if action == "trarc":
            _, msg = await AdminPanelService.archive_tournament(tid, user.id, actor_name)
        elif action == "trgo":
            t = await db.get("tournaments", tid)
            gid = (t or {}).get("group_chat_id") or chat_id
            _, msg = await SoloTournamentService.start_countdown(tid, bot_inst, gid)
        elif action == "trstop":
            _, msg = await SoloTournamentService.cancel_countdown(tid, bot_inst, user.id)
        elif action == "tract":
            tournaments = await db.load("tournaments")
            if isinstance(tournaments, dict) and tid in tournaments:
                tournaments[tid]["status"] = "active"
                await db.save("tournaments", tournaments)
                msg = "🚀 Tournament marked ACTIVE."
            else:
                msg = "Tournament not found."
        text, kb = await AdminPanelService.render_tournament_detail(tid)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(msg[:180], show_alert=True)
        return

    # Matches management
    if action == "mtp":
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        text, kb = await AdminPanelService.render_matches_page(page)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action == "mtv" and len(parts) >= 3:
        text, kb = await AdminPanelService.render_match_detail(parts[2])
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action in {"mtpr", "mtcan", "mtw1", "mtw2"} and len(parts) >= 3:
        mid = parts[2]
        if action == "mtpr":
            ok, msg = await AdminPanelService.toggle_match_pause_resume(mid, bot_inst, user.id, actor_name)
        elif action == "mtcan":
            ok, msg = await AdminPanelService.cancel_match_admin(mid, bot_inst, user.id, actor_name)
        else:
            ok, msg = await AdminPanelService.override_match_winner(mid, 1 if action == "mtw1" else 2, bot_inst, user.id, actor_name)
        text, kb = await AdminPanelService.render_match_detail(mid)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(msg, show_alert=not ok)
        return

    # Broadcast, Export, Groups, Audit pagination, RAM cleanup, Live /health
    if action == "bc" and len(parts) >= 3:
        target = parts[2] if parts[2] in {"all", "dms", "groups"} else "all"
        _set_pending_admin_input(user.id, chat_id, "bc", target)
        await callback.message.reply(
            f"📢 Send the broadcast text for <b>{target.upper()}</b> now (HTML supported, or type <code>cancel</code>):",
            reply_markup=get_prompt_cancel_keyboard("admin:broadcast"),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if action == "export_json":
        payload, fname = await AdminPanelService.build_export_json_bytes()
        doc = BufferedInputFile(payload, filename=fname)
        await callback.message.reply_document(document=doc, caption=f"📦 Full DB JSON Export (<code>{fname}</code>)", parse_mode="HTML")
        await callback.answer("Exported!")
        return

    if action == "groups":
        text, kb = await AdminPanelService.render_groups_panel()
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action == "prune_groups":
        s = await db.load("settings")
        groups = [g for g in (s.get("known_groups", []) if isinstance(s, dict) else []) if isinstance(g, int)]
        removed = 0
        if bot_inst is not None and groups:
            alive = []
            for gid in groups:
                try:
                    await bot_inst.get_chat(gid)
                    alive.append(gid)
                except Exception:
                    removed += 1
                await asyncio.sleep(0.05)
            s["known_groups"] = alive
            await db.save("settings", s)
        text, kb = await AdminPanelService.render_groups_panel()
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer(f"🧹 Pruned {removed} unreachable group(s).", show_alert=True)
        return

    if action == "aup":
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        text, kb = await AdminPanelService.render_audit_page(page)
        await _edit_or_reply_admin(callback, text, reply_markup=kb)
        await callback.answer()
        return

    if action == "ram_clean":
        from bot.services.system_metrics import perform_ram_cleanup, get_process_memory_mb
        before_mb, _ = get_process_memory_mb()
        res = perform_ram_cleanup(aggressive=True)
        after_mb = res.get("ram_mb")
        if before_mb is not None and after_mb is not None:
            summary = f"🧹 RAM Sweep: {before_mb:.1f} MB → {after_mb:.1f} MB (evicted {res['evicted']} tbls)"
        else:
            summary = f"🧹 RAM Sweep complete (evicted {res['evicted']} tbls)"
        await callback.answer(summary, show_alert=True)
        return

    if action == "live_health":
        if not is_super_admin(user.id, getattr(user, "username", None)):
            await callback.answer("🚫 Bot Owner only.", show_alert=True)
            return
        proxy_msg = type("HealthProxy", (), {
            "from_user": user,
            "chat": callback.message.chat,
            "message_id": getattr(callback.message, "message_id", None),
            "answer": callback.message.answer,
        })()
        await callback.answer("Starting live /health monitor...")
        await cmd_health(proxy_msg, bot=bot_inst)
        return

    await callback.answer(f"Admin action: {action}")
