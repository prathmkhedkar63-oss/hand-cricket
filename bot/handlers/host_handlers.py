import asyncio
import html
import time
import uuid
import re
from typing import Optional, Tuple, List
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from database.json_manager import db
from config.settings import settings
from bot.services.host_tournament_service import HostTournamentService
from bot.services.tournament_service import TournamentService
from bot.services.stats_service import StatsService, resolve_player_name, format_user_tag
from bot.services.game_service import GameService
from bot.services.media_service import MediaService, reply_command
from bot.keyboards.host_keyboards import get_host_dashboard_keyboard
from bot.middlewares.auth_middleware import is_admin_user
from game_engine.models import MatchStatus
from game_engine.scoreboard import ScoreboardFormatter

router = Router(name="host_handlers")

async def check_host_auth(user_id: int, tournament_id: str = None, username: str = None) -> bool:
    if await is_admin_user(user_id, username):
        return True
    return await HostTournamentService.is_host_authorized(user_id, tournament_id)

async def get_active_host_tournament(message: Message) -> Optional[dict]:
    """
    Finds the active host tournament for this group where user is host or admin.
    """
    if not message.from_user:
        return None
    tournaments = await db.load("tournaments")
    user_id = message.from_user.id
    is_admin = await is_admin_user(user_id, getattr(message.from_user, "username", None))

    # 1. Search for active tournament in this chat (most recent first)
    for tid, t in reversed(list(tournaments.items())):
        if t.get("mode") == "host" and t.get("status") in ["registration", "active"]:
            if t.get("group_chat_id") == message.chat.id:
                if is_admin or t.get("host_id") == user_id:
                    return t

    # 2. Fallback: most recent host tournament owned by user
    for tid, t in reversed(list(tournaments.items())):
        if t.get("mode") == "host" and t.get("status") in ["registration", "active"]:
            if is_admin or t.get("host_id") == user_id:
                return t
    return None

async def resolve_player(message: Message, arg_text: str = "") -> List[Tuple[int, str]]:
    """
    Resolves players from reply_to_message, @mentions, or numeric Telegram IDs.
    """
    resolved = []
    seen_ids = set()

    # 1. Reply to user
    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user
        u_name = resolve_player_name(target)
        await StatsService.get_or_create_user(target.id, target.username, target.full_name or target.first_name or "")
        resolved.append((target.id, u_name))
        seen_ids.add(target.id)

    users = await db.load("users")

    # 2. Text @mentions (strip leading /command(@BotName) so group bot mention is not parsed as a player)
    stripped_args = (arg_text or "").lstrip()
    if stripped_args.startswith("/"):
        cmd_parts = stripped_args.split(maxsplit=1)
        mention_text = cmd_parts[1] if len(cmd_parts) > 1 else ""
    else:
        mention_text = arg_text or ""

    mentions = re.findall(r"@([a-zA-Z0-9_]{3,32})", mention_text)
    for m in mentions:
        found_id = None
        for uid, u in users.items():
            if u.get("username", "").lower() == m.lower():
                found_id = int(uid)
                break
        if not found_id:
            found_id = abs(hash(m.lower())) % (10**9)
            await StatsService.get_or_create_user(found_id, m)
        if found_id not in seen_ids:
            resolved.append((found_id, m))
            seen_ids.add(found_id)

    # 3. Numeric Telegram IDs (tokens after the command)
    tokens = arg_text.split()[1:] if arg_text else []
    for tok in tokens:
        if tok.isdigit():
            uid = int(tok)
            if uid not in seen_ids:
                u = users.get(str(uid))
                uname = u.get("username") if u else f"Player {uid}"
                if not u:
                    await StatsService.get_or_create_user(uid, uname)
                resolved.append((uid, uname))
                seen_ids.add(uid)

    return resolved

def format_teams_roster_card(target_t: dict, teams_data: dict) -> str:
    team_a = teams_data.get("Team A", [])
    team_b = teams_data.get("Team B", [])
    captains = teams_data.get("captains", {})
    team_a_name = html.escape(HostTournamentService.get_team_name(teams_data, "Team A"))
    team_b_name = html.escape(HostTournamentService.get_team_name(teams_data, "Team B"))

    cap_a_rec = captains.get("Team A", {})
    cap_b_rec = captains.get("Team B", {})

    idx = 1
    a_lines = []
    for p in team_a:
        a_lines.append(f"{idx}. {format_user_tag(p.get('user_id', 0), p.get('username', 'Player'))}")
        idx += 1
    b_lines = []
    for p in team_b:
        b_lines.append(f"{idx}. {format_user_tag(p.get('user_id', 0), p.get('username', 'Player'))}")
        idx += 1

    team_a_lines = "\n".join(a_lines) if a_lines else "None yet"
    team_b_lines = "\n".join(b_lines) if b_lines else "None yet"
    overs = target_t.get("max_balls", 36) // 6
    host_id = target_t.get("host_id")
    host_raw = target_t.get("host_username") or "Unassigned"
    host_str = format_user_tag(host_id, host_raw) if host_id else f"<b>{host_raw.lstrip('@')}</b>"
    cap_a_str = f"👑 Captain: {format_user_tag(cap_a_rec.get('user_id', 0), cap_a_rec.get('username', ''))}\n" if cap_a_rec.get("username") else ""
    cap_b_str = f"👑 Captain: {format_user_tag(cap_b_rec.get('user_id', 0), cap_b_rec.get('username', ''))}\n" if cap_b_rec.get("username") else ""

    toss = teams_data.get("toss")
    toss_line = ""
    if isinstance(toss, dict) and toss.get("batting_first"):
        win_t = html.escape(str(toss.get("winner_team_name") or toss.get("winner_team") or ""))
        bat_t = html.escape(str(toss.get("batting_first_name") or toss.get("batting_first") or ""))
        choice = str(toss.get("choice") or "bat").upper()
        toss_line = f"🪙 Toss: <b>{win_t}</b> won &amp; chose <b>{choice}</b> (🏏 {bat_t} bats 1st)\n"

    return (
        f"📊 <b>JPL CRICKET BOT • {html.escape(target_t['name'])}</b>\n"
        f"⚙️ Overs: <b>{overs} Overs</b> ({target_t.get('max_balls', 36)} balls) | Wickets: 1\n"
        f"🛡️ Host: {host_str}\n"
        f"{toss_line}\n"
        f"🔴 <b>{team_a_name.upper()} ({len(team_a)}/11):</b>\n"
        f"{cap_a_str}"
        f"{team_a_lines}\n\n"
        f"🔵 <b>{team_b_name.upper()} ({len(team_b)}/11):</b>\n"
        f"{cap_b_str}"
        f"{team_b_lines}\n\n"
        f"<i>Use /start_match to begin, /toss for coin toss, or /swap to substitute!</i>"
    )


async def upsert_host_roster_message(
    target_t: dict,
    teams_data: dict,
    bot: Bot,
    chat_id: int,
    fallback_sender=None,
):
    """Updates the same single host roster message in-place (like Solo live roster)."""
    roster_card = format_teams_roster_card(target_t, teams_data)
    tid = target_t["tournament_id"]
    msg_id = target_t.get("roster_message_id")
    if isinstance(msg_id, int) and bot is not None:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=roster_card,
                parse_mode="HTML"
            )
            return
        except Exception as e:
            if "message is not modified" in str(e).lower():
                return

    sent = None
    if fallback_sender is not None:
        sent = await fallback_sender(roster_card, parse_mode="HTML")
    elif bot is not None:
        sent = await bot.send_message(chat_id=chat_id, text=roster_card, parse_mode="HTML")

    if sent and isinstance(getattr(sent, "message_id", None), int):
        target_t["roster_message_id"] = sent.message_id
        tournaments = await db.load("tournaments")
        if tid in tournaments:
            tournaments[tid]["roster_message_id"] = sent.message_id
            await db.save("tournaments", tournaments)


async def _upsert_host_roster_message(target_t: dict, teams_data: dict, message: Message):
    await upsert_host_roster_message(
        target_t,
        teams_data,
        getattr(message, "bot", None),
        message.chat.id,
        fallback_sender=message.answer,
    )

# --- CLAIM HOST CALLBACK ---
@router.callback_query(F.data.startswith("claim_host:"))
async def on_claim_host(callback: CallbackQuery):
    tid = callback.data.split(":")[1]
    tournaments = await db.load("tournaments")
    t = tournaments.get(tid)
    if not t:
        await callback.answer("Tournament not found.", show_alert=True)
        return

    user = callback.from_user
    username = resolve_player_name(user)

    # If host already claimed by someone else
    if t.get("host_id") and t.get("host_id") != user.id and not await is_admin_user(user.id, user.username):
        await callback.answer(f"Host already claimed by @{t.get('host_username', 'another user')}!", show_alert=True)
        return

    # Claim host role
    t["host_id"] = user.id
    t["host_username"] = username
    t["group_chat_id"] = callback.message.chat.id
    await db.save("tournaments", tournaments)

    # Register in hosts database
    await HostTournamentService.assign_host(user.id, username, [tid], assigned_by=user.id)

    announcement = (
        f"🛡️ <b>HOST CLAIMED!</b>\n\n"
        f"<b>{format_user_tag(user.id, username)}</b> is now the official Host of <b>{html.escape(t['name'])}</b>!\n\n"
        f"📋 <b>HOST COMMANDS:</b>\n"
        f"• /add_a - Add players to Team A (max 11)\n"
        f"• /add_b - Add players to Team B (max 11)\n"
        f"• /teamname_a &amp; /teamname_b - Custom team names\n"
        f"• /remove_a &amp; /remove_b - Remove players\n"
        f"• /swap - Substitute a player by roster number\n"
        f"• /cap_a &amp; /cap_b - Set Team Captains\n"
        f"• /overs - Set overs per innings\n"
        f"• /toss - Official Coin Toss (links to match!)\n"
        f"• /teams - View live teams roster\n"
        f"• /start_match - Launch match (shows all members)"
    )
    try:
        await callback.message.edit_text(announcement, parse_mode="HTML")
    except Exception:
        await callback.message.answer(announcement, parse_mode="HTML")

    teams_data = await HostTournamentService.get_teams(tid)
    await upsert_host_roster_message(
        t,
        teams_data,
        getattr(callback, "bot", None),
        callback.message.chat.id,
        fallback_sender=callback.message.answer,
    )

    await callback.answer("You are now the Host!", show_alert=False)

# --- CHAT COMMANDS: /add_a, /add_b, /remove_a, /remove_b, /swap, /cap_a, /cap_b, /overs, /teams, /start_match ---

async def _handle_team_modify(message: Message, team_name: str, action: str):
    t = await get_active_host_tournament(message)
    if not t:
        await reply_command(message, "⚠️ No active host tournament found in this group where you are the host.")
        return

    players = await resolve_player(message, message.text)
    if not players:
        cmd = "add" if action == "add" else "remove"
        suffix = "a" if team_name == "Team A" else "b"
        await reply_command(message, f"Reply to a player or pass players after /{cmd}_{suffix}.")
        return

    tid = t["tournament_id"]
    succeeded = []
    notes = []
    for uid, uname in players:
        ok, msg = await HostTournamentService.manage_teams(tid, team_name, action, uid, uname)
        if ok:
            if action == "add":
                await TournamentService.register_player(tid, uid, uname)
            succeeded.append(format_user_tag(uid, uname))
        else:
            notes.append(msg)

    teams_data = await HostTournamentService.get_teams(tid)
    await _upsert_host_roster_message(t, teams_data, message)

    icon = "🔴" if team_name == "Team A" else "🔵"
    t_label = html.escape(HostTournamentService.get_team_name(teams_data, team_name))
    verb = "joined" if action == "add" else "removed from"
    parts = []
    if succeeded:
        parts.append(f"{icon} {', '.join(succeeded)} {verb} <b>{t_label.upper()}</b>!")
    if notes:
        parts.append(f"⚠️ {' | '.join(notes)}")
    if parts:
        await reply_command(message, "\n".join(parts), parse_mode="HTML")

async def _handle_team_rename(message: Message, team_key: str):
    t = await get_active_host_tournament(message)
    if not t:
        await reply_command(message, "⚠️ No active host tournament found where you are the host.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        suffix = "a" if team_key == "Team A" else "b"
        await reply_command(message, f"Usage: <code>/teamname_{suffix} Team Name</code>", parse_mode="HTML")
        return
    tid = t["tournament_id"]
    ok, msg = await HostTournamentService.set_team_name(tid, team_key, parts[1])
    if not ok:
        await reply_command(message, f"⚠️ {msg}")
        return
    teams_data = await HostTournamentService.get_teams(tid)
    await _upsert_host_roster_message(t, teams_data, message)
    await reply_command(message, f"✏️ {msg}", parse_mode="HTML")

@router.message(Command("teamname_a"))
async def cmd_teamname_a(message: Message):
    await _handle_team_rename(message, "Team A")

@router.message(Command("teamname_b"))
async def cmd_teamname_b(message: Message):
    await _handle_team_rename(message, "Team B")

@router.message(Command("add_a"))
async def cmd_add_team_a(message: Message):
    await _handle_team_modify(message, "Team A", "add")

@router.message(Command("add_b"))
async def cmd_add_team_b(message: Message):
    await _handle_team_modify(message, "Team B", "add")

@router.message(Command("remove_a"))
async def cmd_remove_team_a(message: Message):
    await _handle_team_modify(message, "Team A", "remove")

@router.message(Command("remove_b"))
async def cmd_remove_team_b(message: Message):
    await _handle_team_modify(message, "Team B", "remove")

@router.message(Command("swap"))
async def cmd_swap_player(message: Message):
    """
    Substitutes a player by their roster number with a new player: /swap <number> <new_player>
    """
    t = await get_active_host_tournament(message)
    if not t:
        await reply_command(message, "⚠️ No active host tournament found where you are the host.")
        return

    args = (message.text or "").split()
    slot_num = None
    for tok in args[1:]:
        if tok.isdigit():
            slot_num = int(tok)
            break

    # Resolve new player (via mention or reply; exclude numeric slot token)
    rest_text = " ".join([tok for tok in args[1:] if not (tok.isdigit() and int(tok) == slot_num)])
    players = await resolve_player(message, f"/swap {rest_text}")

    if slot_num is None or not players:
        await reply_command(message, "Provide the roster number and the new player to swap in.")
        return

    new_uid, new_uname = players[0]
    tid = t["tournament_id"]
    ok, msg = await HostTournamentService.swap_player(tid, slot_num, new_uid, new_uname)
    if not ok:
        await reply_command(message, f"⚠️ {msg}")
        return

    await TournamentService.register_player(tid, new_uid, new_uname)
    teams_data = await HostTournamentService.get_teams(tid)
    await _upsert_host_roster_message(t, teams_data, message)
    await reply_command(message, f"🔄 {format_user_tag(new_uid, new_uname)} joined via swap! ({msg})", parse_mode="HTML")

@router.message(Command("cap_a"))
async def cmd_set_cap_a(message: Message):
    t = await get_active_host_tournament(message)
    if not t:
        await reply_command(message, "⚠️ No active host tournament found where you are the host.")
        return

    players = await resolve_player(message, message.text)
    if not players:
        await reply_command(message, "Reply to a player or specify the captain after /cap_a.")
        return

    uid, uname = players[0]
    ok, cap_msg = await HostTournamentService.set_captain(t["tournament_id"], "Team A", uid, uname)
    if not ok:
        await reply_command(message, f"⚠️ {cap_msg}")
        return
    if t.get("roster_message_id"):
        teams_data = await HostTournamentService.get_teams(t["tournament_id"])
        await _upsert_host_roster_message(t, teams_data, message)
    await reply_command(message, f"👑 <b>Captain for TEAM A:</b> {format_user_tag(uid, uname)}", parse_mode="HTML")

@router.message(Command("cap_b"))
async def cmd_set_cap_b(message: Message):
    t = await get_active_host_tournament(message)
    if not t:
        await reply_command(message, "⚠️ No active host tournament found where you are the host.")
        return

    players = await resolve_player(message, message.text)
    if not players:
        await reply_command(message, "Reply to a player or specify the captain after /cap_b.")
        return

    uid, uname = players[0]
    ok, cap_msg = await HostTournamentService.set_captain(t["tournament_id"], "Team B", uid, uname)
    if not ok:
        await reply_command(message, f"⚠️ {cap_msg}")
        return
    if t.get("roster_message_id"):
        teams_data = await HostTournamentService.get_teams(t["tournament_id"])
        await _upsert_host_roster_message(t, teams_data, message)
    await reply_command(message, f"👑 <b>Captain for TEAM B:</b> {format_user_tag(uid, uname)}", parse_mode="HTML")

@router.message(Command("overs"))
async def cmd_set_overs(message: Message):
    t = await get_active_host_tournament(message)
    if not t:
        await reply_command(message, "⚠️ No active host tournament found where you are the host.")
        return

    args = message.text.split()
    if len(args) < 2 or not args[1].isdigit():
        await reply_command(message, "Specify the number of overs (1-20) after /overs.")
        return

    overs = int(args[1])
    if overs < 1 or overs > 20:
        await reply_command(message, "⚠️ Overs must be between 1 and 20.")
        return

    tournaments = await db.load("tournaments")
    tid = t["tournament_id"]
    tournaments[tid]["max_balls"] = overs * 6
    await db.save("tournaments", tournaments)

    await reply_command(
        message,
        f"⚙️ <b>MATCH OVERS CONFIGURED!</b>\n\n"
        f"Overs per innings: <b>{overs} Overs</b> ({overs * 6} Balls)\n"
        f"Tournament: <b>{html.escape(str(t['name']))}</b>",
        parse_mode="HTML"
    )

@router.message(Command("teams"))
async def cmd_view_teams(message: Message, bot: Optional[Bot] = None):
    tournaments = await db.load("tournaments")
    target_t = None
    for tid, t in reversed(list(tournaments.items())):
        if t.get("mode") == "host" and t.get("status") in ["registration", "active"]:
            if t.get("group_chat_id") == message.chat.id:
                target_t = t
                break

    if not target_t:
        await reply_command(message, "No active host tournament currently open in this group. Start one with /start_tournament!")
        return

    teams_data = await HostTournamentService.get_teams(target_t["tournament_id"])
    text = format_teams_roster_card(target_t, teams_data)
    bot_obj = bot or getattr(message, "bot", None)
    if bot_obj is not None:
        try:
            from game_engine.scoreboard_image import ScoreboardImageGenerator
            squad_bytes = await asyncio.to_thread(
                ScoreboardImageGenerator.render_squads_card,
                target_t["name"],
                HostTournamentService.get_team_name(teams_data, "Team A"),
                HostTournamentService.get_team_name(teams_data, "Team B"),
                teams_data.get("Team A", []),
                teams_data.get("Team B", []),
                teams_data.get("captains", {}),
                target_t.get("max_balls", 36) // 6,
                teams_data.get("toss"),
            )
            await MediaService.send_generated_image(
                bot_obj, message.chat.id, squad_bytes, "squads.jpg", text,
                reply_to_message_id=getattr(message, "message_id", None),
            )
            return
        except Exception as e:
            import logging
            logging.getLogger("host_handlers").warning(f"/teams squads image fallback: {e}")
    await reply_command(message, text, parse_mode="HTML")

@router.message(Command("start_match"))
async def cmd_host_start_match(message: Message, bot: Bot):
    t = await get_active_host_tournament(message)
    if not t:
        await reply_command(message, "⚠️ No active host tournament found where you are the host.")
        return

    if not GameService.active_matches:
        await GameService.recover_active_matches()
    for m in GameService.active_matches.values():
        if m.group_chat_id == message.chat.id and m.status in (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK):
            await reply_command(message, "⚠️ A match is already active in this group! Finish it or use /cancel first.")
            return

    tid = t["tournament_id"]
    teams_data = await HostTournamentService.get_teams(tid)
    team_a = teams_data.get("Team A", [])
    team_b = teams_data.get("Team B", [])
    team_a_name = HostTournamentService.get_team_name(teams_data, "Team A")
    team_b_name = HostTournamentService.get_team_name(teams_data, "Team B")

    if not team_a or not team_b:
        await reply_command(message, "⚠️ Both Team A and Team B must have at least 1 player registered! Use /add_a and /add_b first.")
        return

    # Check if host passed specific players (e.g. /start_match @batsman @bowler)
    raw_text = (message.text or "").lstrip()
    if raw_text.startswith("/"):
        text_parts = raw_text.split(maxsplit=1)
        arg_body = text_parts[1] if len(text_parts) > 1 else ""
    else:
        arg_body = raw_text
    mentions = re.findall(r"@([a-zA-Z0-9_]{3,32})", arg_body)
    p1 = None
    p2 = None

    if len(mentions) >= 2:
        users = await db.load("users")
        for uid, u in users.items():
            if u.get("username", "").lower() == mentions[0].lower():
                p1 = {"user_id": int(uid), "username": u.get("username")}
            elif u.get("username", "").lower() == mentions[1].lower():
                p2 = {"user_id": int(uid), "username": u.get("username")}

    cap_a = teams_data.get("captains", {}).get("Team A")
    cap_b = teams_data.get("captains", {}).get("Team B")
    toss = teams_data.get("toss") or {}
    team_a_ids = {int(p["user_id"]) for p in team_a if p.get("user_id") is not None}
    team_b_ids = {int(p["user_id"]) for p in team_b if p.get("user_id") is not None}

    if p1 and int(p1["user_id"]) in team_b_ids and (not p2 or int(p2["user_id"]) in team_a_ids):
        team_b_bats_first = True
    elif p1 and int(p1["user_id"]) in team_a_ids:
        team_b_bats_first = False
    else:
        team_b_bats_first = (not p1 and not p2 and toss.get("batting_first") == "Team B")

    if team_b_bats_first:
        if not p1:
            p1 = cap_b if cap_b else team_b[0]
        if not p2:
            p2 = cap_a if cap_a else team_a[0]
        bat_team_name, bowl_team_name = team_b_name, team_a_name
        bat_members, bowl_members = team_b, team_a
    else:
        if not p1:
            p1 = cap_a if cap_a else team_a[0]
        if not p2:
            p2 = cap_b if cap_b else team_b[0]
        bat_team_name, bowl_team_name = team_a_name, team_b_name
        bat_members, bowl_members = team_a, team_b

    match_id = f"hm_{tid}_{uuid.uuid4().hex[:6]}"
    max_balls = t.get("max_balls", 36)

    await GameService.start_new_match(
        match_id=match_id,
        player1_id=p1["user_id"],
        player1_username=p1["username"],
        player2_id=p2["user_id"],
        player2_username=p2["username"],
        group_chat_id=message.chat.id,
        bot=bot,
        tournament_id=tid,
        round_name=f"{bat_team_name} vs {bowl_team_name}",
        max_balls=max_balls,
        wickets=1,
        team1_name=bat_team_name,
        team2_name=bowl_team_name,
        team1_members=bat_members,
        team2_members=bowl_members,
    )

    bat_roster_tags = ", ".join(format_user_tag(p["user_id"], p["username"]) for p in bat_members)
    bowl_roster_tags = ", ".join(format_user_tag(p["user_id"], p["username"]) for p in bowl_members)
    toss_note = (
        f"🪙 Toss: <b>{html.escape(str(toss.get('winner_team_name') or toss.get('winner_team')))}</b> "
        f"chose to <b>{str(toss.get('choice', 'bat')).upper()}</b>\n"
        if toss.get("batting_first")
        else ""
    )
    quick_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎯 Appoint Bowler", callback_data=f"appoint_menu:{match_id}:bowler"),
        InlineKeyboardButton(text="🏏 Appoint Batsman", callback_data=f"appoint_menu:{match_id}:batsman"),
    ]])

    await message.answer(
        f"🚀 <b>TEAM MATCH LAUNCHED!</b>\n\n"
        f"{toss_note}"
        f"🔴 <b>{html.escape(bat_team_name)}</b> ({len(bat_members)}): {bat_roster_tags}\n"
        f"   🏏 Batting 1st: {format_user_tag(p1['user_id'], p1['username'])}\n\n"
        f"🔵 <b>{html.escape(bowl_team_name)}</b> ({len(bowl_members)}): {bowl_roster_tags}\n"
        f"   🎯 Bowling 1st: {format_user_tag(p2['user_id'], p2['username'])}\n\n"
        f"⚙️ Overs: <b>{max_balls // 6} Overs</b>\n"
        f"<i>Use buttons below anytime to switch batsman/bowler with 1 tap!</i>",
        reply_markup=quick_kb,
        parse_mode="HTML"
    )

async def _can_appoint_in_match(user_id: int, username: str, target_match) -> bool:
    if await is_admin_user(user_id, username):
        return True
    if target_match.tournament_id:
        t = await db.get("tournaments", target_match.tournament_id, {})
        if t.get("host_id") == user_id:
            return True
        teams_data = await HostTournamentService.get_teams(target_match.tournament_id)
        for cap in teams_data.get("captains", {}).values():
            if cap and cap.get("user_id") == user_id:
                return True
    return False

async def _build_appoint_picker_keyboard(match, role: str) -> Optional[InlineKeyboardMarkup]:
    pool: List[dict] = []
    if role == "bowler":
        pool = list(match.team2_members if match.current_innings == 1 else match.team1_members)
    else:
        pool = list(match.team1_members if match.current_innings == 1 else match.team2_members)

    if not pool and match.tournament_id:
        teams_data = await HostTournamentService.get_teams(match.tournament_id)
        pool = list(teams_data.get("Team A", [])) + list(teams_data.get("Team B", []))

    if not pool:
        return None

    icon = "🎯" if role == "bowler" else "🏏"
    rows = []
    row = []
    for p in pool[:12]:
        uname = str(p.get("username") or f"Player {p.get('user_id')}").lstrip("@")[:18]
        row.append(InlineKeyboardButton(
            text=f"{icon} {uname}",
            callback_data=f"appoint_pick:{match.match_id}:{role}:{p['user_id']}"
        ))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def _apply_appointment(match, new_uid: int, new_uname: str, role: str, bot: Bot):
    current_inn = match.second_innings if match.current_innings == 2 else match.first_innings
    match.player_warnings[str(new_uid)] = 0
    if role == "bowler":
        match.current_bowler_id = new_uid
        match.current_bowler_username = new_uname
        match.pending_bowler_number = None
        match.pending_bowler_ball_id = None
        if current_inn:
            current_inn.bowler_id = new_uid
            current_inn.bowler_username = new_uname
    else:
        match.current_batsman_id = new_uid
        match.current_batsman_username = new_uname
        if current_inn:
            current_inn.batsman_id = new_uid
            current_inn.batsman_username = new_uname

    match.status = MatchStatus.IN_PROGRESS
    await GameService.save_match(match)

    if role == "bowler" or match.pending_bowler_number is None:
        await GameService.prompt_bowler(match, bot)
    else:
        await GameService.prompt_batsman_in_group(match, bot)

@router.message(Command("appoint_bowler"))
async def cmd_appoint_bowler(message: Message, bot: Bot):
    """
    Allows Host, Team Captain, or @prathamesh63 to appoint a new bowler in a host tournament match.
    """
    await _appoint_match_player(message, bot, role="bowler")

@router.message(Command("appoint_batsman"))
async def cmd_appoint_batsman(message: Message, bot: Bot):
    """
    Allows Host, Team Captain, or @prathamesh63 to appoint a new batsman in a host tournament match.
    """
    await _appoint_match_player(message, bot, role="batsman")

async def _appoint_match_player(message: Message, bot: Bot, role: str):
    if not message.from_user:
        return
    if not GameService.active_matches:
        await GameService.recover_active_matches()

    target_match = None
    for m in GameService.active_matches.values():
        if m.group_chat_id == message.chat.id:
            target_match = m
            break

    if not target_match:
        await reply_command(message, "⚠️ No active or paused match found in this group.")
        return

    user_id = message.from_user.id
    username = message.from_user.username or ""
    if not await _can_appoint_in_match(user_id, username, target_match):
        await reply_command(message, "🚫 Only the Tournament Host, a Team Captain, or a Bot Admin can appoint a new player!")
        return

    players = await resolve_player(message, message.text)
    if not players:
        picker_kb = await _build_appoint_picker_keyboard(target_match, role)
        if picker_kb:
            await reply_command(
                message,
                f"👇 <b>Tap a player to appoint as {role.upper()}:</b>",
                reply_markup=picker_kb,
                parse_mode="HTML"
            )
            return
        await reply_command(message, f"Usage: <code>/appoint_{role} @username</code> (or reply to user's message)", parse_mode="HTML")
        return

    new_uid, new_uname = players[0]
    await _apply_appointment(target_match, new_uid, new_uname, role, bot)
    await reply_command(
        message,
        f"✅ <b>NEW {role.upper()} APPOINTED!</b>\n\n"
        f"👤 {format_user_tag(new_uid, new_uname)} is now the active {role}.\n"
        f"▶️ Match resumed!",
        parse_mode="HTML"
    )

@router.callback_query(F.data.startswith("appoint_menu:"))
async def on_appoint_menu(callback: CallbackQuery):
    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer("Invalid request.", show_alert=True)
        return
    match_id, role = parts[1], parts[2]
    match = await GameService.get_match(match_id)
    if not match:
        await callback.answer("Match already ended.", show_alert=True)
        return
    if not await _can_appoint_in_match(callback.from_user.id, callback.from_user.username or "", match):
        await callback.answer("🚫 Only Host, Captains, or Bot Admins can appoint!", show_alert=True)
        return
    picker_kb = await _build_appoint_picker_keyboard(match, role)
    if not picker_kb:
        await callback.answer("No team roster found for picker; use /appoint_" + role, show_alert=True)
        return
    await callback.message.answer(
        f"👇 <b>Tap a player to appoint as {role.upper()}:</b>",
        reply_markup=picker_kb,
        parse_mode="HTML"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("appoint_pick:"))
async def on_appoint_pick(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    if len(parts) != 4 or not parts[3].isdigit():
        await callback.answer("Invalid selection.", show_alert=True)
        return
    match_id, role, new_uid = parts[1], parts[2], int(parts[3])
    match = await GameService.get_match(match_id)
    if not match:
        await callback.answer("Match already ended.", show_alert=True)
        return
    if not await _can_appoint_in_match(callback.from_user.id, callback.from_user.username or "", match):
        await callback.answer("🚫 Only Host, Captains, or Bot Admins can appoint!", show_alert=True)
        return

    new_uname = f"Player {new_uid}"
    for p in match.team1_members + match.team2_members:
        if int(p.get("user_id", 0)) == new_uid:
            new_uname = p.get("username") or new_uname
            break
    else:
        u = await db.get("users", str(new_uid))
        if u:
            new_uname = u.get("username") or new_uname

    await _apply_appointment(match, new_uid, new_uname, role, bot)
    await callback.answer(f"Appointed {new_uname} as {role}!")
    try:
        await callback.message.edit_text(
            f"✅ <b>NEW {role.upper()} APPOINTED!</b>\n\n"
            f"👤 {format_user_tag(new_uid, new_uname)} is now the active {role}.\n"
            f"▶️ Match resumed!",
            parse_mode="HTML"
        )
    except Exception:
        pass

# --- Standard host dashboard / admin management ---

async def _find_tournament_active_match(tid: Optional[str]):
    if not tid:
        return None
    if not GameService.active_matches:
        await GameService.recover_active_matches()
    for m in GameService.active_matches.values():
        if m.tournament_id == tid:
            return m
    return None

def _build_host_dashboard_text(user, t: Optional[dict], total_assigned: int) -> str:
    active_tid = t["tournament_id"] if t else ""
    t_name = t.get("name", "None Selected") if t else "None Selected"
    uname = getattr(user, "username", None) or user.id
    return (
        f"🛡️ <b>HOST CONTROL DASHBOARD</b>\n\n"
        f"👤 Host: @{html.escape(str(uname))}\n"
        f"🏆 Selected Tournament: <b>{html.escape(str(t_name))}</b> (ID: <code>{html.escape(str(active_tid or 'none'))}</code>)\n"
        f"📋 Total Assigned: {total_assigned}\n\n"
        f"Select an operation below to manage tournament proceedings:"
    )

@router.message(Command("host"))
async def cmd_host(message: Message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    username = getattr(message.from_user, "username", None)
    if not await check_host_auth(user_id, username=username):
        await reply_command(message, "🚫 You are not registered as an authorized tournament host.")
        return

    tournaments = await db.load("tournaments")
    assigned = []
    for tid, t in reversed(list(tournaments.items())):
        if await check_host_auth(user_id, tid, username=username):
            assigned.append(t)

    selected = assigned[0] if assigned else None
    active_tid = selected["tournament_id"] if selected else ""
    keyboard = get_host_dashboard_keyboard(active_tid)
    text = _build_host_dashboard_text(message.from_user, selected, len(assigned))
    await reply_command(message, text, reply_markup=keyboard, parse_mode="HTML")

@router.message(Command("hosttournaments"))
async def cmd_host_tournaments(message: Message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    username = getattr(message.from_user, "username", None)
    if not await check_host_auth(user_id, username=username):
        await reply_command(message, "🚫 Unauthorized.")
        return

    tournaments = await db.load("tournaments")
    text = "🏆 <b>YOUR ASSIGNED TOURNAMENTS</b>\n\n"
    found = 0
    for tid, t in reversed(list(tournaments.items())):
        if await check_host_auth(user_id, tid, username=username):
            found += 1
            t_name = html.escape(str(t.get("name", tid)))
            t_mode = html.escape(str(t.get("mode", "host")).upper())
            t_status = html.escape(str(t.get("status", "unknown")).upper())
            text += f"{found}. <b>{t_name}</b> ({t_mode})\n   ID: <code>{html.escape(str(tid))}</code> | Status: {t_status}\n\n"

    if not found:
        text += "No tournaments assigned to you yet."
    await reply_command(message, text, parse_mode="HTML")

@router.message(Command("hostplayers"))
async def cmd_host_players(message: Message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    username = getattr(message.from_user, "username", None)
    if not await check_host_auth(user_id, username=username):
        await reply_command(message, "🚫 Unauthorized.")
        return

    tournaments = await db.load("tournaments")
    args = (message.text or "").split()
    tid = args[1] if len(args) > 1 else None

    if not tid:
        for t_key, t in reversed(list(tournaments.items())):
            if (message.chat.type in ["group", "supergroup"] and t.get("group_chat_id") == message.chat.id) or await check_host_auth(user_id, t_key, username=username):
                tid = t_key
                break

    if not tid:
        await reply_command(message, "Usage: <code>/hostplayers &lt;tournament_id&gt;</code>", parse_mode="HTML")
        return

    if not await check_host_auth(user_id, tid, username=username):
        await reply_command(message, "🚫 You are not authorized to view players for this tournament.")
        return

    parts = await TournamentService.get_tournament_participants(tid)
    text = f"👥 <b>PLAYERS IN TOURNAMENT ({len(parts)}):</b>\n\n"
    if not parts:
        text += "No participants registered yet."
    else:
        for idx, p in enumerate(parts, 1):
            uname = html.escape(str(p.get("username") or p["user_id"]))
            text += f"{idx}. @{uname} (ID: <code>{p['user_id']}</code>)\n"
    await reply_command(message, text, parse_mode="HTML")

@router.message(Command("hostmatches"))
async def cmd_host_matches(message: Message):
    if not message.from_user:
        return
    user_id = message.from_user.id
    username = getattr(message.from_user, "username", None)
    if not await check_host_auth(user_id, username=username):
        await reply_command(message, "🚫 Unauthorized.")
        return

    matches = await db.load_all_matches()
    text = f"⚔️ <b>MATCHES OVERVIEW</b>\n\n"
    count = 0
    for mid, m in reversed(list(matches.items())):
        count += 1
        p1 = html.escape(str(m.get("player1_username") or "Player 1"))
        p2 = html.escape(str(m.get("player2_username") or "Player 2"))
        st = html.escape(str(m.get("status") or "unknown").upper())
        text += f"• <code>{html.escape(str(mid))}</code>: @{p1} vs @{p2} [{st}]\n"
        if count >= 10:
            break

    if count == 0:
        text += "No matches recorded yet."
    await reply_command(message, text, parse_mode="HTML")

@router.message(Command("hostannounce"))
async def cmd_host_announce(message: Message, bot: Bot):
    if not message.from_user:
        return
    user_id = message.from_user.id
    username = getattr(message.from_user, "username", None)
    if not await check_host_auth(user_id, username=username):
        await reply_command(message, "🚫 Unauthorized.")
        return

    args = (message.text or "").split(maxsplit=2)
    if len(args) < 3:
        await reply_command(message, "Usage: <code>/hostannounce &lt;tournament_id&gt; &lt;announcement text&gt;</code>", parse_mode="HTML")
        return

    tid = args[1]
    announcement = args[2]

    if not await check_host_auth(user_id, tid, username=username):
        await reply_command(message, "🚫 You are not authorized to manage this tournament.")
        return

    tournaments = await db.load("tournaments")
    t = tournaments.get(tid)
    if not t or not t.get("group_chat_id"):
        await reply_command(message, "Tournament or group not found.")
        return

    text = f"📢 <b>HOST ANNOUNCEMENT</b>\n\n🏆 <b>{html.escape(str(t.get('name', tid)))}</b>\n\n{html.escape(announcement)}"
    try:
        await bot.send_message(chat_id=t["group_chat_id"], text=text, parse_mode="HTML")
        await reply_command(message, "✅ Announcement broadcasted to tournament group successfully.")
    except Exception as e:
        await reply_command(message, f"Failed to send to group: {e}")

# HOST CALLBACK DISPATCHER
@router.callback_query(F.data.startswith("host:"))
async def on_host_callback(callback: CallbackQuery, bot: Bot):
    if not callback.from_user:
        return
    user_id = callback.from_user.id
    username = getattr(callback.from_user, "username", None)
    parts = callback.data.split(":")
    action = parts[1]
    tid = parts[2] if len(parts) > 2 and parts[2] != "none" else None

    if not await check_host_auth(user_id, tid, username=username):
        await callback.answer("🚫 You do not have host permission for this tournament.", show_alert=True)
        return

    tournaments = await db.load("tournaments")

    # Action 1: Create Tournament
    if action == "create_tourn":
        new_id = f"t_{uuid.uuid4().hex[:6]}"
        group_id = callback.message.chat.id if callback.message.chat.type in ["group", "supergroup"] else None
        created_t = await TournamentService.create_tournament(
            tournament_id=new_id,
            name=f"Host Championship #{new_id[-4:]}",
            description="Host-managed hand cricket tournament",
            mode="host",
            group_chat_id=group_id,
            creator_id=user_id,
            host_id=user_id
        )
        await HostTournamentService.assign_host(user_id, username or str(user_id), [new_id], assigned_by=user_id)
        tournaments[new_id] = created_t
        assigned_count = sum(1 for k in tournaments if await check_host_auth(user_id, k, username=username))
        await callback.answer(f"Created Host Tournament {new_id}!", show_alert=True)
        keyboard = get_host_dashboard_keyboard(new_id)
        try:
            await callback.message.edit_text(
                _build_host_dashboard_text(callback.from_user, created_t, assigned_count),
                reply_markup=keyboard,
                parse_mode="HTML",
            )
        except Exception:
            await callback.message.edit_reply_markup(reply_markup=keyboard)
        return

    # Action 1b: Select / Switch Tournament
    elif action == "select_tourn":
        buttons = []
        for k, t in reversed(list(tournaments.items())):
            if t.get("status") == "cancelled":
                continue
            if await check_host_auth(user_id, k, username=username):
                buttons.append([
                    InlineKeyboardButton(
                        text=f"🏆 {t.get('name', k)} ({str(t.get('status', '?')).upper()})",
                        callback_data=f"host:switch_tourn:{k}",
                    )
                ])
            if len(buttons) >= 10:
                break
        if not buttons:
            await callback.answer("No tournaments available to select.", show_alert=True)
            return
        await callback.message.reply(
            "📋 <b>SELECT A TOURNAMENT TO MANAGE:</b>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    elif action == "switch_tourn":
        if not tid or tid not in tournaments:
            await callback.answer("Tournament not found.", show_alert=True)
            return
        assigned_count = sum(1 for k in tournaments if await check_host_auth(user_id, k, username=username))
        keyboard = get_host_dashboard_keyboard(tid)
        await callback.message.reply(
            _build_host_dashboard_text(callback.from_user, tournaments[tid], assigned_count),
            reply_markup=keyboard,
            parse_mode="HTML",
        )
        await callback.answer(f"Selected {tournaments[tid].get('name', tid)}!")
        return

    # Action 2: View / Add / Remove Players
    elif action in ["add_player", "remove_player"]:
        if not tid:
            await callback.answer("No tournament selected.", show_alert=True)
            return
        verb = "add" if action == "add_player" else "remove"
        await callback.message.reply(
            f"ℹ️ To {verb} players in tournament <code>{html.escape(tid)}</code>, run these commands in your tournament group:\n"
            f"• <code>/{verb}_a @player</code>\n"
            f"• <code>/{verb}_b @player</code>",
            parse_mode="HTML",
        )
        await callback.answer()
        return

    elif action == "view_players":
        if not tid:
            await callback.answer("No tournament selected.", show_alert=True)
            return
        parts_list = await TournamentService.get_tournament_participants(tid)
        if not parts_list:
            await callback.answer("No participants registered.", show_alert=True)
            return
        text = f"👥 <b>PLAYERS ({len(parts_list)}):</b>\n" + "\n".join(
            [f"• @{html.escape(str(p.get('username') or p['user_id']))} (ID: {p['user_id']})" for p in parts_list]
        )
        await callback.message.reply(text, parse_mode="HTML")
        await callback.answer()
        return

    # Action 3: Team A / Team B management
    elif action in ["team_a", "team_b", "view_teams"]:
        if not tid:
            await callback.answer("No tournament selected.", show_alert=True)
            return
        teams = await HostTournamentService.get_teams(tid)
        t_a = teams.get("Team A", [])
        t_b = teams.get("Team B", [])
        name_a = html.escape(HostTournamentService.get_team_name(teams, "Team A"))
        name_b = html.escape(HostTournamentService.get_team_name(teams, "Team B"))
        text = (
            f"📊 <b>TEAM ROSTERS:</b>\n\n"
            f"🔴 <b>{name_a} ({len(t_a)}):</b>\n" + ("\n".join([f"• @{html.escape(str(p.get('username') or p['user_id']))}" for p in t_a]) or "None") + "\n\n"
            f"🔵 <b>{name_b} ({len(t_b)}):</b>\n" + ("\n".join([f"• @{html.escape(str(p.get('username') or p['user_id']))}" for p in t_b]) or "None")
        )
        if action in ["team_a", "team_b"]:
            suffix = "a" if action == "team_a" else "b"
            text += f"\n\n💡 Manage with <code>/add_{suffix}</code>, <code>/remove_{suffix}</code>, <code>/cap_{suffix}</code>, <code>/teamname_{suffix}</code>"
        await callback.message.reply(text, parse_mode="HTML")
        await callback.answer()
        return

    # Action 3b: Select Match / Batsman / Bowler / Start Tournament
    elif action == "select_match":
        if not tid:
            await callback.answer("No tournament selected.", show_alert=True)
            return
        teams = await HostTournamentService.get_teams(tid)
        t_a = teams.get("Team A", [])
        t_b = teams.get("Team B", [])
        await callback.message.reply(
            f"⚔️ <b>MATCH SETUP</b> (<code>{html.escape(tid)}</code>)\n"
            f"🔴 Team A: {len(t_a)} player(s) | 🔵 Team B: {len(t_b)} player(s)\n\n"
            f"Use <code>/start_match @batsman @bowler</code> in the group or click <b>Start Match</b>.",
            parse_mode="HTML",
        )
        await callback.answer()
        return

    elif action in ["select_bat", "select_bowl"]:
        if not tid:
            await callback.answer("No tournament selected.", show_alert=True)
            return
        target = await _find_tournament_active_match(tid)
        if not target:
            await callback.answer("No live match currently active in this tournament.", show_alert=True)
            return
        role = "batsman" if action == "select_bat" else "bowler"
        picker_kb = await _build_appoint_picker_keyboard(target, role)
        if not picker_kb:
            await callback.answer(f"No team roster found; use /appoint_{role} @player in group.", show_alert=True)
            return
        await callback.message.reply(
            f"👇 <b>Tap a player to appoint as {role.upper()}:</b>",
            reply_markup=picker_kb,
            parse_mode="HTML",
        )
        await callback.answer()
        return

    elif action == "start_tourn":
        if not tid or tid not in tournaments:
            await callback.answer("Tournament not found.", show_alert=True)
            return
        t_obj = tournaments[tid]
        if t_obj.get("status") not in ["registration", "countdown"]:
            await callback.answer(f"Tournament is already {t_obj.get('status')}.", show_alert=True)
            return
        t_obj["status"] = "active"
        t_obj["started_at"] = time.time()
        await db.save("tournaments", tournaments)
        await callback.answer("🚀 Tournament is now ACTIVE!", show_alert=True)
        return

    # Action 4: Start Match
    elif action == "start_match":
        if not tid:
            await callback.answer("No tournament selected.", show_alert=True)
            return
        t = tournaments.get(tid, {})
        group_id = callback.message.chat.id if callback.message.chat.type in ["group", "supergroup"] else t.get("group_chat_id")
        if not group_id:
            await callback.answer("⚠️ No playing group set. Run /setgroup <id> inside your playing group first!", show_alert=True)
            return

        if not GameService.active_matches:
            await GameService.recover_active_matches()
        for m in GameService.active_matches.values():
            if m.group_chat_id == group_id and m.status in (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK):
                await callback.answer("⚠️ A match is already active in this group!", show_alert=True)
                return

        teams_data = await HostTournamentService.get_teams(tid)
        team_a = teams_data.get("Team A", [])
        team_b = teams_data.get("Team B", [])
        if team_a and team_b:
            team_a_name = HostTournamentService.get_team_name(teams_data, "Team A")
            team_b_name = HostTournamentService.get_team_name(teams_data, "Team B")
            cap_a = teams_data.get("captains", {}).get("Team A")
            cap_b = teams_data.get("captains", {}).get("Team B")
            toss = teams_data.get("toss") or {}
            if toss.get("batting_first") == "Team B":
                p1 = cap_b if cap_b else team_b[0]
                p2 = cap_a if cap_a else team_a[0]
                bat_team_name, bowl_team_name = team_b_name, team_a_name
                bat_members, bowl_members = team_b, team_a
            else:
                p1 = cap_a if cap_a else team_a[0]
                p2 = cap_b if cap_b else team_b[0]
                bat_team_name, bowl_team_name = team_a_name, team_b_name
                bat_members, bowl_members = team_a, team_b
            round_name = f"{bat_team_name} vs {bowl_team_name}"
        else:
            parts_list = await TournamentService.get_tournament_participants(tid)
            if len(parts_list) < 2:
                await callback.answer("Need at least 2 registered players (or players in Team A & Team B).", show_alert=True)
                return
            p1 = parts_list[0]
            p2 = parts_list[1]
            bat_team_name, bowl_team_name = None, None
            bat_members, bowl_members = None, None
            round_name = "Host Match"

        match_id = f"hm_{tid}_{uuid.uuid4().hex[:6]}"
        await GameService.start_new_match(
            match_id=match_id,
            player1_id=p1["user_id"],
            player1_username=p1["username"],
            player2_id=p2["user_id"],
            player2_username=p2["username"],
            group_chat_id=group_id,
            bot=bot,
            tournament_id=tid,
            round_name=round_name,
            max_balls=t.get("max_balls", 36),
            wickets=1,
            team1_name=bat_team_name,
            team2_name=bowl_team_name,
            team1_members=bat_members,
            team2_members=bowl_members,
        )
        await callback.answer(f"Match started between @{p1['username']} and @{p2['username']}!", show_alert=True)
        return

    # Action 5: Pause / Resume / End / Reset Match
    elif action in ["pause_match", "resume_match", "end_match", "reset_match"]:
        target = await _find_tournament_active_match(tid)
        if not target:
            await callback.answer("No live match currently active in this tournament.", show_alert=True)
            return

        if action == "pause_match":
            target.status = MatchStatus.PAUSED
            GameService.cancel_turn_timer(target.match_id)
            await GameService.save_match(target)
            await callback.answer("Match paused.", show_alert=True)
        elif action == "resume_match":
            target.status = MatchStatus.IN_PROGRESS
            await GameService.save_match(target)
            if target.pending_bowler_number is None:
                await GameService.prompt_bowler(target, bot)
            else:
                await GameService.prompt_batsman_in_group(target, bot)
            await callback.answer("Match resumed.", show_alert=True)
        elif action in ["end_match", "reset_match"]:
            await GameService.cleanup_transients(target.match_id, bot)
            await GameService._delete_last_prompt(target.match_id, target.group_chat_id, bot)
            target.status = MatchStatus.ABANDONED if action == "reset_match" else MatchStatus.COMPLETED
            target.result_text = "Reset manually by tournament host." if action == "reset_match" else "Ended manually by tournament host."
            GameService.cleanup_match_cache(target.match_id)
            await GameService.flush_pending_balls()
            await GameService.save_match(target)
            msg_done = "Match reset! You can now start a fresh match." if action == "reset_match" else "Match ended."
            await callback.answer(msg_done, show_alert=True)
        return

    # Action 6: View Live Scoreboard
    elif action == "scoreboard":
        target = await _find_tournament_active_match(tid)
        if not target:
            await callback.answer("No ongoing match to display.", show_alert=True)
            return
        sb = ScoreboardFormatter.format_live_scoreboard(target)
        await callback.message.reply(sb, parse_mode="HTML")
        await callback.answer()
        return

    # Action 7: Match History / Winner / Next Round / Finish Tournament
    elif action == "history":
        if not tid:
            await callback.answer("No tournament selected.", show_alert=True)
            return
        matches = await db.load_all_matches()
        t_matches = [m for m in reversed(list(matches.values())) if m.get("tournament_id") == tid][:10]
        if not t_matches:
            await callback.answer("No matches recorded for this tournament yet.", show_alert=True)
            return
        lines = [f"📜 <b>MATCH HISTORY ({html.escape(tid)}):</b>\n"]
        for m in t_matches:
            p1 = html.escape(str(m.get("player1_username") or "Player 1"))
            p2 = html.escape(str(m.get("player2_username") or "Player 2"))
            st = html.escape(str(m.get("status") or "unknown").upper())
            lines.append(f"• <code>{html.escape(str(m.get('match_id')))}</code>: @{p1} vs @{p2} [{st}]")
        await callback.message.reply("\n".join(lines), parse_mode="HTML")
        await callback.answer()
        return

    elif action == "dec_winner":
        if not tid or tid not in tournaments:
            await callback.answer("Tournament not found.", show_alert=True)
            return
        matches = await db.load_all_matches()
        winner_m = None
        for m in reversed(list(matches.values())):
            if m.get("tournament_id") == tid and m.get("status") == MatchStatus.COMPLETED.value and m.get("winner_id"):
                winner_m = m
                break
        if not winner_m:
            await callback.answer("No completed match with a winner found yet in this tournament.", show_alert=True)
            return
        t_obj = tournaments[tid]
        t_obj["champion_id"] = winner_m["winner_id"]
        t_obj["champion_username"] = winner_m.get("winner_username")
        t_obj["status"] = "completed"
        t_obj["completed_at"] = time.time()
        await db.save("tournaments", tournaments)
        champ_name = html.escape(str(t_obj.get("champion_username") or t_obj["champion_id"]))
        await callback.message.reply(
            f"🏆 <b>CHAMPION DECLARED!</b>\n\n"
            f"Tournament: <b>{html.escape(str(t_obj.get('name', tid)))}</b>\n"
            f"Winner: <b>@{champ_name}</b>",
            parse_mode="HTML",
        )
        await callback.answer("Champion declared!", show_alert=True)
        return

    elif action == "next_round":
        if not tid or tid not in tournaments:
            await callback.answer("Tournament not found.", show_alert=True)
            return
        t_obj = tournaments[tid]
        next_num = int(t_obj.get("current_round") or 1) + 1
        t_obj["current_round"] = next_num
        t_obj["round_name"] = f"Round {next_num}"
        await db.save("tournaments", tournaments)
        await callback.answer(f"⏭️ Advanced to Round {next_num}!", show_alert=True)
        return

    elif action == "finish_tourn":
        if not tid or tid not in tournaments:
            await callback.answer("Tournament not found.", show_alert=True)
            return
        from bot.services.solo_tournament_service import SoloTournamentService
        t_obj = tournaments[tid]
        t_obj["status"] = "completed"
        t_obj["completed_at"] = time.time()
        t_obj["countdown_end_time"] = None
        task = SoloTournamentService._running_countdowns.pop(tid, None)
        if task and not task.done():
            task.cancel()
        SoloTournamentService._clear_tournament_state(tid)
        await db.save("tournaments", tournaments)
        await callback.answer("🏁 Tournament marked as finished!", show_alert=True)
        return

    await callback.answer("Host command processed.")
