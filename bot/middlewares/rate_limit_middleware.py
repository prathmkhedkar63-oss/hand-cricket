import time
import weakref
from collections import deque
from typing import Callable, Dict, Any, Awaitable, Deque, Tuple
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, User, CallbackQuery, Message

class RateLimitMiddleware(BaseMiddleware):
    """
    Lightweight, memory-bounded anti-spam & flood protection middleware.
    - Keeps PvP group digits ultra-responsive (0.12s) while pacing DM copy-paste bursts (0.25s, 12/5s)
    - Enforces heavy command & heavy image/launch callback cooldowns (per-user & per-group)
    - Warns once on flood mute and drops subsequent muted packets silently
    """
    __slots__ = (
        "enabled",
        "limit_seconds",
        "_default_limit_seconds",
        "flood_count",
        "flood_window",
        "mute_seconds",
        "heavy_cmd_cooldown",
        "dm_digit_limit_seconds",
        "dm_digit_flood_count",
        "heavy_cb_cooldown",
        "group_heavy_cooldown",
        "user_last_action",
        "user_last_digit_action",
        "user_last_heavy_cmd",
        "group_last_heavy",
        "user_timestamps",
        "muted_until",
        "mute_notified",
    )
    _instances: "weakref.WeakSet[RateLimitMiddleware]" = weakref.WeakSet()

    _HEAVY_COMMANDS = {"/card", "/score", "/leaderboard", "/start_solo", "/start_tournament", "/challenge_bot"}
    _HEAVY_CB_PREFIXES = ("hub:card", "lb_img:", "hub:challenge_bot", "hub:toss", "menu:start_solo", "menu:start_tourn")
    _GROUP_BUCKET_COOLDOWNS: Dict[str, float] = {"score": 5.0, "lb": 4.0, "toss": 1.5}

    def __init__(
        self,
        limit_seconds: float = 0.4,
        flood_count: int = 8,
        flood_window: float = 5.0,
        mute_seconds: float = 10.0,
        heavy_cmd_cooldown: float = 2.0,
        dm_digit_limit_seconds: float = 0.25,
        dm_digit_flood_count: int = 12,
        heavy_cb_cooldown: float = 2.5,
        group_heavy_cooldown: float = 5.0,
    ):
        self.enabled = True
        self.limit_seconds = limit_seconds
        self._default_limit_seconds = float(limit_seconds)
        self.flood_count = flood_count
        self.flood_window = flood_window
        self.mute_seconds = mute_seconds
        self.heavy_cmd_cooldown = heavy_cmd_cooldown
        self.dm_digit_limit_seconds = dm_digit_limit_seconds
        self.dm_digit_flood_count = dm_digit_flood_count
        self.heavy_cb_cooldown = heavy_cb_cooldown
        self.group_heavy_cooldown = group_heavy_cooldown
        self.user_last_action: Dict[int, float] = {}
        self.user_last_digit_action: Dict[int, float] = {}
        self.user_last_heavy_cmd: Dict[int, float] = {}
        self.group_last_heavy: Dict[Tuple[int, str], float] = {}
        self.user_timestamps: Dict[int, Deque[float]] = {}
        self.muted_until: Dict[int, float] = {}
        self.mute_notified: Dict[int, float] = {}
        RateLimitMiddleware._instances.add(self)

    @classmethod
    def apply_runtime_settings(cls, sys_settings: Dict[str, Any]) -> None:
        """Applies live Admin anti-spam settings to all active middleware instances."""
        if not isinstance(sys_settings, dict):
            return
        enabled = bool(sys_settings.get("antispam_enabled", True))
        for inst in list(cls._instances):
            inst.enabled = enabled
            if "dm_digit_limit_seconds" in sys_settings:
                inst.dm_digit_limit_seconds = max(0.0, float(sys_settings["dm_digit_limit_seconds"]))
            if "dm_digit_flood_count" in sys_settings:
                inst.dm_digit_flood_count = max(4, int(sys_settings["dm_digit_flood_count"]))
            if "heavy_cmd_cooldown" in sys_settings:
                inst.heavy_cmd_cooldown = max(0.0, float(sys_settings["heavy_cmd_cooldown"]))
            if "rate_limit_seconds" in sys_settings and inst._default_limit_seconds > 0:
                inst.limit_seconds = max(0.0, float(sys_settings["rate_limit_seconds"]))

    @classmethod
    def prune_all(cls, now: float = None) -> None:
        ts = now if now is not None else time.time()
        for inst in list(cls._instances):
            inst._prune_stale(ts, force=True)

    def _prune_stale(self, now: float, force: bool = False):
        if force or len(self.user_last_action) > 80:
            cutoff = now - 45.0
            stale = [uid for uid, ts in self.user_last_action.items() if ts < cutoff]
            for uid in stale:
                self.user_last_action.pop(uid, None)
                self.user_last_digit_action.pop(uid, None)
                self.user_last_heavy_cmd.pop(uid, None)
                self.user_timestamps.pop(uid, None)
                if self.muted_until.get(uid, 0.0) <= now:
                    self.muted_until.pop(uid, None)
                    self.mute_notified.pop(uid, None)
            if self.group_last_heavy:
                g_cutoff = now - 30.0
                stale_g = [gk for gk, ts in self.group_last_heavy.items() if ts < g_cutoff]
                for gk in stale_g:
                    self.group_last_heavy.pop(gk, None)

    async def _send_mute_notice(self, event: TelegramObject, uid: int, mute_end: float, cb_msg: str, msg_text: str, alert: bool = False) -> None:
        if not alert and self.mute_notified.get(uid) == mute_end:
            return
        self.mute_notified[uid] = mute_end
        try:
            if isinstance(event, CallbackQuery):
                await event.answer(cb_msg, show_alert=alert)
            elif isinstance(event, Message):
                await event.reply(msg_text)
        except Exception:
            pass

    @classmethod
    def _resolve_group_bucket(cls, cmd_base: str, cb_data: str) -> str:
        if cmd_base == "/score":
            return "score"
        if cmd_base == "/leaderboard" or cb_data.startswith("lb_img:"):
            return "lb"
        if cmd_base == "/toss" or cb_data == "hub:toss":
            return "toss"
        return ""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        user: User = data.get("event_from_user")
        if user and self.enabled:
            is_callback = isinstance(event, CallbackQuery)
            cb_data = event.data if (is_callback and isinstance(getattr(event, "data", None), str)) else ""
            raw_text = event.text.strip() if (not is_callback and isinstance(event, Message) and isinstance(event.text, str)) else ""
            cmd_base = raw_text.split()[0].split("@", 1)[0].lower() if (not is_callback and raw_text.startswith("/")) else ""

            # Exempt live /health monitor commands & Stop buttons from all anti-spam/cooldown checks
            if cmd_base == "/health" or cb_data.startswith("health_stop:"):
                return await handler(event, data)

            chat = getattr(event, "chat", None) or getattr(getattr(event, "message", None), "chat", None)
            chat_id = getattr(chat, "id", None)
            chat_type = getattr(chat, "type", None)
            is_dm = (chat_type == "private")
            is_group = (chat_type in ("group", "supergroup")) or (isinstance(chat_id, int) and chat_id < 0)
            is_gameplay_num = raw_text in {"0", "1", "2", "3", "4", "5", "6"}

            # Casual group chat messages (non-command, non-digit chatter) never poison player cooldowns or mutes
            if is_group and raw_text and not cmd_base and not is_gameplay_num:
                return await handler(event, data)

            now = time.time()
            uid = user.id
            self._prune_stale(now)

            if is_callback:
                min_gap = 0.0
            elif is_gameplay_num:
                if is_dm and self.limit_seconds > 0 and self.dm_digit_limit_seconds > 0:
                    min_gap = self.dm_digit_limit_seconds
                elif is_group and self.limit_seconds > 0:
                    min_gap = min(self.limit_seconds, 0.08)
                else:
                    min_gap = min(self.limit_seconds, 0.12)
            elif cmd_base:
                # Never silently swallow /commands after earlier messages or digits (heavy commands use step 3 cooldown + reply)
                min_gap = 0.0
            else:
                min_gap = self.limit_seconds

            # 1. Check active flood mute (send notice at most once per mute window, then drop silently)
            mute_end = self.muted_until.get(uid, 0.0)
            if now < mute_end:
                await self._send_mute_notice(
                    event, uid, mute_end,
                    "⏳ Slow down! Too many requests.",
                    "⏳ Anti-spam active: please wait a few seconds.",
                )
                return

            # 2. Check short cooldown using dedicated digit bucket so digits & commands never block each other
            last_map = self.user_last_digit_action if is_gameplay_num else self.user_last_action
            last_time = last_map.get(uid, 0.0)
            if min_gap > 0 and (now - last_time) < min_gap:
                if is_callback:
                    try:
                        await event.answer("⏳ Please slow down!", show_alert=False)
                    except Exception:
                        pass
                return
            last_map[uid] = now
            if not is_gameplay_num:
                self.user_last_action[uid] = now
            elif uid not in self.user_last_action:
                self.user_last_action[uid] = now

            # 3. Cooldown on heavy image/DB commands AND heavy image/launch callbacks
            is_heavy_cmd = bool(cmd_base in self._HEAVY_COMMANDS and self.heavy_cmd_cooldown > 0)
            is_heavy_cb = bool(cb_data and cb_data.startswith(self._HEAVY_CB_PREFIXES) and self.heavy_cb_cooldown > 0 and self.heavy_cmd_cooldown > 0)
            if is_heavy_cmd or is_heavy_cb:
                cd = self.heavy_cmd_cooldown if is_heavy_cmd else self.heavy_cb_cooldown
                last_heavy = self.user_last_heavy_cmd.get(uid, 0.0)
                if (now - last_heavy) < cd:
                    try:
                        if is_callback:
                            await event.answer("⏳ Please wait a couple of seconds before repeating this action.", show_alert=False)
                        else:
                            await event.reply("⏳ Please wait a couple of seconds before using that command again.")
                    except Exception:
                        pass
                    return
                self.user_last_heavy_cmd[uid] = now

            # 3b. Group-wide throttle on shared media/toss actions (prevents 5 users tripping Telegram 429)
            if is_group and self.group_heavy_cooldown > 0 and self.heavy_cmd_cooldown > 0:
                g_bucket = self._resolve_group_bucket(cmd_base, cb_data)
                if g_bucket:
                    g_key = (chat_id, g_bucket)
                    g_cd = min(self.group_heavy_cooldown, self._GROUP_BUCKET_COOLDOWNS.get(g_bucket, self.group_heavy_cooldown))
                    if (now - self.group_last_heavy.get(g_key, 0.0)) < g_cd:
                        try:
                            if is_callback:
                                await event.answer("⏳ Please wait a few seconds before refreshing in this group.", show_alert=False)
                            else:
                                await event.reply("⏳ Shared command just ran in this group — please wait a few seconds.")
                        except Exception:
                            pass
                        return
                    self.group_last_heavy[g_key] = now

            # 4. Sliding-window flood detection (tighter for Bot-PM rapid digits; fast PvP groups allow 16/5s)
            if is_gameplay_num and is_dm:
                limit_count = max(4, self.dm_digit_flood_count)
            elif is_gameplay_num:
                limit_count = max(self.flood_count * 2, 16)
            else:
                limit_count = self.flood_count

            window = self.user_timestamps.setdefault(uid, deque(maxlen=limit_count + 1))
            window.append(now)
            if len(window) >= limit_count and (now - window[0]) < self.flood_window:
                mute_until_ts = now + self.mute_seconds
                self.muted_until[uid] = mute_until_ts
                window.clear()
                await self._send_mute_notice(
                    event, uid, mute_until_ts,
                    f"🚫 Spam detected! Cooldown for {int(self.mute_seconds)}s.",
                    f"🚫 Spam detected! Please wait {int(self.mute_seconds)} seconds before sending more requests.",
                    alert=True,
                )
                return

        return await handler(event, data)
