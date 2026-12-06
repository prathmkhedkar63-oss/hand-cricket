import asyncio
import gc
import io
import logging
import random
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from aiogram import Bot
from aiogram.types import Message, FSInputFile, BufferedInputFile

logger = logging.getLogger("media_service")

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
ASSETS_DIR = ROOT_DIR / "assets" / "images"
VIDEOS_DIR = ROOT_DIR / "assets" / "videos"

class MediaService:
    """
    Sends pre-generated lightweight JPEG banners and MP4 clips, caching Telegram
    file_ids (both in-memory and persisted in settings DB) so restarts reuse 0 bandwidth.
    """
    IMAGES_ENABLED: bool = True
    VIDEOS_ENABLED: bool = True
    _file_id_cache: Dict[str, str] = {}
    _video_file_id_cache: Dict[str, str] = {}
    _video_path_cache: Dict[str, Optional[Path]] = {}
    _chat_backoff_until: Dict[int, float] = {}
    _hydrated_bot_id: Optional[int] = None
    _bg_persist_tasks: set = set()
    _avatar_cache: "OrderedDict[int, Tuple[float, Optional[bytes]]]" = OrderedDict()
    MAX_AVATAR_CACHE: int = 24
    AVATAR_TTL_SECONDS: int = 300  # 5 minutes
    NEGATIVE_AVATAR_TTL_SECONDS: int = 120  # 2 minutes

    @classmethod
    def _is_chat_backed_off(cls, chat_id: Optional[int]) -> bool:
        if not isinstance(chat_id, int):
            return False
        until = cls._chat_backoff_until.get(chat_id, 0.0)
        if until <= 0.0:
            return False
        if time.monotonic() < until:
            return True
        cls._chat_backoff_until.pop(chat_id, None)
        return False

    @classmethod
    def _record_retry_after(cls, chat_id: Optional[int], exc: Exception) -> bool:
        if type(exc).__name__ != "TelegramRetryAfter":
            return False
        retry_after = min(15.0, max(1.0, float(getattr(exc, "retry_after", 3.0) or 3.0)))
        if isinstance(chat_id, int):
            cls._chat_backoff_until[chat_id] = max(cls._chat_backoff_until.get(chat_id, 0.0), time.monotonic() + retry_after)
            if len(cls._chat_backoff_until) > 128:
                now_m = time.monotonic()
                stale = [cid for cid, ts in cls._chat_backoff_until.items() if ts <= now_m]
                for cid in stale:
                    cls._chat_backoff_until.pop(cid, None)
        logger.warning(f"Telegram 429 RetryAfter ({retry_after:.1f}s) for chat {chat_id}; pausing outgoing media briefly.")
        return True
    _dm_verified: "OrderedDict[Tuple[int, int], float]" = OrderedDict()
    MAX_DM_VERIFIED: int = 256
    DM_VERIFIED_TTL_SECONDS: int = 900  # 15 minutes

    @classmethod
    def mark_dm_verified(cls, bot: Any, user_id: int) -> None:
        """Record that `bot` can message `user_id` privately without re-probing via send_chat_action."""
        if bot is None or not user_id:
            return
        from time import monotonic

        key = (id(bot), int(user_id))
        cls._dm_verified[key] = monotonic()
        cls._dm_verified.move_to_end(key)
        while len(cls._dm_verified) > cls.MAX_DM_VERIFIED:
            cls._dm_verified.popitem(last=False)

    @classmethod
    def invalidate_dm_verified(cls, bot: Any, user_id: int) -> None:
        """Drop cached DM verification when a private delivery fails."""
        if bot is None or not user_id:
            return
        cls._dm_verified.pop((id(bot), int(user_id)), None)

    @classmethod
    async def ensure_dm_open(cls, bot: Any, user_id: int) -> bool:
        """Verify DM access for `(id(bot), user_id)` using short-lived in-memory cache."""
        if bot is None or not user_id:
            return False
        from time import monotonic

        now = monotonic()
        key = (id(bot), int(user_id))
        cached_ts = cls._dm_verified.get(key)
        if cached_ts is not None and (now - cached_ts) < cls.DM_VERIFIED_TTL_SECONDS:
            cls._dm_verified.move_to_end(key)
            return True
        try:
            await bot.send_chat_action(chat_id=user_id, action="typing")
        except Exception:
            cls._dm_verified.pop(key, None)
            return False
        cls.mark_dm_verified(bot, user_id)
        return True

    @classmethod
    def prune_caches(cls, force_gc: bool = False, render_idle_seconds: float = 45.0) -> int:
        """Evicts expired/excess cached avatar thumbnails & idle PIL caches, optionally running gc.collect()."""
        now = time.time()
        removed = 0
        expired = [
            uid for uid, (ts, raw_bytes) in cls._avatar_cache.items()
            if now - ts > (cls.AVATAR_TTL_SECONDS if raw_bytes is not None else cls.NEGATIVE_AVATAR_TTL_SECONDS)
        ]
        for uid in expired:
            cls._avatar_cache.pop(uid, None)
            removed += 1
        avatar_cap = 12 if force_gc else cls.MAX_AVATAR_CACHE
        while len(cls._avatar_cache) > avatar_cap:
            cls._avatar_cache.popitem(last=False)
            removed += 1
        if len(cls._file_id_cache) > 256:
            cls._file_id_cache.clear()
        if cls._dm_verified:
            from time import monotonic

            dm_cutoff = monotonic() - cls.DM_VERIFIED_TTL_SECONDS
            stale_dm = [k for k, ts in cls._dm_verified.items() if ts <= dm_cutoff]
            for k in stale_dm:
                cls._dm_verified.pop(k, None)
                removed += 1
            while len(cls._dm_verified) > cls.MAX_DM_VERIFIED:
                cls._dm_verified.popitem(last=False)
                removed += 1
        if len(cls._video_file_id_cache) > 256:
            cls._video_file_id_cache.clear()
        if cls._chat_backoff_until:
            now_m = time.monotonic()
            stale_cb = [cid for cid, ts in cls._chat_backoff_until.items() if ts <= now_m]
            for cid in stale_cb:
                cls._chat_backoff_until.pop(cid, None)
        cleared_pil = False
        try:
            if force_gc:
                from game_engine.scoreboard_image import clear_render_caches
                clear_render_caches()
                cleared_pil = True
            else:
                from game_engine.scoreboard_image import clear_idle_render_caches
                cleared_pil = clear_idle_render_caches(render_idle_seconds)
        except Exception:
            pass
        if force_gc or cleared_pil or removed > 0:
            gc.collect()
        return removed

    @classmethod
    async def _ensure_file_ids_hydrated(cls, bot: Optional[Bot]) -> None:
        bot_id = getattr(bot, "id", None)
        if not isinstance(bot_id, int) or cls._hydrated_bot_id == bot_id:
            return
        cls._hydrated_bot_id = bot_id
        try:
            from database.json_manager import db
            sys_settings = await db.load("settings")
            stored = sys_settings.get("media_file_ids")
            if not isinstance(stored, dict):
                return
            prefix = f"{bot_id}:"
            for full_key, fid in stored.items():
                if not (isinstance(full_key, str) and full_key.startswith(prefix) and isinstance(fid, str) and fid):
                    continue
                parts = full_key.split(":", 3)
                if len(parts) != 4:
                    continue
                _, kind, name, expected_sz = parts
                if kind == "img":
                    p = cls.IMAGES.get(name)
                    if p and p.exists() and str(p.stat().st_size) == expected_sz:
                        cls._file_id_cache.setdefault(name, fid)
                elif kind == "vid":
                    p = cls._resolve_video_path(name)
                    if p and str(p.stat().st_size) == expected_sz:
                        cls._video_file_id_cache.setdefault(name, fid)
        except Exception:
            pass

    @classmethod
    def _schedule_persist_file_id(cls, bot: Optional[Bot], kind: str, name: str, path: Optional[Path], fid: str) -> None:
        bot_id = getattr(bot, "id", None)
        if not (isinstance(bot_id, int) and path and fid):
            return
        try:
            size_str = str(path.stat().st_size)
        except OSError:
            return
        full_key = f"{bot_id}:{kind}:{name}:{size_str}"

        async def _persist() -> None:
            try:
                from database.json_manager import db
                sys_settings = await db.load("settings")
                bucket = sys_settings.setdefault("media_file_ids", {})
                if bucket.get(full_key) != fid:
                    bucket[full_key] = fid
                    await db.save("settings", sys_settings)
            except Exception:
                pass

        try:
            task = asyncio.create_task(_persist())
            cls._bg_persist_tasks.add(task)
            task.add_done_callback(cls._bg_persist_tasks.discard)
        except RuntimeError:
            pass

    @staticmethod
    def _encode_avatar_thumb(raw: bytes) -> bytes:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im:
            try:
                im.draft("RGB", (80, 80))
            except Exception:
                pass
            rgb = im.convert("RGB").resize((80, 80), Image.Resampling.BILINEAR)
            out = io.BytesIO()
            try:
                rgb.save(out, format="JPEG", quality=75, optimize=False)
                return out.getvalue()
            finally:
                out.close()
                rgb.close()

    @classmethod
    async def get_user_avatar_bytes(cls, bot: Optional[Bot], user_id: int) -> Optional[bytes]:
        """Fetches & caches a tiny 80x80 JPEG avatar thumbnail (<5 KB) in bounded RAM."""
        if not bot or not user_id or user_id <= 0:
            return None

        now = time.time()
        cached = cls._avatar_cache.get(user_id)
        if cached is not None:
            ts, raw_bytes = cached
            ttl = cls.AVATAR_TTL_SECONDS if raw_bytes is not None else cls.NEGATIVE_AVATAR_TTL_SECONDS
            if now - ts <= ttl:
                cls._avatar_cache.move_to_end(user_id)
                return raw_bytes
            cls._avatar_cache.pop(user_id, None)

        try:
            photos = await bot.get_user_profile_photos(user_id=user_id, limit=1)
            photo_sets = getattr(photos, "photos", None) or []
            if not photo_sets or not photo_sets[0]:
                cls._avatar_cache[user_id] = (now, None)
                cls._avatar_cache.move_to_end(user_id)
                while len(cls._avatar_cache) > cls.MAX_AVATAR_CACHE:
                    cls._avatar_cache.popitem(last=False)
                return None
            # Smallest resolution variant keeps bandwidth and memory tiny
            smallest = photo_sets[0][0]
            file_info = await bot.get_file(smallest.file_id)
            buf = io.BytesIO()
            await bot.download_file(file_info.file_path, destination=buf)
            raw = buf.getvalue()
            buf.close()
            if not raw:
                return None

            thumb = await asyncio.to_thread(cls._encode_avatar_thumb, raw)

            cls._avatar_cache[user_id] = (now, thumb)
            cls._avatar_cache.move_to_end(user_id)
            while len(cls._avatar_cache) > cls.MAX_AVATAR_CACHE:
                cls._avatar_cache.popitem(last=False)
            return thumb
        except Exception:
            return None

    IMAGES: Dict[str, Path] = {
        "welcome": ASSETS_DIR / "welcome.jpg",
        "match_start": ASSETS_DIR / "match_start.jpg",
        "solo_challenge": ASSETS_DIR / "solo_challenge.jpg",
        "six": ASSETS_DIR / "six.jpg",
        "wicket": ASSETS_DIR / "wicket.jpg",
        "champion": ASSETS_DIR / "champion.jpg",
    }

    VIDEOS: Dict[str, List[str]] = {
        "on_ready": ["batters enter.mp4"],
        "batters_enter": ["batters enter.mp4"],
        "bowler_turn": ["bowler_turn.mp4"],
        "dot": ["dot.mp4"],
        "1": ["5 runs and also for single.mp4"],
        "2": ["double.mp4"],
        "3": ["3runs.mp4"],
        "4": ["four.mp4"],
        "5": ["5 runs and also for single.mp4"],
        "6": ["six.mp4", "six(1).mp4", "six(2).mp4"],
        "out": ["wicket.mp4", "wicket(1).mp4"],
        "50": ["fifty.mp4"],
        "100": ["century.mp4"],
        "partnership": ["Partnership.mp4"],
        "match_over": ["win.mp4"],
    }

    @staticmethod
    def _reply_kwargs(reply_to_message_id: Optional[int]) -> Dict[str, Any]:
        if isinstance(reply_to_message_id, int) and reply_to_message_id > 0:
            return {"reply_to_message_id": reply_to_message_id, "allow_sending_without_reply": True}
        return {}

    @classmethod
    async def send_with_image(
        cls,
        bot: Bot,
        chat_id: int,
        image_key: str,
        caption: str,
        reply_markup=None,
        reply_to_message_id: Optional[int] = None,
    ) -> Optional[Message]:
        """
        Sends an image + caption to a chat using cached file_id when available.
        Falls back cleanly to plain text if image is missing or send_photo fails.
        """
        if cls._is_chat_backed_off(chat_id):
            return None
        rkw = cls._reply_kwargs(reply_to_message_id)
        if not cls.IMAGES_ENABLED:
            return await bot.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
                **rkw,
            )
        await cls._ensure_file_ids_hydrated(bot)
        img_path = cls.IMAGES.get(image_key)
        cached_id = cls._file_id_cache.get(image_key)
        has_file = bool(img_path and img_path.exists())

        if cached_id or has_file:
            safe_cap, overflow = cls._safe_html_caption(caption)
            attempts = ([cached_id] if cached_id else []) + ([FSInputFile(str(img_path))] if has_file else [])
            for photo in attempts:
                try:
                    msg = await bot.send_photo(
                        chat_id=chat_id,
                        photo=photo,
                        caption=safe_cap,
                        reply_markup=reply_markup if not overflow else None,
                        parse_mode="HTML",
                        **rkw,
                    )
                    if not isinstance(photo, str) and getattr(msg, "photo", None):
                        fid = getattr(msg.photo[-1], "file_id", None)
                        if isinstance(fid, str) and fid:
                            cls._file_id_cache[image_key] = fid
                            cls._schedule_persist_file_id(bot, "img", image_key, img_path, fid)
                    if overflow:
                        try:
                            await bot.send_message(chat_id=chat_id, text=overflow, reply_markup=reply_markup, parse_mode="HTML")
                        except Exception:
                            pass
                    return msg
                except Exception as e:
                    if cls._record_retry_after(chat_id, e):
                        return None
                    if isinstance(photo, str):
                        cls._file_id_cache.pop(image_key, None)
                    logger.warning(f"send_photo fallback to text ({image_key}): {e}")

        return await bot.send_message(
            chat_id=chat_id,
            text=caption,
            reply_markup=reply_markup,
            parse_mode="HTML",
            **rkw,
        )

    @staticmethod
    def _safe_html_caption(caption: str, limit: int = 1000) -> Tuple[str, Optional[str]]:
        """
        Safely fits an HTML caption under Telegram's 1024-char photo caption limit
        without slicing inside <...> HTML tags (which causes TelegramBadRequest).
        Returns (caption_for_photo, optional_overflow_text).
        """
        if not caption or len(caption) <= 1024:
            return caption, None
        lines = caption.splitlines()
        kept: List[str] = []
        total = 0
        split_idx = 0
        for idx, line in enumerate(lines):
            added = len(line) + (1 if kept else 0)
            if total + added > limit:
                split_idx = idx
                break
            kept.append(line)
            total += added
            split_idx = idx + 1
        if kept and split_idx < len(lines):
            return "\n".join(kept), "\n".join(lines[split_idx:])
        import re
        plain = re.sub(r"<[^>]+>", "", caption)
        return plain[:limit], None

    @classmethod
    async def send_generated_image(
        cls,
        bot: Bot,
        chat_id: int,
        image_bytes: bytes,
        filename: str,
        caption: str,
        reply_markup=None,
        reply_to_message_id: Optional[int] = None,
    ) -> Optional[Message]:
        """
        Delivers an in-memory generated JPEG directly to Telegram without storing it
        on disk or in the database. Falls back to plain text if send_photo fails.
        """
        if cls._is_chat_backed_off(chat_id):
            return None
        rkw = cls._reply_kwargs(reply_to_message_id)
        if not cls.IMAGES_ENABLED:
            return await bot.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
                **rkw,
            )
        safe_cap, overflow = cls._safe_html_caption(caption)
        try:
            photo = BufferedInputFile(image_bytes, filename=filename)
            msg = await bot.send_photo(
                chat_id=chat_id,
                photo=photo,
                caption=safe_cap,
                reply_markup=reply_markup if not overflow else None,
                parse_mode="HTML",
                **rkw,
            )
            if overflow:
                try:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=overflow,
                        reply_markup=reply_markup,
                        parse_mode="HTML",
                    )
                except Exception as ov_err:
                    logger.warning(f"Overflow caption send error ({filename}): {ov_err}")
            return msg
        except Exception as e:
            if cls._record_retry_after(chat_id, e):
                return None
            logger.warning(f"send_generated_image fallback to text ({filename}): {e}")
            return await bot.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
                **rkw,
            )

    @classmethod
    def _resolve_video_path(cls, filename: str) -> Optional[Path]:
        if filename in cls._video_path_cache:
            return cls._video_path_cache[filename]
        for base in (VIDEOS_DIR, ROOT_DIR):
            candidate = base / filename
            if candidate.exists():
                cls._video_path_cache[filename] = candidate
                return candidate
        cls._video_path_cache[filename] = None
        return None

    @classmethod
    async def send_video_or_animation(
        cls,
        bot: Bot,
        chat_id: int,
        video_key: str,
        caption: str,
        reply_markup=None,
        reply_to_message_id: Optional[int] = None,
    ) -> Optional[Message]:
        """
        Sends an MP4 clip (randomly choosing among variants like 6.mp4 / 6(1).mp4)
        via send_animation (plays inline like a GIF) with send_video & text fallback.
        Caches Telegram file_id per filename for zero-bandwidth reuse.
        """
        if cls._is_chat_backed_off(chat_id):
            return None
        rkw = cls._reply_kwargs(reply_to_message_id)
        if not cls.VIDEOS_ENABLED:
            return await bot.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
                **rkw,
            )
        await cls._ensure_file_ids_hydrated(bot)
        candidates = cls.VIDEOS.get(video_key, [])
        available = [
            (name, None if name in cls._video_file_id_cache else cls._resolve_video_path(name))
            for name in candidates
        ]
        available = [(name, path) for name, path in available if cls._video_file_id_cache.get(name) or path]

        if available:
            filename, path = random.choice(available)
            cached_id = cls._video_file_id_cache.get(filename)
            if not path and cached_id:
                path = cls._resolve_video_path(filename)
            media_attempts = ([cached_id] if cached_id else []) + ([FSInputFile(str(path))] if path else [])
            safe_cap, _ = cls._safe_html_caption(caption)
            for media in media_attempts:
                for sender in ("send_animation", "send_video"):
                    try:
                        fn = getattr(bot, sender)
                        kwargs = {
                            "chat_id": chat_id,
                            "caption": safe_cap,
                            "reply_markup": reply_markup,
                            "parse_mode": "HTML",
                            **rkw,
                        }
                        if sender == "send_animation":
                            kwargs["animation"] = media
                        else:
                            kwargs["video"] = media
                        msg = await fn(**kwargs)
                        if not isinstance(media, str):
                            anim = getattr(msg, "animation", None)
                            vid = getattr(msg, "video", None)
                            fid = getattr(anim, "file_id", None) or getattr(vid, "file_id", None)
                            if isinstance(fid, str) and fid:
                                cls._video_file_id_cache[filename] = fid
                                cls._schedule_persist_file_id(bot, "vid", filename, path, fid)
                        return msg
                    except Exception as e:
                        if cls._record_retry_after(chat_id, e):
                            return None
                        if isinstance(media, str):
                            cls._video_file_id_cache.pop(filename, None)
                        logger.debug(f"{sender} fallback ({filename}): {e}")

        return await bot.send_message(
            chat_id=chat_id,
            text=caption,
            reply_markup=reply_markup,
            parse_mode="HTML",
            **rkw,
        )


async def reply_command(message: Message, text: str, **kwargs):
    """Replies directly to the user who issued a command, falling back cleanly if deleted or mocked."""
    mid = getattr(message, "message_id", None)
    if isinstance(mid, int) and mid > 0:
        kwargs.setdefault("reply_to_message_id", mid)
        kwargs.setdefault("allow_sending_without_reply", True)
    return await message.answer(text, **kwargs)
