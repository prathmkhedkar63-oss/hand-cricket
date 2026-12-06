from collections import OrderedDict
import time
from typing import Callable, Dict, Any, Awaitable, Optional, Tuple
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, User, Message, CallbackQuery
from bot.services.stats_service import StatsService
from bot.services.media_service import reply_command
from config.settings import settings
from database.json_manager import db

def is_super_admin(user_id: int, username: Optional[str] = None) -> bool:
    """Checks if the user is the Bot Owner (Super Admin) via ID or SUPER_ADMIN_USERNAME."""
    if settings.SUPER_ADMIN_ID and user_id == settings.SUPER_ADMIN_ID:
        return True
    clean_uname = (username or "").lstrip("@").lower()
    super_uname = settings.SUPER_ADMIN_USERNAME.lstrip("@").lower()
    return bool(clean_uname and super_uname and clean_uname == super_uname)


async def is_admin_user(user_id: int, username: Optional[str] = None) -> bool:
    """
    Checks if the user is a Super Admin via numeric ID, configured username (@prathamesh63), or admins.json.
    """
    if user_id == settings.SUPER_ADMIN_ID:
        return True

    clean_uname = (username or "").lstrip("@").lower()
    if clean_uname and clean_uname == settings.SUPER_ADMIN_USERNAME.lstrip("@").lower():
        # Persist numeric ID in admins.json for permanent binding
        admins = await db.load("admins")
        if str(user_id) not in admins:
            admins[str(user_id)] = {
                "user_id": user_id,
                "username": clean_uname,
                "role": "superadmin",
                "is_active": True,
                "added_at": time.time()
            }
            await db.save("admins", admins)
        return True

    admins = await db.load("admins")
    admin_rec = admins.get(str(user_id))
    if admin_rec is not None:
        return bool(admin_rec.get("is_active", True))

    if clean_uname and f"uname:{clean_uname}" in admins:
        pending = admins.pop(f"uname:{clean_uname}")
        if pending.get("is_active", True):
            admins[str(user_id)] = {
                "user_id": user_id,
                "username": clean_uname,
                "role": pending.get("role", "admin"),
                "is_active": True,
                "added_at": pending.get("added_at", time.time())
            }
            await db.save("admins", admins)
            return True
    return False

class AuthMiddleware(BaseMiddleware):
    """
    Ensures every user interacting with the bot is registered in users.json,
    updates their username if changed, checks for banned status, and enforces
    admin-controlled bot start/stop state.
    """
    _known_groups: set = set()
    _groups_hydrated: bool = False
    _groups_db_id: int = 0
    _seen_users: "OrderedDict[int, Tuple[float, Tuple[str, str], bool]]" = OrderedDict()
    _seen_user_records: Dict[int, Dict[str, Any]] = {}  # Kept empty for external test compat
    _users_ver: Tuple[int, int] = (-1, -1)
    _settings_ver: Tuple[int, int] = (-1, -1)
    _bot_enabled_cached: bool = True
    MAX_SEEN_USERS: int = 160
    SEEN_USER_TTL: float = 900.0

    @classmethod
    def prune_expired(cls, now: Optional[float] = None) -> None:
        ts_now = now if now is not None else time.time()
        expired = [uid for uid, (ts, _, _) in cls._seen_users.items() if ts_now - ts > cls.SEEN_USER_TTL]
        for uid in expired:
            cls._seen_users.pop(uid, None)
            cls._seen_user_records.pop(uid, None)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        sys_settings = None
        ver_fn = getattr(db, "table_version", None)
        cache_map = getattr(db, "_cache", None)
        has_ver = callable(ver_fn) and isinstance(cache_map, dict)
        cur_db_id = id(db)

        # Auto-track group chat IDs in settings.known_groups (writes once per new group)
        msg_obj = event if isinstance(event, Message) else getattr(event, "message", None)
        cb_obj = event if isinstance(event, CallbackQuery) else getattr(event, "callback_query", None)
        chat = (
            getattr(event, "chat", None)
            or getattr(msg_obj, "chat", None)
            or getattr(getattr(cb_obj, "message", None), "chat", None)
        )
        chat_id = getattr(chat, "id", None)
        if chat and isinstance(chat_id, int) and chat_id < 0:
            if not AuthMiddleware._groups_hydrated or AuthMiddleware._groups_db_id != cur_db_id:
                sys_settings = await db.load("settings")
                AuthMiddleware._known_groups.clear()
                AuthMiddleware._known_groups.update(
                    g for g in sys_settings.get("known_groups", []) if isinstance(g, int) and g < 0
                )
                AuthMiddleware._groups_hydrated = True
                AuthMiddleware._groups_db_id = cur_db_id
            if chat.id not in AuthMiddleware._known_groups:
                AuthMiddleware._known_groups.add(chat.id)
                if sys_settings is None:
                    sys_settings = await db.load("settings")
                known = sys_settings.setdefault("known_groups", [])
                if chat.id not in known:
                    known.append(chat.id)
                    await db.save("settings", sys_settings)

        user: User = data.get("event_from_user")
        if user:
            full_or_first = getattr(user, "full_name", None)
            if not isinstance(full_or_first, str) or not full_or_first.strip():
                full_or_first = user.first_name if isinstance(getattr(user, "first_name", None), str) else ""
            now = time.time()
            seen_key = (user.username or "", full_or_first)
            cached_seen = AuthMiddleware._seen_users.get(user.id)
            u_ver_key = (cur_db_id, ver_fn("users")) if (has_ver and "users" in cache_map) else None
            user_info = None
            if cached_seen and (now - cached_seen[0]) < AuthMiddleware.SEEN_USER_TTL and cached_seen[1] == seen_key:
                if u_ver_key is not None and u_ver_key == AuthMiddleware._users_ver:
                    user_info = {
                        "user_id": user.id,
                        "username": user.username,
                        "first_name": full_or_first,
                        "is_banned": bool(cached_seen[2]),
                    }
                if user_info is None:
                    users_map = await db.load("users")
                    user_info = users_map.get(str(user.id))
                    if user_info is not None and has_ver and "users" in cache_map:
                        AuthMiddleware._users_ver = (cur_db_id, ver_fn("users"))
                        AuthMiddleware._seen_users[user.id] = (cached_seen[0], seen_key, bool(user_info.get("is_banned")))
                if user_info is not None:
                    AuthMiddleware._seen_users.move_to_end(user.id)

            if user_info is None:
                user_info = await StatsService.get_or_create_user(
                    user_id=user.id,
                    username=user.username,
                    first_name=full_or_first
                )
                AuthMiddleware._seen_users[user.id] = (now, seen_key, bool(user_info.get("is_banned")))
                if has_ver and "users" in cache_map:
                    AuthMiddleware._users_ver = (cur_db_id, ver_fn("users"))
                AuthMiddleware._seen_users.move_to_end(user.id)
                while len(AuthMiddleware._seen_users) > AuthMiddleware.MAX_SEEN_USERS:
                    AuthMiddleware._seen_users.popitem(last=False)
            if user_info.get("is_banned"):
                if isinstance(cb_obj, CallbackQuery):
                    await cb_obj.answer("🚫 Your account has been banned from this bot.", show_alert=True)
                elif isinstance(msg_obj, Message):
                    await reply_command(msg_obj, "🚫 Your account has been banned from this bot.")
                return

            if isinstance(msg_obj, Message):
                if getattr(chat, "type", None) == "private":
                    from bot.services.media_service import MediaService

                    MediaService.mark_dm_verified(data.get("bot"), user.id)
                raw_txt = getattr(msg_obj, "text", None)
                if isinstance(raw_txt, str):
                    stripped = raw_txt.strip()
                    if stripped.startswith("/"):
                        cmd_tok = stripped.split(maxsplit=1)[0].split("@", 1)[0].lower()
                        if cmd_tok != "/health":
                            from bot.handlers.admin_handlers import has_active_health_monitor, stop_health_monitor

                            if has_active_health_monitor(user.id):
                                await stop_health_monitor(user.id)

            # Enforce bot_enabled state (version-guarded RAM fast path; invalidates immediately on settings save)
            s_ver_key = (cur_db_id, ver_fn("settings")) if (has_ver and "settings" in cache_map) else None
            if sys_settings is not None:
                bot_enabled = bool(sys_settings.get("bot_enabled", True))
                if s_ver_key is None or s_ver_key != AuthMiddleware._settings_ver:
                    from bot.services.settings_service import AdminSettingsService
                    AdminSettingsService.apply_runtime(sys_settings)
                if s_ver_key is not None:
                    AuthMiddleware._settings_ver = s_ver_key
                    AuthMiddleware._bot_enabled_cached = bot_enabled
            elif s_ver_key is not None and s_ver_key == AuthMiddleware._settings_ver:
                bot_enabled = AuthMiddleware._bot_enabled_cached
            else:
                sys_settings = await db.load("settings")
                bot_enabled = bool(sys_settings.get("bot_enabled", True))
                from bot.services.settings_service import AdminSettingsService
                AdminSettingsService.apply_runtime(sys_settings)
                if has_ver and "settings" in cache_map:
                    AuthMiddleware._settings_ver = (cur_db_id, ver_fn("settings"))
                    AuthMiddleware._bot_enabled_cached = bot_enabled

            if not bot_enabled:
                if not is_super_admin(user.id, user.username):
                    if isinstance(cb_obj, CallbackQuery):
                        await cb_obj.answer("🛑 The bot is currently stopped by an administrator.", show_alert=True)
                    elif isinstance(msg_obj, Message):
                        is_dm = getattr(msg_obj.chat, "type", None) == "private"
                        is_cmd = bool(msg_obj.text and msg_obj.text.strip().startswith("/"))
                        if is_dm or is_cmd:
                            await reply_command(msg_obj, "🛑 The bot is currently stopped by an administrator.")
                    return

            data["user_info"] = user_info

        return await handler(event, data)
