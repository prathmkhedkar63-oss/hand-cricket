import asyncio
import html
import time
import uuid
import random
import re
from datetime import datetime
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from bot.handlers import Command
from database.json_manager import db
from config.settings import settings
from bot.services.stats_service import StatsService, resolve_player_name, format_user_tag
from bot.services.tournament_service import TournamentService
from bot.services.solo_tournament_service import SoloTournamentService
from bot.services.game_service import GameService
from bot.services.media_service import MediaService, reply_command
from bot.services.settings_service import AdminSettingsService
from bot.middlewares.auth_middleware import is_admin_user
from game_engine.models import MatchStatus
from game_engine.scoreboard import ScoreboardFormatter
from bot.keyboards.game_keyboards import (
    get_tournament_register_keyboard,
    get_group_start_keyboard,
    get_dm_start_keyboard,
    get_rulebook_keyboard,
    get_profile_keyboard,
    get_leaderboard_keyboard,
    get_claim_host_keyboard,
    get_toss_call_keyboard,
    get_toss_choice_keyboard
)

router = Router(name="player_handlers")

# Bounded in-memory toss state: toss_id -> dict
_active_tosses: dict = {}
# Guards duplicate lobby/match creation on rapid double-clicks or command bursts
_pending_launches: set = set()


async def _show_or_edit(callback: CallbackQuery, text: str, reply_markup=None):
    """Edits the current text message in-place, or sends a new message if coming from a photo card."""
    try:
        if callback.message and callback.message.text is not None:
            await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
            return
    except Exception:
        pass
    if callback.message:
        await callback.message.answer(text, reply_markup=reply_markup, parse_mode="HTML")


async def _check_launch_gate(mode_key: str, user_id: int, username: str = "") -> tuple:
    """Enforce Admin maintenance, matchmaking, and per-mode launch switches."""
    s = await AdminSettingsService.load_settings()
    if s.get("maintenance_mode", False) and not await is_admin_user(user_id, username):
        return False, "🔧 Bot is in Maintenance Mode right now. New games are paused!", s
    if not s.get("matchmaking_enabled", True):
        return False, "🚫 Public matchmaking is currently paused by Admin.", s
    mode_map = {
        "solo": ("solo_mode_enabled", "🚫 Solo Tournaments are currently disabled in Admin Settings."),
        "host": ("host_mode_enabled", "🚫 Host Tournaments are currently disabled in Admin Settings."),
        "bot_1v1": ("bot_1v1_enabled", "🚫 Smart Bot 1v1 is currently disabled in Admin Settings."),
    }
    flag_info = mode_map.get(mode_key)
    if flag_info and not s.get(flag_info[0], True):
        return False, flag_info[1], s
    return True, "", s


RULEBOOK_PAGES = {
    "basics": (
        "📖 <b>JPL CRICKET BOT • RULE BOOK (1/5)</b>\n"
        "──────────\n"
        "🏏 <b>BASICS & SCORING</b>\n\n"
        "• <b>Numbers:</b> Solo Cup uses <b>1–6</b> • Host/1v1 uses <b>0–6</b>\n"
        "• <b>WICKET (OUT):</b> Bowler & Batsman pick the <b>same number</b>\n"
        "• <b>RUNS:</b> Numbers differ ➡️ Batsman scores their chosen number\n"
        "• <b>2 Innings:</b> Both sides bat & bowl once\n"
        "• <b>Target:</b> 2nd Innings chases <code>1st Innings + 1</code>"
    ),
    "ball": (
        "📖 <b>JPL CRICKET BOT • RULE BOOK (2/5)</b>\n"
        "──────────\n"
        "🎯 <b>HOW EVERY BALL WORKS</b>\n\n"
        "1️⃣ <b>Bowler</b> types a secret number privately in <b>Bot DM</b>\n"
        "2️⃣ <b>Batsman</b> types their shot directly in the <b>Group Chat</b>\n"
        "3️⃣ Bot reveals both numbers with an <b>MP4 clip</b> + <b>2-line commentary</b>\n"
        "4️⃣ Every <b>6 balls</b>, a custom <b>Over Scorecard Image</b> is posted\n"
        "5️⃣ At <b>Match End</b>, a <b>Final Scorecard + Best Performance</b> card is posted"
    ),
    "tourn": (
        "📖 <b>JPL CRICKET BOT • RULE BOOK (3/5)</b>\n"
        "──────────\n"
        "🏆 <b>TOURNAMENT MODES</b>\n\n"
        "⚡ <b>Solo Rotation Cup (/start_solo):</b>\n"
        "• 120s countdown • Batsman rotates <b>on OUT only</b>\n"
        "• Bowlers rotate in cycle every 6 balls (or mid-over if bowler takes strike)\n\n"
        "🏟️ <b>Host Team League (/start_tournament):</b>\n"
        "• Claim host, build <b>Team A vs Team B</b> (up to 11 each)\n"
        "• Commands: <code>/add_a</code>, <code>/add_b</code>, <code>/cap_a</code>, <code>/cap_b</code>, <code>/overs</code>, <code>/toss</code>, <code>/start_match</code>"
    ),
    "timers": (
        "📖 <b>JPL CRICKET BOT • RULE BOOK (4/5)</b>\n"
        "──────────\n"
        "⏱️ <b>TIMERS, PENALTIES & SUPER OVER</b>\n\n"
        "• <b>60s Turn Timer:</b> Every bowler & batsman has 60 seconds per ball\n"
        "• <b>Bowler Timeout:</b> +6 runs to batsman + 1 warning\n"
        "• <b>Batsman Timeout:</b> -6 runs penalty + 1 warning\n"
        "• <b>3 Warnings:</b> Automatic dismissal (or Host appoints replacement)\n"
        "• <b>Tie Breaker:</b> Equal scores trigger an instant <b>1-Over Super Over</b>!"
    ),
    "ai": (
        "📖 <b>JPL CRICKET BOT • RULE BOOK (5/5)</b>\n"
        "──────────\n"
        "🤖 <b>SMART BOT & FAIR PLAY</b>\n\n"
        "• <b>/challenge_bot:</b> Play 1v1 anytime in Group or Bot DM\n"
        "• <b>Adaptive AI:</b> Tracks your patterns without cheating—bowls first in secret\n"
        "• <b>/score:</b> View a live generated scorecard image anytime\n"
        "• <b>/cancel:</b> Group admins can cancel a stuck match or tournament"
    ),
}

async def has_active_group_session(chat_id: int) -> bool:
    tournaments = await db.load("tournaments")
    for t in tournaments.values():
        if t.get("group_chat_id") == chat_id and t.get("status") in ["registration", "countdown", "active"]:
            return True
    for m in GameService.active_matches.values():
        if m.group_chat_id == chat_id and m.status in [MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK]:
            return True
    return False

_group_admin_cache: dict = {}
_GROUP_ADMIN_CACHE_TTL: float = 60.0

async def is_group_admin_or_super(bot: Bot, chat_id: int, user_id: int, username: str = "") -> bool:
    if await is_admin_user(user_id, username):
        return True
    now = time.monotonic()
    key = (id(bot), chat_id, user_id)
    cached = _group_admin_cache.get(key)
    if cached is not None and (now - cached[0]) < _GROUP_ADMIN_CACHE_TTL:
        return cached[1]
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        is_adm = member.status in ["administrator", "creator"]
        if len(_group_admin_cache) >= 128:
            oldest = min(_group_admin_cache, key=lambda k: _group_admin_cache[k][0])
            _group_admin_cache.pop(oldest, None)
        _group_admin_cache[key] = (now, is_adm)
        return is_adm
    except Exception:
        return False

@router.message(Command("start"))
async def cmd_start(message: Message, bot: Bot):
    if not message.from_user:
        return
    from bot.services.media_service import MediaService
    user = message.from_user
    username = resolve_player_name(user)
    safe_username = html.escape(username)
    await StatsService.get_or_create_user(user.id, user.username, user.full_name or user.first_name or "")

    # In a group chat: Prevent double-start if a tournament/match is already active!
    reply_mid = getattr(message, "message_id", None)
    if message.chat.type in ["group", "supergroup"]:
        if await has_active_group_session(message.chat.id):
            await reply_command(
                message,
                "⚠️ <b>A tournament or match is already ongoing in this group!</b>\n"
                "Finish it first or a group admin can cancel it with /cancel.",
                parse_mode="HTML"
            )
            return

        keyboard = get_group_start_keyboard()
        text = (
            f"🏏 <b>JPL CRICKET BOT</b>\n"
            f"──────────\n"
            f"Welcome <b>{safe_username}</b>! Pick a mode below:\n\n"
            f"⚡ <b>Solo Cup:</b> 120s automated knockout (1–6)\n"
            f"🏟️ <b>Host Tournament:</b> Team A vs Team B\n"
            f"🤖 <b>Challenge Bot:</b> Instant 1v1 vs Smart AI"
        )
        await MediaService.send_with_image(
            bot, message.chat.id, "welcome", text, reply_markup=keyboard, reply_to_message_id=reply_mid
        )
        return

    # In private chat: Clean full-fledged Main Hub
    text = (
        f"🏏 <b>JPL CRICKET BOT</b>\n"
        f"──────────\n"
        f"Welcome, <b>{safe_username}</b>! You're ready to play.\n\n"
        f"🎯 <b>Bowler:</b> Type your secret number in DM\n"
        f"🏏 <b>Batsman:</b> Type your shot in Group (or DM vs Bot)\n\n"
        f"<i>Use the buttons below to play, read rules, or check stats:</i>"
    )
    await MediaService.send_with_image(
        bot, message.chat.id, "welcome", text, reply_markup=get_dm_start_keyboard(), reply_to_message_id=reply_mid
    )

# Group Start Menu Callbacks
@router.callback_query(F.data == "menu:start_solo")
async def on_menu_start_solo(callback: CallbackQuery, bot: Bot):
    chat_id = callback.message.chat.id
    user = callback.from_user
    allowed, deny_msg, sys_s = await _check_launch_gate("solo", user.id, user.username or "")
    if not allowed:
        await callback.answer(deny_msg, show_alert=True)
        return
    launch_key = ("solo", chat_id)
    if launch_key in _pending_launches or await has_active_group_session(chat_id):
        await callback.answer("⚠️ A game or tournament is already active in this group!", show_alert=True)
        return

    username = resolve_player_name(user)

    if not await MediaService.ensure_dm_open(bot, user.id):
        bot_uname = GameService._get_bot_username(bot).lstrip("@")
        await callback.answer(
            f"❌ Please /start @{bot_uname} in DM first so I can send secret bowling turns!",
            show_alert=True
        )
        return

    _pending_launches.add(launch_key)
    try:
        await callback.answer("⚡ Launching Solo Arena!", show_alert=False)

        t_id = f"solo_{uuid.uuid4().hex[:6]}"
        t_name = f"Solo Arena #{t_id[-4:]}"
        cd_secs = int(sys_s.get("solo_countdown_seconds", settings.SOLO_TOURNAMENT_COUNTDOWN_SECONDS))
        default_balls = int(sys_s.get("max_balls", settings.DEFAULT_MAX_BALLS))

        # Create solo tournament in this group
        await TournamentService.create_tournament(
            tournament_id=t_id,
            name=t_name,
            description=f"Automated {cd_secs}s solo tournament (1-6)",
            mode="solo",
            group_chat_id=chat_id,
            creator_id=user.id,
            max_balls=default_balls
        )

        # Auto-register creator
        await TournamentService.register_player(t_id, user.id, username)

        # Launch 120-second countdown (sends the single announcement + Join/Withdraw/Force Start keyboard)
        await SoloTournamentService.start_countdown(t_id, bot, chat_id)
        try:
            await callback.message.delete()
        except Exception:
            pass
    finally:
        _pending_launches.discard(launch_key)

@router.callback_query(F.data == "menu:start_tourn")
async def on_menu_start_tourn(callback: CallbackQuery, bot: Bot):
    chat_id = callback.message.chat.id
    user = callback.from_user
    allowed, deny_msg, sys_s = await _check_launch_gate("host", user.id, user.username or "")
    if not allowed:
        await callback.answer(deny_msg, show_alert=True)
        return
    launch_key = ("tourn", chat_id)
    if launch_key in _pending_launches or await has_active_group_session(chat_id):
        await callback.answer("⚠️ A game or tournament is already active in this group!", show_alert=True)
        return

    username = resolve_player_name(user)

    _pending_launches.add(launch_key)
    try:
        t_id = f"tourn_{uuid.uuid4().hex[:6]}"
        t_name = f"Championship Trophy #{t_id[-4:]}"
        default_balls = int(sys_s.get("max_balls", settings.DEFAULT_MAX_BALLS))

        # Create host tournament in this group (host not yet claimed)
        await TournamentService.create_tournament(
            tournament_id=t_id,
            name=t_name,
            description="Host-managed Team A vs Team B tournament",
            mode="host",
            group_chat_id=chat_id,
            creator_id=user.id,
            host_id=None,
            max_balls=default_balls
        )

        await callback.answer("Host Tournament created! Claim host role below.", show_alert=False)
        try:
            await callback.message.delete()
        except Exception:
            pass

        # Present [I AM THE HOST] button cleanly (no internal IDs, no @ pings)
        from bot.services.media_service import MediaService
        keyboard = get_claim_host_keyboard(t_id)
        text = (
            f"🏆 <b>JPL CRICKET BOT • HOST TOURNAMENT</b>\n\n"
            f"🏆 <b>{html.escape(str(t_name))}</b>\n"
            f"Mode: <b>Team A vs Team B</b>\n"
            f"Created by: <b>{html.escape(username.lstrip('@'))}</b>\n\n"
            f"👉 <i>Tap below to claim host controls:</i>"
        )
        await MediaService.send_with_image(bot, chat_id, "match_start", text, reply_markup=keyboard)
    finally:
        _pending_launches.discard(launch_key)

@router.callback_query(F.data == "menu:cancel")
async def on_menu_cancel(callback: CallbackQuery):
    await callback.answer("Cancelled.")
    try:
        await callback.message.delete()
    except Exception:
        pass

# Direct commands: /start_solo, /start_tournament, and /cancel
@router.message(Command("start_solo"))
async def cmd_start_solo_direct(message: Message, bot: Bot):
    if not message.from_user:
        return
    if message.chat.type == "private":
        await reply_command(message, "⚠️ Tournaments can only be started in a group chat! Add me to a group and try again.")
        return
    user = message.from_user
    allowed, deny_msg, sys_s = await _check_launch_gate("solo", user.id, user.username or "")
    if not allowed:
        await reply_command(message, deny_msg)
        return
    chat_id = message.chat.id
    if message.chat.type in ["group", "supergroup"] and await has_active_group_session(chat_id):
        await reply_command(message, "⚠️ A tournament or match is already active in this group! Use /cancel first.")
        return

    username = resolve_player_name(user)

    if not await MediaService.ensure_dm_open(bot, user.id):
        bot_uname = GameService._get_bot_username(bot).lstrip("@")
        await reply_command(
            message,
            f"❌ Please start me in DM first (https://t.me/{bot_uname}) so I can send your secret bowling turns!",
            parse_mode="HTML"
        )
        return

    args = (message.text or "").split(maxsplit=1)
    t_id = f"solo_{uuid.uuid4().hex[:6]}"
    t_name = args[1] if len(args) > 1 else f"Solo Cup #{t_id[-4:]}"
    default_balls = int(sys_s.get("max_balls", settings.DEFAULT_MAX_BALLS))

    await TournamentService.create_tournament(
        tournament_id=t_id,
        name=t_name,
        description="Automated solo tournament (1-6)",
        mode="solo",
        group_chat_id=chat_id,
        creator_id=user.id,
        max_balls=default_balls
    )
    await TournamentService.register_player(t_id, user.id, username)
    await SoloTournamentService.start_countdown(t_id, bot, chat_id)

@router.message(Command("start_tournament"))
async def cmd_start_tournament_direct(message: Message, bot: Bot):
    if not message.from_user:
        return
    if message.chat.type == "private":
        await reply_command(message, "⚠️ Tournaments can only be started in a group chat! Add me to a group and try again.")
        return
    user = message.from_user
    allowed, deny_msg, sys_s = await _check_launch_gate("host", user.id, user.username or "")
    if not allowed:
        await reply_command(message, deny_msg)
        return
    from bot.services.media_service import MediaService
    chat_id = message.chat.id
    if message.chat.type in ["group", "supergroup"] and await has_active_group_session(chat_id):
        await reply_command(message, "⚠️ A tournament or match is already active in this group! Use /cancel first.")
        return

    username = resolve_player_name(user)

    args = (message.text or "").split(maxsplit=1)
    t_id = f"tourn_{uuid.uuid4().hex[:6]}"
    t_name = args[1] if len(args) > 1 else f"Premier Trophy #{t_id[-4:]}"
    default_balls = int(sys_s.get("max_balls", settings.DEFAULT_MAX_BALLS))

    await TournamentService.create_tournament(
        tournament_id=t_id,
        name=t_name,
        description="Host-managed tournament",
        mode="host",
        group_chat_id=chat_id,
        creator_id=user.id,
        host_id=None,
        max_balls=default_balls
    )

    keyboard = get_claim_host_keyboard(t_id)
    text = (
        f"🏆 <b>JPL CRICKET BOT • HOST TOURNAMENT</b>\n\n"
        f"🏆 <b>{html.escape(str(t_name))}</b>\n"
        f"Created by: <b>{html.escape(username)}</b>\n\n"
        f"👉 <i>Tap below to claim host controls:</i>"
    )
    await MediaService.send_with_image(bot, chat_id, "match_start", text, reply_markup=keyboard)

@router.message(Command("cancel"))
async def cmd_cancel_group_tournament(message: Message, bot: Bot):
    """
    Cancels all ongoing tournaments and matches in the current group,
    or cancels an active 1v1 /challenge_bot match in private DM.
    """
    if not message.from_user:
        return
    user = message.from_user
    chat_id = message.chat.id

    if not GameService.active_matches:
        await GameService.recover_active_matches()

    async def _persist_cancelled_matches(cancelled_list):
        if not cancelled_list:
            return
        active_db = await db.load("active_matches")
        active_dirty = False
        for m in cancelled_list:
            if isinstance(active_db, dict) and active_db.pop(m.match_id, None) is not None:
                active_dirty = True
        if active_dirty:
            await db.save("active_matches", active_db)

    if message.chat.type == "private":
        cancelled = []
        for mid in [k for k, m in GameService.active_matches.items() if m.group_chat_id == chat_id]:
            m = GameService.active_matches.get(mid)
            if m:
                await GameService.cleanup_transients(mid, bot)
                await GameService._delete_last_prompt(mid, m.group_chat_id, bot)
                GameService.cleanup_match_cache(mid)
                m.status = MatchStatus.ABANDONED
                m.result_text = f"Cancelled by @{user.username or user.id}"
                cancelled.append(m)
        if not cancelled:
            await reply_command(message, "ℹ️ You have no active match in DM.")
            return
        await _persist_cancelled_matches(cancelled)
        for m in cancelled:
            await reply_command(message, ScoreboardFormatter.format_live_scoreboard(m), parse_mode="HTML")
        await reply_command(message, "🛑 Your DM match has been cancelled.")
        return

    if message.chat.type not in ["group", "supergroup"]:
        await reply_command(message, "This command is for cancelling ongoing tournaments/matches in a group or DM.")
        return
    if not await is_group_admin_or_super(bot, message.chat.id, user.id, user.username or ""):
        await reply_command(message, "🚫 Only Group Admins or Bot Admins can cancel ongoing tournaments or matches!")
        return

    chat_id = message.chat.id
    cancelled_tournaments = 0
    cancelled_matches = []

    # 1. Cancel ongoing tournaments in this group
    tournaments = await db.load("tournaments")
    for tid, t in tournaments.items():
        if t.get("group_chat_id") == chat_id and t.get("status") in ["registration", "countdown", "active"]:
            t["status"] = "cancelled"
            t["countdown_end_time"] = None
            task = SoloTournamentService._running_countdowns.pop(tid, None)
            if task and not task.done():
                task.cancel()
            SoloTournamentService._clear_tournament_state(tid)
            await SoloTournamentService._cleanup_reminders(tid, bot)
            cancelled_tournaments += 1

    if cancelled_tournaments:
        await db.save("tournaments", tournaments)

    # 2. Cancel ongoing matches in this group & display their scorecards
    active_ids = [
        mid for mid, m in GameService.active_matches.items()
        if m.group_chat_id == chat_id
    ]
    for mid in active_ids:
        match = GameService.active_matches.get(mid)
        if match:
            await GameService.cleanup_transients(mid, bot)
            await GameService._delete_last_prompt(mid, match.group_chat_id, bot)
            GameService.cleanup_match_cache(mid)
            match.status = MatchStatus.ABANDONED
            match.result_text = f"Cancelled by @{user.username or user.id}"
            cancelled_matches.append(match)

    await _persist_cancelled_matches(cancelled_matches)

    if cancelled_tournaments == 0 and not cancelled_matches:
        await reply_command(message, "ℹ️ No ongoing tournaments or matches found in this group.")
        return

    for m in cancelled_matches:
        sb = ScoreboardFormatter.format_live_scoreboard(m)
        await reply_command(message, sb, parse_mode="HTML")

    await reply_command(
        message,
        f"🛑 <b>CANCELLED BY ADMIN</b>\n\n"
        f"• Cancelled Tournaments: <b>{cancelled_tournaments}</b>\n"
        f"• Cancelled Matches: <b>{len(cancelled_matches)}</b>\n"
        f"• Action by: @{html.escape(str(user.username or user.id))}",
        parse_mode="HTML"
    )

@router.message(Command("help"))
async def cmd_help(message: Message):
    text = (
        f"📖 <b>HAND CRICKET BOT - COMMAND LIST & GUIDE</b>\n\n"
        f"🏏 <b>PLAYER COMMANDS:</b>\n"
        f"• /start - Register player & check bot status\n"
        f"• /help - Show this complete command list\n"
        f"• /profile - View your profile and win rate\n"
        f"• /stats - Career stats (runs, avg, streaks)\n"
        f"• /leaderboard - Global rankings & top performers\n"
        f"• /tournaments - View tournaments available in this chat\n"
        f"• /mytournaments - View your joined tournaments\n"
        f"• /rules - Hand cricket game rules\n\n"
        f"🛡️ <b>HOST COMMANDS:</b>\n"
        f"• /host - Open interactive Host Control Panel\n"
        f"• /add_a - Add players to Team A (max 11)\n"
        f"• /add_b - Add players to Team B (max 11)\n"
        f"• /remove_a - Remove players from Team A\n"
        f"• /remove_b - Remove players from Team B\n"
        f"• /swap - Substitute a player by roster number\n"
        f"• /cap_a - Set Team A Captain\n"
        f"• /cap_b - Set Team B Captain\n"
        f"• /overs - Set match overs limit\n"
        f"• /teams - View team rosters & captains\n"
        f"• /start_match - Launch Team A vs Team B match\n"
        f"• /appoint_bowler - Appoint replacement bowler\n"
        f"• /appoint_batsman - Appoint replacement batsman\n"
        f"• /hosttournaments - View your assigned tournaments\n"
        f"• /hostplayers - View tournament players\n"
        f"• /hostmatches - View ongoing live matches\n"
        f"• /hostannounce - Send group announcement\n"
        f"• /setgroup - Bind tournament to current group\n\n"
        f"👑 <b>ADMIN COMMANDS:</b>\n"
        f"• /admin - Open Admin Dashboard\n"
        f"• /createtournament - Create tournament\n"
        f"• /startsolo - Start 120s solo countdown\n"
        f"• /cancelsolo - Cancel countdown\n"
        f"• /cancel - Cancel ongoing group tournament/match\n"
        f"• /players - View registered players\n"
        f"• /hosts - Manage authorized hosts\n"
        f"• /matches - View ongoing live matches\n"
        f"• /systemstats - Real-time system telemetry\n"
        f"• /delete - Reply to delete a bot message\n"
        f"• /start_bot - Enable bot\n"
        f"• /stop_bot - Pause bot\n\n"
        f"💡 <i>Any group can be an arena! Use /setgroup inside any group to play tournaments there.</i>"
    )
    await reply_command(message, text, parse_mode="HTML")

@router.message(Command("toss"))
async def cmd_toss(message: Message):
    """
    Interactive Coin Toss & Bat/Bowl choice (/toss [@opponent] or reply).
    In a group with an active Host Team Tournament, links toss result directly to /start_match.
    """
    now = time.time()
    stale = [k for k, v in _active_tosses.items() if now - v["created_at"] > 300]
    for k in stale:
        _active_tosses.pop(k, None)

    caller = message.from_user
    if not caller:
        return
    caller_name = resolve_player_name(caller)

    opp_id = None
    opp_name = None
    if message.reply_to_message and message.reply_to_message.from_user:
        opp = message.reply_to_message.from_user
        opp_id = opp.id
        opp_name = resolve_player_name(opp)
    else:
        raw_text = (message.text or "").lstrip()
        if raw_text.startswith("/"):
            cmd_parts = raw_text.split(maxsplit=1)
            arg_body = cmd_parts[1] if len(cmd_parts) > 1 else ""
        else:
            arg_body = raw_text
        mentions = re.findall(r"@([a-zA-Z0-9_]{3,32})", arg_body)
        if mentions:
            opp_name = mentions[0]
            users = await db.load("users")
            for uid, u in users.items():
                if u.get("username", "").lower() == opp_name.lower():
                    opp_id = int(uid)
                    break

    host_tid = None
    host_id = None
    caller_team = None
    opp_team = None
    team_a_name = "Team A"
    team_b_name = "Team B"

    if not opp_name and message.chat.type in ["group", "supergroup"]:
        from bot.services.host_tournament_service import HostTournamentService
        tournaments = await db.load("tournaments")
        for tid, t in reversed(list(tournaments.items())):
            if t.get("mode") == "host" and t.get("status") in ["registration", "active"] and t.get("group_chat_id") == message.chat.id:
                teams_data = await HostTournamentService.get_teams(tid)
                ta = teams_data.get("Team A", [])
                tb = teams_data.get("Team B", [])
                if ta and tb:
                    caps = teams_data.get("captains", {})
                    rep_a = caps.get("Team A") or ta[0]
                    rep_b = caps.get("Team B") or tb[0]
                    caller_id_override = rep_a["user_id"]
                    caller_name = rep_a["username"]
                    opp_id = rep_b["user_id"]
                    opp_name = rep_b["username"]
                    host_tid = tid
                    host_id = t.get("host_id")
                    caller_team = "Team A"
                    opp_team = "Team B"
                    team_a_name = HostTournamentService.get_team_name(teams_data, "Team A")
                    team_b_name = HostTournamentService.get_team_name(teams_data, "Team B")
                    caller = type("TossCaller", (), {"id": caller_id_override})()
                break

    toss_id = uuid.uuid4().hex[:6]
    _active_tosses[toss_id] = {
        "toss_id": toss_id,
        "caller_id": caller.id,
        "caller_name": caller_name,
        "opp_id": opp_id,
        "opp_name": opp_name,
        "winner_id": None,
        "winner_name": None,
        "tournament_id": host_tid,
        "host_id": host_id,
        "caller_team": caller_team,
        "opp_team": opp_team,
        "team_a_name": team_a_name,
        "team_b_name": team_b_name,
        "chat_id": message.chat.id,
        "created_at": now
    }

    caller_tag = format_user_tag(caller.id, caller_name)
    if host_tid and opp_name:
        opp_tag = format_user_tag(opp_id, opp_name)
        vs_line = f"⚔️ <b>{html.escape(str(team_a_name))}</b> ({caller_tag}) vs <b>{html.escape(str(team_b_name))}</b> ({opp_tag})\n\n"
    elif opp_name:
        vs_line = f"⚔️ <b>{html.escape(caller_name.lstrip('@'))}</b> vs <b>{html.escape(opp_name.lstrip('@'))}</b>\n\n"
    else:
        vs_line = ""

    keyboard = get_toss_call_keyboard(toss_id)
    await message.answer(
        f"🪙 <b>COIN TOSS!</b>\n\n"
        f"{vs_line}"
        f"{caller_tag}, call <b>Heads</b> or <b>Tails</b>:",
        reply_markup=keyboard,
        parse_mode="HTML"
    )

@router.callback_query(F.data.startswith("toss_call:"))
async def on_toss_call(callback: CallbackQuery):
    if not callback.from_user:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer("Invalid toss.", show_alert=True)
        return
    toss_id, call = parts[1], parts[2]
    toss = _active_tosses.get(toss_id)
    if not toss:
        await callback.answer("This toss has expired.", show_alert=True)
        return
    if "outcome" in toss:
        await callback.answer(f"Already landed on {toss['outcome'].upper()}!")
        return

    uid = callback.from_user.id
    if uid != toss["caller_id"] and uid != toss.get("host_id"):
        await callback.answer(f"Only @{toss['caller_name']} can call Heads or Tails!", show_alert=True)
        return

    outcome = random.choice(["heads", "tails"])
    caller_won = (call == outcome)

    if caller_won:
        toss["winner_id"] = toss["caller_id"]
        toss["winner_name"] = toss["caller_name"]
        toss["winner_team"] = toss.get("caller_team")
    elif toss["opp_name"]:
        toss["winner_id"] = toss["opp_id"]
        toss["winner_name"] = toss["opp_name"]
        toss["winner_team"] = toss.get("opp_team")
    else:
        toss["winner_id"] = toss["caller_id"]
        toss["winner_name"] = toss["caller_name"]
        toss["winner_team"] = toss.get("caller_team")
    toss["outcome"] = outcome

    await callback.answer(f"It's {outcome.upper()}!")

    if not caller_won and not toss["opp_name"]:
        _active_tosses.pop(toss_id, None)
        c_tag = format_user_tag(toss["caller_id"], toss["caller_name"])
        await callback.message.edit_text(
            f"🪙 <b>COIN TOSS RESULT</b>\n"
            f"{c_tag} called <b>{call.upper()}</b> • Landed on <b>{outcome.upper()}</b>\n"
            f"❌ {c_tag} lost the toss.",
            parse_mode="HTML"
        )
        return

    keyboard = get_toss_choice_keyboard(toss_id)
    winner_tag = format_user_tag(toss["winner_id"], toss["winner_name"]) if toss["winner_id"] else f"<b>{html.escape(toss['winner_name'].lstrip('@'))}</b>"
    c_clean = html.escape(toss["caller_name"].lstrip("@"))
    await callback.message.edit_text(
        f"🪙 <b>COIN TOSS RESULT</b>\n"
        f"<b>{c_clean}</b> called <b>{call.upper()}</b> • Landed on <b>{outcome.upper()}</b>\n\n"
        f"🎉 {winner_tag} won the toss — pick <b>Bat First</b> or <b>Bowl First</b>:",
        reply_markup=keyboard,
        parse_mode="HTML"
    )

@router.callback_query(F.data.startswith("toss_pick:"))
async def on_toss_pick(callback: CallbackQuery):
    if not callback.from_user:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer("Invalid choice.", show_alert=True)
        return
    toss_id, choice = parts[1], parts[2]
    toss = _active_tosses.get(toss_id)
    if not toss:
        await callback.answer("This toss has expired.", show_alert=True)
        return

    uid = callback.from_user.id
    uname = (callback.from_user.username or "").lower()
    is_winner = (
        (toss["winner_id"] and uid == toss["winner_id"])
        or (not toss["winner_id"] and uname == toss["winner_name"].lower())
        or (toss.get("host_id") and uid == toss.get("host_id"))
    )
    if not is_winner:
        await callback.answer(f"Only @{toss['winner_name']} can choose Bat or Bowl!", show_alert=True)
        return

    _active_tosses.pop(toss_id, None)
    action_str = "BAT FIRST 🏏" if choice == "bat" else "BOWL FIRST 🎯"
    await callback.answer(f"Elected to {choice} first!")

    if toss.get("tournament_id"):
        from bot.services.host_tournament_service import HostTournamentService
        from bot.handlers.host_handlers import upsert_host_roster_message
        winner_team = toss.get("winner_team") or "Team A"
        loser_team = "Team B" if winner_team == "Team A" else "Team A"
        batting_first = winner_team if choice == "bat" else loser_team
        bowling_first = loser_team if choice == "bat" else winner_team
        team_names = {"Team A": toss.get("team_a_name", "Team A"), "Team B": toss.get("team_b_name", "Team B")}
        toss_data = {
            "winner_team": winner_team,
            "winner_team_name": team_names[winner_team],
            "choice": choice,
            "batting_first": batting_first,
            "batting_first_name": team_names[batting_first],
            "bowling_first": bowling_first,
            "bowling_first_name": team_names[bowling_first],
        }
        tid = toss["tournament_id"]
        await HostTournamentService.set_toss_result(tid, toss_data)
        t = await db.get("tournaments", tid)
        if t and isinstance(t.get("roster_message_id"), int):
            teams_data = await HostTournamentService.get_teams(tid)
            await upsert_host_roster_message(t, teams_data, getattr(callback, "bot", None), toss["chat_id"])
        extra = (
            f"\n\n🏏 Batting 1st: <b>{html.escape(str(team_names[batting_first]))}</b>\n"
            f"🎯 Bowling 1st: <b>{html.escape(str(team_names[bowling_first]))}</b>\n"
            f"<i>Host can now run /start_match — batting order is locked!</i>"
        )
    elif toss["opp_name"]:
        other_name = toss["opp_name"] if toss["winner_name"] == toss["caller_name"] else toss["caller_name"]
        bat_first = html.escape((toss["winner_name"] if choice == "bat" else other_name).lstrip("@"))
        bowl_first = html.escape((other_name if choice == "bat" else toss["winner_name"]).lstrip("@"))
        extra = f"\n\n🏏 Bat 1st: <b>{bat_first}</b> • 🎯 Bowl 1st: <b>{bowl_first}</b>"
    else:
        extra = ""

    winner_tag = format_user_tag(toss["winner_id"], toss["winner_name"]) if toss["winner_id"] else f"<b>{html.escape(toss['winner_name'].lstrip('@'))}</b>"
    decision_text = (
        f"🪙 <b>TOSS DECISION</b>\n"
        f"🏆 {winner_tag} won the toss & elected to <b>{action_str}</b>{extra}"
    )
    await callback.message.edit_text(decision_text, parse_mode="HTML")

    try:
        from game_engine.scoreboard_image import ScoreboardImageGenerator
        from bot.services.media_service import MediaService
        loser_id = toss["opp_id"] if toss["winner_id"] == toss["caller_id"] else toss["caller_id"]
        loser_name = toss["opp_name"] if toss["winner_name"] == toss["caller_name"] else toss["caller_name"]
        w_av, l_av = await asyncio.gather(
            MediaService.get_user_avatar_bytes(getattr(callback, "bot", None), toss.get("winner_id") or 0),
            MediaService.get_user_avatar_bytes(getattr(callback, "bot", None), loser_id or 0),
        )
        toss_bytes = await asyncio.to_thread(
            ScoreboardImageGenerator.render_toss_card,
            toss["winner_name"],
            loser_name or "Opponent",
            toss.get("outcome", "heads"),
            choice,
            w_av,
            l_av,
        )
        bot_obj = getattr(callback, "bot", None)
        if bot_obj is not None:
            await MediaService.send_generated_image(bot_obj, toss["chat_id"], toss_bytes, "toss_result.jpg", decision_text)
    except Exception:
        pass

@router.message(Command("challenge_bot"))
async def cmd_challenge_bot(message: Message, bot: Bot):
    """
    Starts a 1v1 match against the pure-logic BotPsychologyEngine in either a group or private DM!
    """
    from game_engine.bot_ai import BotPsychologyEngine

    chat_id = message.chat.id
    user = message.from_user
    allowed, deny_msg, sys_s = await _check_launch_gate("bot_1v1", user.id, user.username or "")
    if not allowed:
        await reply_command(message, deny_msg)
        return
    username = resolve_player_name(user)

    is_group = message.chat.type in ["group", "supergroup"]
    if is_group:
        if not await MediaService.ensure_dm_open(bot, user.id):
            bot_uname = GameService._get_bot_username(bot).lstrip("@")
            await reply_command(
                message,
                f"❌ Please start me in DM first (https://t.me/{bot_uname}) so I can send your secret bowling turns!",
                parse_mode="HTML"
            )
            return

    if is_group and await has_active_group_session(chat_id):
        await reply_command(message, "⚠️ A tournament or match is already active in this group! Use /cancel first.")
        return

    if not is_group:
        for m in GameService.active_matches.values():
            if m.group_chat_id == chat_id and m.status == MatchStatus.IN_PROGRESS:
                await reply_command(message, "⚠️ You already have an active match in this chat!")
                return

    launch_key = ("bot", chat_id, user.id)
    if launch_key in _pending_launches:
        return
    _pending_launches.add(launch_key)
    try:
        # Optional overs argument (default 2 overs = 12 balls)
        args = (message.text or "").split()
        overs = 2
        if len(args) > 1 and args[1].isdigit():
            overs = max(1, min(10, int(args[1])))
        wickets_lim = int(sys_s.get("wickets_limit", settings.DEFAULT_WICKETS_LIMIT))

        match_id = f"bot1v1_{uuid.uuid4().hex[:6]}"
        # Randomize who bats first
        if random.choice([True, False]):
            p1_id, p1_name = user.id, username
            p2_id, p2_name = BotPsychologyEngine.BOT_USER_ID, BotPsychologyEngine.BOT_USERNAME
        else:
            p1_id, p1_name = BotPsychologyEngine.BOT_USER_ID, BotPsychologyEngine.BOT_USERNAME
            p2_id, p2_name = user.id, username

        await GameService.start_new_match(
            match_id=match_id,
            player1_id=p1_id,
            player1_username=p1_name,
            player2_id=p2_id,
            player2_username=p2_name,
            group_chat_id=chat_id,
            bot=bot,
            tournament_id=None,
            round_name=f"1v1 vs Bot ({overs} Ov)",
            max_balls=overs * 6,
            wickets=wickets_lim,
            mode="host",
            min_number=0,
            max_number=6,
        )
    finally:
        _pending_launches.discard(launch_key)

@router.message(Command("score"))
async def cmd_live_score(message: Message, bot: Bot):
    """
    Anyone in the group can view the current live scorecard image + summary on demand via /score.
    """
    await GameService.ensure_recovered()

    chat_id = message.chat.id
    target_match = None
    for m in GameService.active_matches.values():
        if m.group_chat_id == chat_id:
            target_match = m
            break

    if not target_match:
        await reply_command(message, "ℹ️ No live match is currently active in this chat.")
        return

    sb = ScoreboardFormatter.format_live_scoreboard(target_match)
    inn_obj = target_match.first_innings if target_match.current_innings == 1 else target_match.second_innings
    if inn_obj:
        try:
            from game_engine.scoreboard_image import ScoreboardImageGenerator
            bat_av = await MediaService.get_user_avatar_bytes(bot, inn_obj.batsman_id)
            img_bytes = await asyncio.to_thread(
                ScoreboardImageGenerator.render_over_card,
                target_match,
                inn_obj,
                f"LIVE SCORECARD • INN {inn_obj.innings_num}",
                {inn_obj.batsman_id: bat_av},
            )
            live_cap = ScoreboardFormatter.format_over_caption(target_match, inn_obj)
            await MediaService.send_generated_image(
                bot, chat_id, img_bytes, "live_scorecard.jpg", live_cap,
                reply_to_message_id=getattr(message, "message_id", None),
            )
            return
        except Exception as e:
            import logging
            logging.getLogger("player_handlers").warning(f"/score image error, falling back to text: {e}")
    await reply_command(message, sb, parse_mode="HTML")

@router.message(Command("about"))
async def cmd_about(message: Message):
    text = (
        f"ℹ️ <b>ABOUT JPL CRICKET BOT</b>\n"
        f"──────────\n"
        f"🏏 <b>Hand Cricket & Tournament Engine</b>\n"
        f"⚡ Private DM Bowling • Group Batting • Smart AI\n"
        f"🎬 Live MP4 Ball Clips & Generated Scorecards\n\n"
        f"👨‍💻 <b>Made by @prathamesh63</b>"
    )
    await reply_command(message, text, parse_mode="HTML")

@router.message(Command("rules"))
async def cmd_rules(message: Message):
    await reply_command(
        message,
        RULEBOOK_PAGES["basics"],
        reply_markup=get_rulebook_keyboard("basics"),
        parse_mode="HTML"
    )

@router.callback_query(F.data.startswith("rules:"))
async def on_rulebook_page(callback: CallbackQuery):
    page = callback.data.split(":", 1)[1]
    await callback.answer()
    text = RULEBOOK_PAGES.get(page, RULEBOOK_PAGES["basics"])
    await _show_or_edit(callback, text, reply_markup=get_rulebook_keyboard(page))

async def _resolve_stats_target_user_id(message: Message) -> int:
    """Resolves /profile or /stats target from replied user, @username/ID arg, or sender."""
    reply_user = getattr(getattr(message, "reply_to_message", None), "from_user", None)
    if reply_user and getattr(reply_user, "id", None):
        return reply_user.id
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1:
        query = parts[1].strip().lstrip("@").lower()
        if query.isdigit():
            return int(query)
        if query:
            users = await db.load("users")
            for uid_str, u in users.items():
                uname = (u.get("username") or "").lstrip("@").lower()
                dname = (u.get("display_name") or "").lower()
                if uname == query or dname == query:
                    return int(u.get("user_id", uid_str))
    return message.from_user.id

async def _build_profile_text(user_id: int) -> str:
    user = await db.get("users", str(user_id))
    if not user:
        return "ℹ️ Player is not registered yet (ask them to type /start)."
    stats = StatsService._ensure_stats_fields(await db.get("statistics", str(user_id), {}))
    reg_date = datetime.fromtimestamp(user.get("registered_at", time.time())).strftime("%Y-%m-%d")
    display_name = (user.get("username") or user.get("display_name") or f"Player {user_id}").lstrip("@")
    tag = format_user_tag(user_id, display_name)
    elo = int(stats.get("elo", 1000))
    _, tier_label = StatsService.get_elo_tier(elo)
    badge_keys = stats.get("badges", [])
    badge_line = " • ".join(StatsService.BADGE_LABELS.get(b, b) for b in badge_keys) or "None yet"
    return (
        f"👤 <b>PLAYER PROFILE</b>\n"
        f"──────────\n"
        f"🏏 Player: {tag}\n"
        f"🎖️ Rank: <b>{tier_label}</b> (<b>{elo}</b> ELO)\n"
        f"📅 Joined: {reg_date}\n"
        f"⚔️ Matches: <b>{stats.get('matches_played', 0)}</b> "
        f"(W: {stats.get('matches_won', 0)} | L: {stats.get('matches_lost', 0)})\n"
        f"🏏 Batting: <b>{stats.get('total_runs', 0)}</b> runs • SR <b>{stats.get('strike_rate', 0.0)}</b>\n"
        f"🎯 Bowling: <b>{stats.get('wickets_taken', 0)}</b> wkts • Econ <b>{stats.get('economy_rate', 0.0)}</b>\n"
        f"🏅 MOTM: <b>{stats.get('motm_awards', 0)}</b> | 🏆 Trophies: <b>{stats.get('tournament_victories', 0)}</b>\n"
        f"⚡ Streak: <b>{stats.get('current_streak', 0)}</b> | 🎯 Win Rate: <b>{stats.get('win_percentage', 0.0)}%</b>\n\n"
        f"🎖️ <b>Badges:</b> {badge_line}"
    )

async def _build_stats_text(user_id: int) -> str:
    raw = await db.get("statistics", str(user_id))
    if not raw:
        return "ℹ️ No statistics yet. Play a match to generate stats!"
    stats = StatsService._ensure_stats_fields(dict(raw))
    display_name = (stats.get("username") or f"Player {user_id}").lstrip("@")
    tag = format_user_tag(user_id, display_name)
    elo = int(stats.get("elo", 1000))
    plain_tier, _ = StatsService.get_elo_tier(elo)
    balls_bowled = stats.get("balls_bowled", 0)
    overs_bowled = f"{balls_bowled // 6}.{balls_bowled % 6}"
    badge_keys = stats.get("badges", [])
    badge_line = ", ".join(StatsService.BADGE_LABELS.get(b, b) for b in badge_keys) or "None yet"
    return (
        f"📊 <b>ALL-ROUNDER CAREER STATS</b>\n"
        f"──────────\n"
        f"🏏 Player: {tag}\n"
        f"<pre>"
        f"Rank    : {plain_tier} ({elo} ELO)\n"
        f"Matches : {stats['matches_played']} (W {stats['matches_won']} / L {stats['matches_lost']} / T {stats['matches_drawn']})\n"
        f"Win %   : {stats['win_percentage']}%  | Streak: {stats['highest_streak']}\n"
        f"Runs    : {stats['total_runs']} ({stats['balls_faced']}b) | HS: {stats['highest_score']}\n"
        f"Avg / SR: {stats['batting_average']} / {stats['strike_rate']}\n"
        f"4s / 6s : {stats['fours']} / {stats['sixes']} | 50s/100s: {stats['fifties']}/{stats['hundreds']}\n"
        f"Bowling : {stats['wickets_taken']}W in {overs_bowled} Ov | Econ: {stats['economy_rate']}\n"
        f"Awards  : MOTM {stats['motm_awards']} | Cups: {stats['tournament_victories']}"
        f"</pre>\n"
        f"🎖️ <b>Badges:</b> {badge_line}"
    )

@router.message(Command("profile"))
async def cmd_profile(message: Message):
    target_id = await _resolve_stats_target_user_id(message)
    text = await _build_profile_text(target_id)
    await reply_command(message, text, reply_markup=get_profile_keyboard("profile"), parse_mode="HTML")

@router.message(Command("stats"))
async def cmd_stats(message: Message):
    target_id = await _resolve_stats_target_user_id(message)
    text = await _build_stats_text(target_id)
    await reply_command(message, text, reply_markup=get_profile_keyboard("stats"), parse_mode="HTML")

@router.message(Command("card"))
async def cmd_card(message: Message, bot: Bot):
    """Generates and sends an IPL/FIFA-style Career Trading Card JPEG."""
    from game_engine.scoreboard_image import ScoreboardImageGenerator
    from bot.services.media_service import MediaService

    target_id = await _resolve_stats_target_user_id(message)
    user = await db.get("users", str(target_id))
    if not user:
        await reply_command(message, "ℹ️ Player is not registered yet (ask them to type /start).")
        return
    stats = StatsService._ensure_stats_fields(dict(await db.get("statistics", str(target_id), {})))
    display_name = (user.get("username") or user.get("display_name") or f"Player {target_id}").lstrip("@")
    av = await MediaService.get_user_avatar_bytes(bot, target_id)
    card_bytes = await asyncio.to_thread(
        ScoreboardImageGenerator.render_player_card,
        target_id,
        display_name,
        stats,
        av,
    )
    caption = f"🃏 <b>CAREER CARD • {format_user_tag(target_id, display_name)}</b>"
    await MediaService.send_generated_image(
        bot, message.chat.id, card_bytes, f"card_{target_id}.jpg", caption,
        reply_markup=get_profile_keyboard(),
        reply_to_message_id=getattr(message, "message_id", None),
    )

@router.message(Command("history"))
async def cmd_history(message: Message):
    stats_text = await _build_stats_text(message.from_user.id)
    text = f"ℹ️ <i>Previous match details are not stored — showing your career stats.</i>\n\n{stats_text}"
    await reply_command(message, text, reply_markup=get_profile_keyboard("stats"), parse_mode="HTML")

@router.message(Command("leaderboard"))
async def cmd_leaderboard(message: Message):
    await StatsService.refresh_leaderboards()
    lb = await db.load("leaderboard")
    wins_list = lb.get("global_wins", [])[:10]

    text = "🏆 <b>JPL CRICKET BOT • LEADERBOARD (WINS)</b>\n──────────\n"
    if not wins_list:
        text += "No match records yet. Be the first to win!"
    else:
        for idx, p in enumerate(wins_list, 1):
            tag = format_user_tag(p["user_id"], p["username"])
            text += f"{idx}. {tag} – {p['matches_won']} Wins ({p['total_runs']} Runs)\n"

    await reply_command(message, text, reply_markup=get_leaderboard_keyboard("wins"), parse_mode="HTML")

@router.callback_query(F.data.startswith("lb:"))
async def on_leaderboard_category(callback: CallbackQuery):
    cat = callback.data.split(":")[1]
    if cat not in {"wins", "runs", "high", "wickets", "sixes", "motm", "winpct", "streak", "elo"}:
        await callback.answer("Invalid category.")
        return
    await callback.answer()
    await StatsService.refresh_leaderboards(max_age=60.0)
    lb = await db.load("leaderboard")

    if cat == "wins":
        title = "🏆 LEADERBOARD • MOST WINS"
        items = lb.get("global_wins", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p['matches_won']} Wins\n"
    elif cat == "runs":
        title = "🏏 LEADERBOARD • TOTAL RUNS"
        items = lb.get("highest_runs", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p['total_runs']} Runs (SR {p.get('strike_rate', 0.0)})\n"
    elif cat == "high":
        title = "🌟 LEADERBOARD • HIGHEST SCORE"
        items = lb.get("highest_score", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p['highest_score']} Runs\n"
    elif cat == "wickets":
        title = "🎯 LEADERBOARD • MOST WICKETS"
        items = lb.get("most_wickets", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p.get('wickets_taken', 0)} Wkts (Econ {p.get('economy_rate', 0.0)})\n"
    elif cat == "sixes":
        title = "💥 LEADERBOARD • MOST SIXES"
        items = lb.get("most_sixes", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p.get('sixes', 0)} Sixes\n"
    elif cat == "motm":
        title = "🏅 LEADERBOARD • MOST MOTM AWARDS"
        items = lb.get("motm", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p.get('motm_awards', 0)} MOTMs\n"
    elif cat == "winpct":
        title = "🎯 LEADERBOARD • WIN % (Min 3)"
        items = lb.get("best_win_percentage", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p['win_percentage']}% ({p['matches_won']}/{p['matches_played']})\n"
    elif cat == "streak":
        title = "🔥 LEADERBOARD • WIN STREAK"
        items = lb.get("longest_streak", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p['longest_streak']} Streak\n"
    elif cat == "elo":
        title = "💎 LEADERBOARD • ELO RANKINGS"
        items = lb.get("elo_rank", [])[:10]
        line_fn = lambda p, i: f"{i}. {format_user_tag(p['user_id'], p['username'])} – {p.get('elo', 1000)} ELO ({StatsService.get_elo_tier(p.get('elo', 1000))[0]})\n"
    else:
        return

    text = f"<b>{title}</b>\n──────────\n"
    if not items:
        text += "No records available for this category yet."
    else:
        for idx, item in enumerate(items, 1):
            text += line_fn(item, idx)

    await _show_or_edit(callback, text, reply_markup=get_leaderboard_keyboard(cat))

@router.callback_query(F.data.startswith("lb_img:"))
async def on_leaderboard_image(callback: CallbackQuery, bot: Bot):
    from game_engine.scoreboard_image import ScoreboardImageGenerator
    from bot.services.media_service import MediaService

    cat = callback.data.split(":")[1]
    await StatsService.refresh_leaderboards(max_age=60.0)
    lb = await db.load("leaderboard")

    cat_map = {
        "wins": ("TOP WINS", lb.get("global_wins", []), lambda p: f"{p['matches_won']} Wins"),
        "runs": ("TOP RUNS", lb.get("highest_runs", []), lambda p: f"{p['total_runs']} Runs"),
        "high": ("HIGHEST SCORE", lb.get("highest_score", []), lambda p: f"{p.get('highest_score', 0)} Runs"),
        "wickets": ("MOST WICKETS", lb.get("most_wickets", []), lambda p: f"{p.get('wickets_taken', 0)} Wkts"),
        "sixes": ("MOST SIXES", lb.get("most_sixes", []), lambda p: f"{p.get('sixes', 0)} Sixes"),
        "motm": ("MOST MOTMs", lb.get("motm", []), lambda p: f"{p.get('motm_awards', 0)} MOTMs"),
        "winpct": ("BEST WIN %", lb.get("best_win_percentage", []), lambda p: f"{p.get('win_percentage', 0)}%"),
        "streak": ("LONGEST STREAK", lb.get("longest_streak", []), lambda p: f"{p.get('longest_streak', 0)} Streak"),
        "elo": ("TOP ELO RANK", lb.get("elo_rank", []), lambda p: f"{p.get('elo', 1000)} ELO"),
    }
    title, items, val_fn = cat_map.get(cat, cat_map["wins"])
    top_ids = [int(p.get("user_id") or 0) for p in items[:5] if int(p.get("user_id") or 0) > 0]
    raw_avatars = await asyncio.gather(
        *(MediaService.get_user_avatar_bytes(bot, uid) for uid in top_ids),
        return_exceptions=True,
    ) if top_ids else []
    avatars = {
        uid: (res if not isinstance(res, BaseException) else None)
        for uid, res in zip(top_ids, raw_avatars)
    }
    podium_bytes = await asyncio.to_thread(ScoreboardImageGenerator.render_leaderboard_podium, title, items, val_fn, avatars)
    await MediaService.send_generated_image(
        bot,
        callback.message.chat.id,
        podium_bytes,
        f"podium_{cat}.jpg",
        f"🏆 <b>JPL CRICKET • {title} PODIUM</b>",
    )
    await callback.answer()

@router.callback_query(F.data.startswith("hub:"))
async def on_hub_action(callback: CallbackQuery, bot: Bot):
    action = callback.data.split(":", 1)[1]
    user = callback.from_user
    username = resolve_player_name(user)
    chat = callback.message.chat
    is_group = chat.type in ["group", "supergroup"]

    if action == "main":
        await callback.answer()
        if is_group:
            text = (
                f"🏏 <b>JPL CRICKET BOT</b>\n──────────\n"
                f"Pick a mode below to start playing:"
            )
            await _show_or_edit(callback, text, reply_markup=get_group_start_keyboard())
        else:
            text = (
                f"🏏 <b>JPL CRICKET BOT</b>\n──────────\n"
                f"Welcome, <b>{html.escape(username)}</b>! Choose an option below:"
            )
            await _show_or_edit(callback, text, reply_markup=get_dm_start_keyboard())
        return

    if action == "profile":
        await callback.answer()
        await _show_or_edit(callback, await _build_profile_text(user.id), reply_markup=get_profile_keyboard("profile"))
        return

    if action == "stats":
        await callback.answer()
        await _show_or_edit(callback, await _build_stats_text(user.id), reply_markup=get_profile_keyboard("stats"))
        return

    if action == "history":
        await callback.answer("Match history is disabled — showing career stats.")
        stats_text = await _build_stats_text(user.id)
        await _show_or_edit(
            callback,
            f"ℹ️ <i>Previous match details are not stored — showing your career stats.</i>\n\n{stats_text}",
            reply_markup=get_profile_keyboard("stats"),
        )
        return

    if action == "card":
        await callback.answer("🃏 Generating card...")
        from game_engine.scoreboard_image import ScoreboardImageGenerator
        from bot.services.media_service import MediaService
        await StatsService.get_or_create_user(user.id, user.username, user.full_name or user.first_name or "")
        stats = StatsService._ensure_stats_fields(dict(await db.get("statistics", str(user.id), {})))
        av = await MediaService.get_user_avatar_bytes(bot, user.id)
        card_bytes = await asyncio.to_thread(ScoreboardImageGenerator.render_player_card, user.id, username, stats, av)
        caption = f"🃏 <b>CAREER CARD • {format_user_tag(user.id, username)}</b>"
        await MediaService.send_generated_image(bot, chat.id, card_bytes, f"card_{user.id}.jpg", caption, reply_markup=get_profile_keyboard("card"))
        return

    if action == "toss":
        await callback.answer("Launching Coin Toss!")
        fake_msg = type("TossProxy", (), {
            "from_user": user,
            "chat": chat,
            "text": "/toss",
            "reply_to_message": None,
            "answer": callback.message.answer,
        })()
        await cmd_toss(fake_msg)
        return

    if action == "about":
        await callback.answer()
        text = (
            f"ℹ️ <b>ABOUT JPL CRICKET BOT</b>\n──────────\n"
            f"🏏 <b>Hand Cricket & Tournament Engine</b>\n"
            f"⚡ Private DM Bowling • Group Batting • Smart AI\n"
            f"🎬 Live MP4 Ball Clips & Generated Scorecards\n\n"
            f"👨‍💻 <b>Made by @prathamesh63</b>"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Main Menu", callback_data="hub:main")]])
        await _show_or_edit(callback, text, reply_markup=kb)
        return

    if action == "help":
        await callback.answer()
        text = (
            f"📋 <b>JPL CRICKET BOT • COMMANDS</b>\n──────────\n"
            f"• /start – Main Menu\n"
            f"• /challenge_bot – 1v1 vs Smart Bot\n"
            f"• /score – Live Scorecard Image\n"
            f"• /rules – Interactive Rule Book\n"
            f"• /profile | /stats | /card\n"
            f"• /leaderboard | /tournaments\n"
            f"• /start_solo | /start_tournament"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Main Menu", callback_data="hub:main")]])
        await _show_or_edit(callback, text, reply_markup=kb)
        return

    if action == "tournaments":
        await callback.answer()
        tournaments = await db.load("tournaments")
        active = [t for t in tournaments.values() if isinstance(t, dict) and t.get("status") in ["registration", "countdown", "active"]]
        if not active:
            text = "🏆 <b>TOURNAMENTS</b>\n──────────\nNo active tournaments right now. Use /start_solo or /start_tournament in a group!"
        else:
            text = "🏆 <b>ACTIVE TOURNAMENTS</b>\n──────────\n"
            for t in active[:6]:
                text += (
                    f"• <b>{html.escape(str(t.get('name') or ''))}</b> "
                    f"({html.escape(str(t.get('mode', '')).upper())} • {html.escape(str(t.get('status', '')).upper())})\n"
                )
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Main Menu", callback_data="hub:main")]])
        await _show_or_edit(callback, text, reply_markup=kb)
        return

    if action == "challenge_bot":
        allowed, deny_msg, sys_s = await _check_launch_gate("bot_1v1", user.id, user.username or "")
        if not allowed:
            await callback.answer(deny_msg, show_alert=True)
            return
        launch_key = ("bot", chat.id, user.id)
        if launch_key in _pending_launches:
            await callback.answer()
            return
        if is_group:
            if not await MediaService.ensure_dm_open(bot, user.id):
                bot_uname = GameService._get_bot_username(bot).lstrip("@")
                await callback.answer(
                    f"❌ Open https://t.me/{bot_uname} and press /start first so I can DM your bowling turns!",
                    show_alert=True,
                )
                return
        if is_group and await has_active_group_session(chat.id):
            await callback.answer("⚠️ A game or tournament is already active in this group!", show_alert=True)
            return
        if not is_group:
            for m in GameService.active_matches.values():
                if m.group_chat_id == chat.id and m.status in (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK):
                    await callback.answer("⚠️ You already have an active match in this chat!", show_alert=True)
                    return
        from game_engine.bot_ai import BotPsychologyEngine
        _pending_launches.add(launch_key)
        try:
            match_id = f"bot_{uuid.uuid4().hex[:8]}"
            default_balls = int(sys_s.get("max_balls", settings.DEFAULT_MAX_BALLS))
            wickets_lim = int(sys_s.get("wickets_limit", settings.DEFAULT_WICKETS_LIMIT))
            await callback.answer("🤖 Starting 1v1 vs Smart Bot!")
            await GameService.start_new_match(
                match_id=match_id,
                player1_id=user.id,
                player1_username=username,
                player2_id=BotPsychologyEngine.BOT_USER_ID,
                player2_username=BotPsychologyEngine.BOT_USERNAME,
                group_chat_id=chat.id,
                bot=bot,
                max_balls=default_balls,
                wickets=wickets_lim,
                mode="host",
                min_number=0,
                max_number=6
            )
        finally:
            _pending_launches.discard(launch_key)
        return

    await callback.answer()

@router.message(Command("tournaments"))
async def cmd_tournaments(message: Message):
    tournaments = await db.load("tournaments")
    is_group = message.chat.type in ["group", "supergroup"]
    all_active = [t for t in tournaments.values() if t.get("status") in ["registration", "countdown", "active"]]

    if not all_active:
        await reply_command(message, "No active tournaments currently available. Create one with /createtournament!")
        return

    # In a group: prioritize tournaments specifically linked to this group, or unlinked ones
    if is_group:
        group_t = [t for t in all_active if t.get("group_chat_id") == message.chat.id]
        unlinked = [t for t in all_active if not t.get("group_chat_id")]
        active_list = group_t or unlinked or all_active
    else:
        active_list = all_active

    for t in active_list[:3]:
        parts = await TournamentService.get_tournament_participants(t["tournament_id"])
        mode_str = "Solo Automated" if t["mode"] == "solo" else "Host Controlled"
        arena_info = f"🏟️ Arena: Current Group\n" if t.get("group_chat_id") == message.chat.id else ""
        text = (
            f"🏆 <b>TOURNAMENT: {html.escape(str(t['name']))}</b>\n\n"
            f"📝 {html.escape(str(t.get('description', '')))}\n"
            f"⚙️ Mode: <b>{mode_str}</b>\n"
            f"⚡ Status: <b>{html.escape(str(t['status']).upper())}</b>\n"
            f"{arena_info}"
            f"👥 Registered: <b>{len(parts)} players</b>"
        )
        keyboard = get_tournament_register_keyboard(t["tournament_id"])
        await reply_command(message, text, reply_markup=keyboard, parse_mode="HTML")

@router.message(Command("mytournaments"))
async def cmd_my_tournaments(message: Message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    participants = await db.load("participants")
    my_tids = [p["tournament_id"] for p in participants if p["user_id"] == user_id]

    if not my_tids:
        await reply_command(message, "You have not joined any tournaments yet. Use /tournaments to explore!")
        return

    tournaments = await db.load("tournaments")
    text = "📋 <b>YOUR JOINED TOURNAMENTS</b>\n\n"
    for tid in set(my_tids):
        t = tournaments.get(tid)
        if t:
            text += (
                f"• <b>{html.escape(str(t['name']))}</b> "
                f"({html.escape(str(t['mode']).upper())}) - Status: {html.escape(str(t['status']).upper())}\n"
            )

    await reply_command(message, text, parse_mode="HTML")

# Tournament Registration Callbacks
@router.callback_query(F.data.startswith("treg:"))
async def on_tournament_register(callback: CallbackQuery, bot: Bot):
    tid = callback.data.split(":")[1]
    user = callback.from_user
    # Anti-PM Lockout Check: block registration until player has opened Bot DM (/start)
    if not await MediaService.ensure_dm_open(bot, user.id):
        bot_uname = GameService._get_bot_username(bot).lstrip("@")
        await callback.answer(
            f"❌ Open Bot DM & tap /start first (t.me/{bot_uname}) so you can receive secret bowling turns!",
            show_alert=True
        )
        return

    display_name = resolve_player_name(user)
    await StatsService.get_or_create_user(user.id, user.username, user.full_name or user.first_name or "")
    success, msg = await TournamentService.register_player(tid, user.id, display_name)
    await callback.answer(msg, show_alert=True)

    if success:
        t = await db.get("tournaments", tid)
        if t and t.get("mode") == "solo":
            await SoloTournamentService.refresh_countdown_message(tid, bot)
        target_chat_id = (t.get("group_chat_id") if t else None) or getattr(getattr(callback, "message", None), "chat", None)
        if hasattr(target_chat_id, "id"):
            target_chat_id = target_chat_id.id
        if target_chat_id and t:
            try:
                await bot.send_message(
                    chat_id=target_chat_id,
                    text=f"✅ {format_user_tag(user.id, display_name)} joined <b>{t['name']}</b>!",
                    parse_mode="HTML"
                )
            except Exception:
                pass

@router.callback_query(F.data.startswith("twid:"))
async def on_tournament_withdraw(callback: CallbackQuery, bot: Bot):
    tid = callback.data.split(":")[1]
    user = callback.from_user
    success, msg = await TournamentService.withdraw_player(tid, user.id)
    await callback.answer(msg, show_alert=True)

    if success:
        t = await db.get("tournaments", tid)
        if t and t.get("mode") == "solo":
            await SoloTournamentService.refresh_countdown_message(tid, bot)
        display_name = resolve_player_name(user)
        target_chat_id = (t.get("group_chat_id") if t else None) or getattr(getattr(callback, "message", None), "chat", None)
        if hasattr(target_chat_id, "id"):
            target_chat_id = target_chat_id.id
        if target_chat_id and t:
            try:
                await bot.send_message(
                    chat_id=target_chat_id,
                    text=f"🚪 {format_user_tag(user.id, display_name)} left <b>{t['name']}</b>.",
                    parse_mode="HTML"
                )
            except Exception:
                pass

@router.callback_query(F.data.startswith("tpart:"))
async def on_tournament_view_participants(callback: CallbackQuery):
    tid = callback.data.split(":")[1]
    parts = await TournamentService.get_tournament_participants(tid)
    if not parts:
        await callback.answer("No registered participants yet.", show_alert=True)
        return

    names = "\n".join([f"{idx}. {format_user_tag(p['user_id'], p['username'])}" for idx, p in enumerate(parts, 1)])
    await callback.message.reply(f"👥 <b>JOINED PLAYERS ({len(parts)}):</b>\n\n{names}", parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data.startswith("tforce:"))
async def on_tournament_force_start(callback: CallbackQuery, bot: Bot):
    tid = callback.data.split(":")[1]
    actor_username = resolve_player_name(callback.from_user)
    is_g_admin = False
    if callback.message and callback.message.chat.type in ["group", "supergroup"]:
        is_g_admin = await is_group_admin_or_super(bot, callback.message.chat.id, callback.from_user.id, actor_username)

    success, msg = await SoloTournamentService.force_start(
        tournament_id=tid,
        bot_instance=bot,
        actor_id=callback.from_user.id,
        actor_username=actor_username,
        is_group_admin=is_g_admin
    )
    await callback.answer(msg, show_alert=not success)
