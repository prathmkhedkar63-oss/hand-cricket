import asyncio
import html
import json
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple
from aiogram import Bot
from config.settings import settings
from database.json_manager import db
from bot.services.settings_service import (
    AdminSettingsService,
    SETTING_CATEGORIES,
    SETTING_SPECS,
)
from bot.services.stats_service import StatsService
from bot.services.system_metrics import collect_runtime_metrics
from bot.middlewares.auth_middleware import is_super_admin
from bot.keyboards.admin_keyboards import (
    get_admin_dashboard_keyboard,
    get_audit_keyboard,
    get_backup_menu_keyboard,
    get_broadcast_keyboard,
    get_hosts_admins_keyboard,
    get_match_detail_keyboard,
    get_matches_keyboard,
    get_player_detail_keyboard,
    get_players_keyboard,
    get_setting_editor_keyboard,
    get_settings_keyboard,
    get_tournament_detail_keyboard,
    get_tournaments_keyboard,
)
from game_engine.models import MatchStatus


def _page_slice(items: List[Any], page: int, page_size: int = 8) -> Tuple[List[Any], int, int]:
    total_pages = max(1, (len(items) + page_size - 1) // page_size)
    clamped = max(0, min(page, total_pages - 1))
    start = clamped * page_size
    return items[start : start + page_size], clamped, total_pages


class AdminPanelService:
    """View renderers and mutation actions for the Telegram /admin control center."""

    @classmethod
    async def render_dashboard(cls) -> Tuple[str, Any]:
        s = await AdminSettingsService.load_settings()
        users = await db.load("users")
        tournaments = await db.load("tournaments")
        matches = await db.load("active_matches")
        hosts = await db.load("hosts")
        snap = collect_runtime_metrics()
        ram_str = f"{snap['ram_mb']:.1f} MB" if snap.get("ram_mb") is not None else "N/A"
        power = "🟢 ON" if s.get("bot_enabled", True) else "🔴 STOPPED"
        maint = "🔧 ON" if s.get("maintenance_mode", False) else "Off"
        spam = "🛡️ ON" if s.get("antispam_enabled", True) else "OFF"
        groups = len(s.get("known_groups", []) or [])

        text = (
            f"👑 <b>SUPER ADMIN DASHBOARD</b>\n\n"
            f"📊 <b>System Overview:</b>\n"
            f"• Total Players: <b>{len(users)}</b> • Hosts: <b>{len(hosts)}</b> • Groups: <b>{groups}</b>\n"
            f"• Total Tournaments: <b>{len(tournaments)}</b> • Live Matches: <b>{len(matches)}</b>\n"
            f"• Power: <b>{power}</b> | Maintenance: <b>{maint}</b> | Anti-Spam: <b>{spam}</b>\n"
            f"• Rules: <b>{AdminSettingsService.format_value(SETTING_SPECS['max_balls'], s['max_balls'])}</b> • "
            f"<b>{s['wickets_limit']} Wkt</b> • <b>{s['turn_timeout_seconds']}s Turn</b> • RAM: <b>{ram_str}</b>\n\n"
            f"<b>Admin Commands:</b>\n"
            f"• <code>/settings</code> • <code>/set &lt;key&gt; &lt;value&gt;</code> - Configure all 22 bot settings\n"
            f"• <code>/createtournament [solo|host] [name]</code> - Create tournament here\n"
            f"• <code>/setgroup &lt;id&gt;</code> • <code>/startsolo</code> • <code>/cancelsolo</code>\n"
            f"• <code>/players</code> • <code>/hosts</code> • <code>/matches</code> • <code>/systemstats</code>\n"
            f"• <code>/messege_push</code> • <code>/delete</code> • <code>/start_bot</code> • <code>/stop_bot</code>"
        )
        return text, get_admin_dashboard_keyboard()

    @classmethod
    async def render_settings_tab(cls, category: str = "modes", confirm_reset: bool = False) -> Tuple[str, Any]:
        cat = category if category in SETTING_CATEGORIES else "modes"
        s = await AdminSettingsService.load_settings()
        title = SETTING_CATEGORIES[cat]
        lines = [f"⚙️ <b>BOT SETTINGS • {html.escape(title)}</b>\n"]
        for spec in AdminSettingsService.specs_for_category(cat):
            val_txt = AdminSettingsService.format_value(spec, s.get(spec.key, spec.default))
            owner_note = " <i>(Owner)</i>" if spec.owner_only else ""
            lines.append(
                f"• <b>{html.escape(spec.label)}</b>{owner_note}: <b>{html.escape(val_txt)}</b>\n"
                f"  <code>{spec.key}</code> — <i>{html.escape(spec.description)}</i>"
            )
        lines.append("\n💡 <i>Tap any button below to toggle/edit, or run <code>/set &lt;key&gt; &lt;val&gt;</code>.</i>")
        return "\n".join(lines), get_settings_keyboard(s, cat, confirm_reset=confirm_reset)

    @classmethod
    async def render_setting_editor(cls, key: str) -> Tuple[str, Any]:
        spec = SETTING_SPECS[key]
        s = await AdminSettingsService.load_settings()
        cur = s.get(key, spec.default)
        cur_txt = AdminSettingsService.format_value(spec, cur)
        range_txt = ""
        if spec.min_val is not None and spec.max_val is not None:
            min_s = int(spec.min_val) if spec.kind == "int" else f"{spec.min_val:g}"
            max_s = int(spec.max_val) if spec.kind == "int" else f"{spec.max_val:g}"
            extra = " (or 0 for unlimited)" if key == "max_balls" else ""
            range_txt = f"\n• Allowed Range: <b>{min_s}–{max_s}{html.escape(spec.unit)}</b>{extra}"
        text = (
            f"✏️ <b>EDIT SETTING: {html.escape(spec.label)}</b>\n\n"
            f"• Key: <code>{spec.key}</code>\n"
            f"• Current Value: <b>{html.escape(cur_txt)}</b>{range_txt}\n"
            f"• Info: <i>{html.escape(spec.description)}</i>\n\n"
            f"👇 <i>Pick a preset below or tap Type Custom Value:</i>"
        )
        return text, get_setting_editor_keyboard(spec, cur)

    @classmethod
    async def render_players_page(cls, page: int = 0) -> Tuple[str, Any]:
        users = await db.load("users")
        stats = await db.load("statistics")
        items = list(users.items()) if isinstance(users, dict) else []
        chunk, clamped, total_pages = _page_slice(items, page, page_size=8)
        lines = [f"👥 <b>REGISTERED PLAYERS ({len(items)})</b> • Page {clamped + 1}/{total_pages}\n"]
        if not chunk:
            lines.append("No players registered yet.")
        else:
            for idx, (uid_str, u) in enumerate(chunk, clamped * 8 + 1):
                st_rec = stats.get(uid_str, {}) if isinstance(stats, dict) else {}
                badge = "🚫 Ban" if u.get("is_banned") else "✅"
                uname = html.escape(str(u.get("username") or uid_str))
                lines.append(
                    f"{idx}. {badge} @{uname} (<code>{html.escape(str(uid_str))}</code>) — "
                    f"{st_rec.get('matches_won', 0)}W/{st_rec.get('matches_played', 0)}M"
                )
        lines.append("\n👇 <i>Tap a player to manage Ban, Host, Admin, or Stats:</i>")
        return "\n".join(lines), get_players_keyboard(chunk, clamped, total_pages)

    @classmethod
    async def render_player_detail(cls, uid_str: str, page: int = 0, confirm_reset: bool = False) -> Tuple[str, Any]:
        users = await db.load("users")
        u = users.get(uid_str, {}) if isinstance(users, dict) else {}
        if not u:
            return "❌ Player not found.", get_players_keyboard([], 0, 1)
        stats = await db.load("statistics")
        st_rec = stats.get(uid_str, {}) if isinstance(stats, dict) else {}
        hosts = await db.load("hosts")
        admins = await db.load("admins")

        uid_int = int(uid_str) if str(uid_str).lstrip("-").isdigit() else 0
        uname = str(u.get("username") or uid_str)
        is_banned = bool(u.get("is_banned", False))
        host_rec = hosts.get(uid_str, {}) if isinstance(hosts, dict) else {}
        is_host = bool(host_rec and host_rec.get("is_active", True))
        clean_lower = uname.lstrip("@").lower()
        admin_rec = admins.get(uid_str) or admins.get(f"uname:{clean_lower}") if isinstance(admins, dict) else None
        is_admin_flag = bool(
            is_super_admin(uid_int, uname)
            or (isinstance(admin_rec, dict) and admin_rec.get("is_active", True))
        )

        roles = []
        if is_super_admin(uid_int, uname):
            roles.append("👑 Owner")
        elif is_admin_flag:
            roles.append("👑 Bot Admin")
        if is_host:
            roles.append("🛡️ Host")
        role_str = " • ".join(roles) if roles else "👤 Player"

        text = (
            f"👤 <b>PLAYER PROFILE CONTROL</b>\n\n"
            f"• Username: <b>@{html.escape(uname.lstrip('@'))}</b>\n"
            f"• User ID: <code>{html.escape(uid_str)}</code>\n"
            f"• Roles: <b>{role_str}</b>\n"
            f"• Status: <b>{'🚫 BANNED' if is_banned else '✅ Active'}</b>\n"
            f"• Career: <b>{st_rec.get('matches_won', 0)}W / {st_rec.get('matches_played', 0)}M</b> • "
            f"Runs: <b>{st_rec.get('total_runs', 0)}</b> • Wkts: <b>{st_rec.get('total_wickets', 0)}</b>"
        )
        kb = get_player_detail_keyboard(uid_str, is_banned, is_host, is_admin_flag, page, confirm_reset=confirm_reset)
        return text, kb

    @classmethod
    async def render_hosts_admins(cls) -> Tuple[str, Any]:
        hosts = await db.load("hosts")
        admins = await db.load("admins")
        lines = [
            "🛡️ <b>HOSTS & BOT ADMINS MANAGER</b>\n",
            f"👑 <b>Bot Owner:</b> @{html.escape(settings.SUPER_ADMIN_USERNAME)} (<code>{settings.SUPER_ADMIN_ID}</code>)",
        ]
        admin_items = [(k, a) for k, a in (admins.items() if isinstance(admins, dict) else []) if isinstance(a, dict) and a.get("role") != "superadmin"]
        lines.append(f"\n👑 <b>Promoted Admins ({len(admin_items)}):</b>")
        if not admin_items:
            lines.append("• None")
        else:
            for k, a in admin_items[:10]:
                lines.append(f"• @{html.escape(str(a.get('username') or k))} (<code>{html.escape(str(k))}</code>)")

        host_items = list(hosts.items()) if isinstance(hosts, dict) else []
        lines.append(f"\n🛡️ <b>Authorized Hosts ({len(host_items)}):</b>")
        if not host_items:
            lines.append("• None")
        else:
            for k, h in host_items[:10]:
                st = "✅ Active" if h.get("is_active", True) else "🚫 Revoked"
                lines.append(f"• @{html.escape(str(h.get('username') or k))} (<code>{html.escape(str(k))}</code>) — {st}")

        return "\n".join(lines), get_hosts_admins_keyboard(hosts if isinstance(hosts, dict) else {}, admins if isinstance(admins, dict) else {})

    @classmethod
    async def render_tournaments_page(cls, page: int = 0) -> Tuple[str, Any]:
        tournaments = await db.load("tournaments")
        items = list(reversed(list(tournaments.items()))) if isinstance(tournaments, dict) else []
        chunk, clamped, total_pages = _page_slice(items, page, page_size=8)
        lines = [f"🏆 <b>TOURNAMENTS ({len(items)})</b> • Page {clamped + 1}/{total_pages}\n"]
        if not chunk:
            lines.append("No tournaments recorded yet.")
        else:
            for tid, t in chunk:
                t_name = html.escape(str(t.get("name") or tid))
                t_mode = html.escape(str(t.get("mode") or "host").upper())
                t_st = html.escape(str(t.get("status") or "unknown").upper())
                lines.append(f"• <b>{t_name}</b> (<code>{html.escape(str(tid))}</code>) [{t_mode} • {t_st}]")
        return "\n".join(lines), get_tournaments_keyboard(chunk, clamped, total_pages)

    @classmethod
    async def render_tournament_detail(cls, tid: str) -> Tuple[str, Any]:
        tournaments = await db.load("tournaments")
        t = tournaments.get(tid) if isinstance(tournaments, dict) else None
        if not t:
            return "❌ Tournament not found.", get_tournaments_keyboard([], 0, 1)
        participants = await db.load("participants")
        reg_count = sum(1 for p in participants if isinstance(p, dict) and p.get("tournament_id") == tid) if isinstance(participants, list) else 0
        mb = int(t.get("max_balls", 36) or 0)
        ov_str = "Unlimited" if mb == 0 else f"{mb // 6} Overs ({mb} balls)"
        text = (
            f"🏆 <b>TOURNAMENT DETAILS</b>\n\n"
            f"• Name: <b>{html.escape(str(t.get('name') or tid))}</b>\n"
            f"• ID: <code>{html.escape(tid)}</code>\n"
            f"• Mode: <b>{html.escape(str(t.get('mode') or '').upper())}</b> | Status: <b>{html.escape(str(t.get('status') or '').upper())}</b>\n"
            f"• Arena Group: <code>{t.get('group_chat_id') or 'Not bound'}</code>\n"
            f"• Registered: <b>{reg_count} players</b> | Limit: <b>{ov_str}</b>"
        )
        return text, get_tournament_detail_keyboard(tid, t)

    @classmethod
    async def render_matches_page(cls, page: int = 0) -> Tuple[str, Any]:
        matches = await db.load("active_matches")
        items = list(matches.items()) if isinstance(matches, dict) else []

        def _sort_key(pair: Tuple[str, Dict[str, Any]]) -> Tuple[int, float]:
            st = str(pair[1].get("status") or "").lower()
            prio = 0 if st == "in_progress" else (1 if st in {"paused", "innings_break"} else 2)
            return (prio, -float(pair[1].get("created_at") or 0.0))

        items.sort(key=_sort_key)
        chunk, clamped, total_pages = _page_slice(items, page, page_size=8)
        lines = [f"⚔️ <b>LIVE MATCHES ({len(items)})</b> • Page {clamped + 1}/{total_pages}\n"]
        if not chunk:
            lines.append("No live matches in progress.")
        else:
            for idx, (mid, m) in enumerate(chunk, clamped * 8 + 1):
                p1 = html.escape(str(m.get("player1_username") or "Player 1"))
                p2 = html.escape(str(m.get("player2_username") or "Player 2"))
                st = html.escape(str(m.get("status") or "unknown").upper())
                lines.append(f"{idx}. <code>{html.escape(str(mid))}</code>: @{p1} vs @{p2} [{st}]")
        return "\n".join(lines), get_matches_keyboard(chunk, clamped, total_pages)

    @classmethod
    async def render_match_detail(cls, mid: str) -> Tuple[str, Any]:
        matches = await db.load("active_matches")
        m = matches.get(mid) if isinstance(matches, dict) else None
        if not m:
            return "❌ Match not found.", get_matches_keyboard([], 0, 1)
        cur_inn_num = m.get("current_innings", 1)
        inn = (m.get("second_innings") if cur_inn_num == 2 else m.get("first_innings")) or {}
        score_str = f"{inn.get('runs', 0)}/{inn.get('wickets', 0)} ({inn.get('balls', 0)} balls)"
        text = (
            f"⚔️ <b>MATCH CONTROL</b>\n\n"
            f"• Match ID: <code>{html.escape(mid)}</code>\n"
            f"• Players: <b>@{html.escape(str(m.get('player1_username') or 'P1').lstrip('@'))}</b> vs "
            f"<b>@{html.escape(str(m.get('player2_username') or 'P2').lstrip('@'))}</b>\n"
            f"• Status: <b>{html.escape(str(m.get('status') or '').upper())}</b> | Innings: <b>{cur_inn_num}</b>\n"
            f"• Current Score: <b>{score_str}</b>\n"
            f"• Group: <code>{m.get('group_chat_id') or '-'}</code>"
        )
        if m.get("result_text"):
            text += f"\n• Result: <i>{html.escape(str(m['result_text']))}</i>"
        return text, get_match_detail_keyboard(mid, m)

    @classmethod
    async def render_broadcast_menu(cls) -> Tuple[str, Any]:
        users = await db.load("users")
        s = await db.load("settings")
        dm_count = sum(1 for u in users.values() if isinstance(u, dict) and not u.get("is_banned")) if isinstance(users, dict) else 0
        grp_count = len(s.get("known_groups", []) or []) if isinstance(s, dict) else 0
        text = (
            f"📢 <b>BROADCAST / MESSAGE PUSH</b>\n\n"
            f"• Reachable DMs: <b>{dm_count}</b>\n"
            f"• Known Groups: <b>{grp_count}</b>\n\n"
            f"👇 Choose an audience below to compose a broadcast, or reply to any media with <code>/messege_push</code>."
        )
        return text, get_broadcast_keyboard()

    @classmethod
    async def render_backup_menu(cls) -> Tuple[str, Any]:
        s = await AdminSettingsService.load_settings()
        storage = "Supabase PostgreSQL" if db.using_external_db else "Local Atomic JSON"
        groups = len(s.get("known_groups", []) or [])
        snap = collect_runtime_metrics()
        ram_str = f"{snap['ram_mb']:.1f} MB" if snap.get("ram_mb") is not None else "N/A"
        text = (
            f"💾 <b>DATABASE BACKUP & GROUPS</b>\n\n"
            f"• Storage Backend: <b>{storage}</b>\n"
            f"• DB Cached Tables: <b>{snap.get('db_cached_tables', 0)}</b> | RAM: <b>{ram_str}</b>\n"
            f"• Retained Backups Max: <b>{s.get('max_backup_copies', settings.MAX_BACKUP_COPIES)}</b>\n"
            f"• Known Groups Tracked: <b>{groups}</b>"
        )
        return text, get_backup_menu_keyboard()

    @classmethod
    async def render_groups_panel(cls) -> Tuple[str, Any]:
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

        s = await db.load("settings")
        groups = [g for g in (s.get("known_groups", []) if isinstance(s, dict) else []) if isinstance(g, int)]
        lines = [f"👥 <b>KNOWN GROUPS ({len(groups)})</b>\n"]
        if not groups:
            lines.append("No groups recorded yet.")
        else:
            for idx, gid in enumerate(groups[:25], 1):
                lines.append(f"{idx}. <code>{gid}</code>")
            if len(groups) > 25:
                lines.append(f"... and {len(groups) - 25} more.")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🧹 Verify & Prune Dead Groups", callback_data="admin:prune_groups")],
                [
                    InlineKeyboardButton(text="⬅️ Backup & Groups", callback_data="admin:backup_menu"),
                    InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash"),
                ],
            ]
        )
        return "\n".join(lines), kb

    @classmethod
    async def render_audit_page(cls, page: int = 0) -> Tuple[str, Any]:
        logs = await db.load("audit_logs")
        rev = list(reversed(logs)) if isinstance(logs, list) else []
        chunk, clamped, total_pages = _page_slice(rev, page, page_size=10)
        lines = [f"📜 <b>AUDIT LOGS ({len(rev)})</b> • Page {clamped + 1}/{total_pages}\n"]
        if not chunk:
            lines.append("No audit events logged yet.")
        else:
            for entry in chunk:
                act = html.escape(str(entry.get("action") or "event"))
                actor = html.escape(str(entry.get("actor") or entry.get("actor_id") or "system"))
                tgt = html.escape(str(entry.get("target") or "-"))
                lines.append(f"• <b>{act}</b> by @{actor} → <code>{tgt}</code>")
        return "\n".join(lines), get_audit_keyboard(clamped, total_pages)

    @classmethod
    async def resolve_user_query(cls, raw_query: str) -> Optional[Tuple[int, str]]:
        clean = (raw_query or "").strip().lstrip("@")
        if not clean:
            return None
        lower = clean.lower()
        users = await db.load("users")
        if isinstance(users, dict):
            if clean in users and isinstance(users[clean], dict):
                uid = int(clean) if clean.lstrip("-").isdigit() else 0
                return uid, str(users[clean].get("username") or clean)
            for uid_str, u in users.items():
                if isinstance(u, dict) and str(u.get("username") or "").lstrip("@").lower() == lower:
                    return int(uid_str), str(u.get("username") or clean)
        if clean.lstrip("-").isdigit():
            return int(clean), clean
        return None

    @classmethod
    async def toggle_player_ban(cls, uid_str: str, actor_id: int, actor_name: str) -> Tuple[bool, str]:
        users = await db.load("users")
        if not isinstance(users, dict) or uid_str not in users:
            return False, "Player not found."
        new_state = not bool(users[uid_str].get("is_banned", False))
        users[uid_str]["is_banned"] = new_state
        users[uid_str]["ban_reason"] = "Banned via /admin panel" if new_state else None
        await db.save("users", users)
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": "ban_player" if new_state else "unban_player",
            "target": uid_str,
            "timestamp": time.time(),
        })
        return True, "🚫 Player banned." if new_state else "✅ Player unbanned."

    @classmethod
    async def reset_player_stats(cls, uid_str: str, actor_id: int, actor_name: str) -> Tuple[bool, str]:
        uid_int = int(uid_str) if str(uid_str).lstrip("-").isdigit() else 0
        users = await db.load("users")
        user = users.get(uid_str, {}) if isinstance(users, dict) else {}
        stats = await db.load("statistics")
        if not isinstance(stats, dict):
            stats = {}
        stats[uid_str] = StatsService._create_empty_stats(uid_int, user.get("username", f"player_{uid_str}"), time.time())
        await db.save("statistics", stats)
        await StatsService.refresh_leaderboards()
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": "reset_player_stats",
            "target": uid_str,
            "timestamp": time.time(),
        })
        return True, "🔄 Player stats reset to zero."

    @classmethod
    async def toggle_host_role(cls, uid_str: str, actor_id: int, actor_name: str) -> Tuple[bool, str]:
        hosts = await db.load("hosts")
        if not isinstance(hosts, dict):
            hosts = {}
        existing = hosts.get(uid_str)
        if existing and existing.get("is_active", True):
            existing["is_active"] = False
            await db.save("hosts", hosts)
            action, msg = "revoke_host", "🛡️ Host rights revoked."
        else:
            users = await db.load("users")
            u = users.get(uid_str, {}) if isinstance(users, dict) else {}
            uname = str((existing or {}).get("username") or u.get("username") or uid_str).lstrip("@")
            uid_int = int(uid_str) if str(uid_str).lstrip("-").isdigit() else 0
            from bot.services.host_tournament_service import HostTournamentService
            await HostTournamentService.assign_host(uid_int, uname, assigned_tournaments=["*"], assigned_by=actor_id)
            return True, f"🛡️ @{uname} granted Host rights."
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": action,
            "target": uid_str,
            "timestamp": time.time(),
        })
        return True, msg

    @classmethod
    async def toggle_admin_role(cls, uid_str: str, actor_id: int, actor_name: str) -> Tuple[bool, str]:
        users = await db.load("users")
        u = users.get(uid_str, {}) if isinstance(users, dict) else {}
        uname = str(u.get("username") or uid_str).lstrip("@")
        uid_int = int(uid_str) if str(uid_str).lstrip("-").isdigit() else 0
        if is_super_admin(uid_int, uname):
            return False, "🚫 Cannot modify Bot Owner."
        admins = await db.load("admins")
        if not isinstance(admins, dict):
            admins = {}
        clean_lower = uname.lower()
        found_keys = [
            k for k, a in admins.items()
            if k == uid_str or k == f"uname:{clean_lower}" or (isinstance(a, dict) and str(a.get("username") or "").lstrip("@").lower() == clean_lower)
        ]
        if found_keys:
            for k in found_keys:
                admins.pop(k, None)
            await db.save("admins", admins)
            await db.append("audit_logs", {
                "actor_id": actor_id,
                "actor": actor_name,
                "action": "revoke_admin",
                "target": uname,
                "timestamp": time.time(),
            })
            return True, f"🚫 @{uname} admin rights revoked."
        admins[uid_str] = {
            "user_id": uid_int,
            "username": uname,
            "role": "admin",
            "is_active": True,
            "added_at": time.time(),
        }
        await db.save("admins", admins)
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": "grant_admin",
            "target": uname,
            "timestamp": time.time(),
        })
        return True, f"👑 @{uname} promoted to Bot Admin."

    @classmethod
    async def toggle_match_pause_resume(cls, mid: str, bot: Optional[Bot], actor_id: int, actor_name: str) -> Tuple[bool, str]:
        from bot.services.game_service import GameService

        match = await GameService.get_match(mid)
        if not match:
            return False, "Match not found."
        if match.status == MatchStatus.PAUSED:
            match.status = MatchStatus.IN_PROGRESS
            await GameService.save_match(match, flush_disk=True)
            if bot is not None:
                await GameService._ensure_turn_watchdog(match, bot)
            msg = "▶️ Match resumed."
            act = "resume_match"
        elif match.status == MatchStatus.IN_PROGRESS:
            GameService.cancel_turn_timer(mid)
            match.status = MatchStatus.PAUSED
            await GameService.save_match(match, flush_disk=True)
            msg = "⏸️ Match paused."
            act = "pause_match"
        else:
            return False, f"Cannot pause/resume match in status: {match.status.value}"
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": act,
            "target": mid,
            "timestamp": time.time(),
        })
        return True, msg

    @classmethod
    async def cancel_match_admin(cls, mid: str, bot: Optional[Bot], actor_id: int, actor_name: str) -> Tuple[bool, str]:
        from bot.services.game_service import GameService

        GameService.cancel_turn_timer(mid)
        if bot is not None:
            await GameService.cleanup_transients(mid, bot)
        match = await GameService.get_match(mid)
        if match:
            match.status = MatchStatus.ABANDONED
            match.result_text = f"Match cancelled by Admin @{actor_name}."
            await GameService.save_match(match, flush_disk=True)
            grp_id = match.group_chat_id
        else:
            active_matches = await db.load("active_matches")
            m_dict = active_matches.pop(mid, None) if isinstance(active_matches, dict) else None
            if not isinstance(m_dict, dict):
                return False, "Match not found."
            await db.save("active_matches", active_matches)
            grp_id = m_dict.get("group_chat_id")
        GameService.cleanup_match_cache(mid)
        if bot is not None and grp_id:
            try:
                await bot.send_message(chat_id=grp_id, text=f"🛑 Match <code>{html.escape(mid)}</code> was cancelled by Admin.", parse_mode="HTML")
            except Exception:
                pass
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": "cancel_match",
            "target": mid,
            "timestamp": time.time(),
        })
        return True, "🛑 Match cancelled."

    @classmethod
    async def override_match_winner(cls, mid: str, side: int, bot: Optional[Bot], actor_id: int, actor_name: str) -> Tuple[bool, str]:
        from bot.services.game_service import GameService

        GameService.cancel_turn_timer(mid)
        match = await GameService.get_match(mid)
        if not match:
            return False, "Match not found or already unloaded."
        win_id = match.player1_id if side == 1 else match.player2_id
        win_name = match.player1_username if side == 1 else match.player2_username
        match.status = MatchStatus.COMPLETED
        match.winner_id = win_id
        match.winner_username = win_name
        match.result_text = f"Admin override: Won by @{str(win_name).lstrip('@')}"
        await StatsService.update_match_stats(match)
        await GameService.save_match(match, flush_disk=True)
        if bot is not None and match.group_chat_id:
            try:
                await bot.send_message(
                    chat_id=match.group_chat_id,
                    text=f"🏅 <b>ADMIN OVERRIDE:</b> <b>@{html.escape(str(win_name).lstrip('@'))}</b> awarded victory!",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        if match.tournament_id and bot is not None:
            try:
                await GameService.handle_tournament_match_completion(match, bot)
            except Exception:
                pass
        GameService.cleanup_match_cache(mid)
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": "override_match_winner",
            "target": mid,
            "details": {"winner_id": win_id, "winner_username": win_name},
            "timestamp": time.time(),
        })
        return True, f"🏅 Winner set to @{str(win_name).lstrip('@')}."

    @classmethod
    async def archive_tournament(cls, tid: str, actor_id: int, actor_name: str) -> Tuple[bool, str]:
        from bot.services.solo_tournament_service import SoloTournamentService

        tournaments = await db.load("tournaments")
        if not isinstance(tournaments, dict) or tid not in tournaments:
            return False, "Tournament not found."
        tournaments[tid]["status"] = "archived"
        tournaments[tid]["countdown_end_time"] = None
        await db.save("tournaments", tournaments)
        task = SoloTournamentService._running_countdowns.pop(tid, None)
        if task and not task.done():
            task.cancel()
        SoloTournamentService._clear_tournament_state(tid)
        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": "archive_tournament",
            "target": tid,
            "timestamp": time.time(),
        })
        return True, "🗄️ Tournament archived."

    @classmethod
    async def deliver_broadcast(
        cls,
        bot: Bot,
        target: str = "all",
        push_text: str = "",
        from_chat_id: Optional[int] = None,
        copy_message_id: Optional[int] = None,
        actor_id: int = 0,
        actor_name: str = "admin",
        action_name: str = "messege_push",
    ) -> Tuple[int, int, int]:
        users = await db.load("users")
        tournaments = await db.load("tournaments")
        matches = await db.load("active_matches")
        sys_settings = await db.load("settings")

        dm_ids = set()
        if target in {"all", "dms"} and isinstance(users, dict):
            for uid, u in users.items():
                if isinstance(u, dict) and u.get("is_banned"):
                    continue
                if str(uid).lstrip("-").isdigit() and int(uid) > 0:
                    dm_ids.add(int(uid))

        group_ids = set()
        if target in {"all", "groups"}:
            for src in (tournaments, matches):
                if isinstance(src, dict):
                    for rec in src.values():
                        if isinstance(rec, dict):
                            gid = rec.get("group_chat_id")
                            if isinstance(gid, int) and gid < 0:
                                group_ids.add(gid)
            if isinstance(sys_settings, dict):
                for gid in sys_settings.get("known_groups", []):
                    if isinstance(gid, int) and gid < 0:
                        group_ids.add(gid)
            if isinstance(from_chat_id, int) and from_chat_id < 0 and target == "all":
                group_ids.add(from_chat_id)

        dm_sent = 0
        grp_sent = 0
        failed = 0
        dead_groups = set()
        safe_body = f"📢 <b>JPL CRICKET BOT</b>\n━━━━━━━━━━━━━━━━━━━━\n{push_text}"

        for chat_id in list(dm_ids) + list(group_ids):
            try:
                if copy_message_id and from_chat_id and not push_text:
                    await bot.copy_message(chat_id=chat_id, from_chat_id=from_chat_id, message_id=copy_message_id)
                else:
                    await bot.send_message(chat_id=chat_id, text=safe_body, parse_mode="HTML")
                if chat_id > 0:
                    dm_sent += 1
                else:
                    grp_sent += 1
            except Exception as e:
                failed += 1
                err = str(e).lower()
                if chat_id < 0 and ("forbidden" in err or "chat not found" in err or "kicked" in err):
                    dead_groups.add(chat_id)
            await asyncio.sleep(0.05)

        if dead_groups and isinstance(sys_settings, dict) and isinstance(sys_settings.get("known_groups"), list):
            sys_settings["known_groups"] = [g for g in sys_settings["known_groups"] if g not in dead_groups]
            await db.save("settings", sys_settings)

        await db.append("audit_logs", {
            "actor_id": actor_id,
            "actor": actor_name,
            "action": action_name,
            "target": f"target={target},dms={dm_sent},groups={grp_sent},failed={failed}",
            "timestamp": time.time(),
        })
        return dm_sent, grp_sent, failed

    @classmethod
    async def build_export_json_bytes(cls) -> Tuple[bytes, str]:
        tables: Dict[str, Any] = {}
        for table_name in db.DEFAULT_SCHEMAS:
            tables[table_name] = await db.load(table_name)
        bundle = {
            "exported_at": time.time(),
            "storage": "postgresql" if db.using_external_db else "json",
            "tables": tables,
        }
        payload = json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")
        fname = f"jpl_backup_{int(time.time())}.json"
        return payload, fname
