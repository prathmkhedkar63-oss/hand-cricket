import time
import weakref
from collections import deque
from typing import Callable, Dict, Any, Awaitable, Deque
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, User, CallbackQuery, Message

class RateLimitMiddleware(BaseMiddleware):
    """
    Lightweight, memory-bounded anti-spam & flood protection middleware.
    - Enforces per-user cooldown (0.4s)
    - Detects rapid flooding (>8 actions in 5s) and applies a 10s temporary mute
    - Automatically prunes stale entries to keep RAM usage flat
    """
    _instances: "weakref.WeakSet[RateLimitMiddleware]" = weakref.WeakSet()

    _HEAVY_COMMANDS = {"/card", "/score", "/leaderboard", "/start_solo", "/start_tournament", "/challenge_bot"}

    def __init__(
        self,
        limit_seconds: float = 0.4,
        flood_count: int = 8,
        flood_window: float = 5.0,
        mute_seconds: float = 10.0,
        heavy_cmd_cooldown: float = 2.0,
    ):
        self.limit_seconds = limit_seconds
        self.flood_count = flood_count
        self.flood_window = flood_window
        self.mute_seconds = mute_seconds
        self.heavy_cmd_cooldown = heavy_cmd_cooldown
        self.user_last_action: Dict[int, float] = {}
        self.user_last_heavy_cmd: Dict[int, float] = {}
        self.user_timestamps: Dict[int, Deque[float]] = {}
        self.muted_until: Dict[int, float] = {}
        self.mute_notified: Dict[int, float] = {}
        RateLimitMiddleware._instances.add(self)

    @classmethod
    def prune_all(cls, now: float = None) -> None:
        ts = now if now is not None else time.time()
        for inst in list(cls._instances):
            inst._prune_stale(ts, force=True)

    def _prune_stale(self, now: float, force: bool = False):
        if force or len(self.user_last_action) > 80:
            cutoff = now - 60.0
            stale = [uid for uid, ts in self.user_last_action.items() if ts < cutoff]
            for uid in stale:
                self.user_last_action.pop(uid, None)
                self.user_last_heavy_cmd.pop(uid, None)
                self.user_timestamps.pop(uid, None)
                self.muted_until.pop(uid, None)
                self.mute_notified.pop(uid, None)

    async def _send_mute_notice(self, event: TelegramObject, uid: int, now: float, cb_msg: str, msg_text: str, alert: bool = False) -> None:
        try:
            if isinstance(event, CallbackQuery):
                await event.answer(cb_msg, show_alert=alert)
            elif isinstance(event, Message) and (alert or now - self.mute_notified.get(uid, 0.0) > self.mute_seconds):
                self.mute_notified[uid] = now
                await event.reply(msg_text)
        except Exception:
            pass

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        user: User = data.get("event_from_user")
        if user:
            now = time.time()
            uid = user.id
            self._prune_stale(now)

            is_callback = isinstance(event, CallbackQuery)
            raw_text = event.text.strip() if isinstance(event, Message) and isinstance(event.text, str) else ""
            is_gameplay_num = raw_text in {"0", "1", "2", "3", "4", "5", "6"}
            min_gap = 0.0 if is_callback else (min(self.limit_seconds, 0.12) if is_gameplay_num else self.limit_seconds)

            # 1. Check active flood mute across all messages, digits, and buttons
            mute_end = self.muted_until.get(uid, 0.0)
            if now < mute_end:
                await self._send_mute_notice(
                    event, uid, now,
                    "⏳ Slow down! Too many requests.",
                    "⏳ Anti-spam active: please wait a few seconds.",
                )
                return

            # 2. Check short cooldown (skip cleanly when min_gap <= 0 so buttons never false-trigger)
            last_time = self.user_last_action.get(uid, 0.0)
            if min_gap > 0 and (now - last_time) < min_gap:
                if is_callback:
                    try:
                        await event.answer("⏳ Please slow down!", show_alert=False)
                    except Exception:
                        pass
                return
            self.user_last_action[uid] = now

            # 3. Cooldown on heavy image/DB commands (/card, /score, /leaderboard, /start_solo, etc.)
            if not is_callback and raw_text.startswith("/"):
                cmd_base = raw_text.split()[0].split("@", 1)[0].lower()
                if cmd_base in self._HEAVY_COMMANDS and self.heavy_cmd_cooldown > 0:
                    last_heavy = self.user_last_heavy_cmd.get(uid, 0.0)
                    if (now - last_heavy) < self.heavy_cmd_cooldown:
                        try:
                            await event.reply("⏳ Please wait a couple of seconds before using that command again.")
                        except Exception:
                            pass
                        return
                    self.user_last_heavy_cmd[uid] = now

            # 4. Sliding-window flood detection (digits allow fast play up to 16 in 5s; others use flood_count)
            limit_count = max(self.flood_count * 2, 16) if is_gameplay_num else self.flood_count
            window = self.user_timestamps.setdefault(uid, deque(maxlen=limit_count + 1))
            window.append(now)
            if len(window) >= limit_count and (now - window[0]) < self.flood_window:
                self.muted_until[uid] = now + self.mute_seconds
                window.clear()
                await self._send_mute_notice(
                    event, uid, now,
                    f"🚫 Spam detected! Cooldown for {int(self.mute_seconds)}s.",
                    f"🚫 Spam detected! Please wait {int(self.mute_seconds)} seconds before sending more requests.",
                    alert=True,
                )
                return

        return await handler(event, data)
