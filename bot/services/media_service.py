import gc
import io
import logging
import random
import time
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from aiogram import Bot
from aiogram.types import Message, FSInputFile, BufferedInputFile

logger = logging.getLogger("media_service")

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
ASSETS_DIR = ROOT_DIR / "assets" / "images"
VIDEOS_DIR = ROOT_DIR / "assets" / "videos"

class MediaService:
    """
    Sends pre-generated lightweight JPEG banners and MP4 clips, caching Telegram
    file_ids so every subsequent send uses 0 upload bandwidth.
    """
    _file_id_cache: Dict[str, str] = {}
    _video_file_id_cache: Dict[str, str] = {}
    _video_path_cache: Dict[str, Optional[Path]] = {}
    _avatar_cache: "OrderedDict[int, Tuple[float, bytes]]" = OrderedDict()
    MAX_AVATAR_CACHE: int = 24
    AVATAR_TTL_SECONDS: int = 900  # 15 minutes

    @classmethod
    def prune_caches(cls, force_gc: bool = False) -> int:
        """Evicts expired/excess cached avatar thumbnails and optionally runs gc.collect()."""
        now = time.time()
        removed = 0
        expired = [uid for uid, (ts, _) in cls._avatar_cache.items() if now - ts > cls.AVATAR_TTL_SECONDS]
        for uid in expired:
            cls._avatar_cache.pop(uid, None)
            removed += 1
        while len(cls._avatar_cache) > cls.MAX_AVATAR_CACHE:
            cls._avatar_cache.popitem(last=False)
            removed += 1
        if len(cls._file_id_cache) > 64:
            cls._file_id_cache.clear()
        if len(cls._video_file_id_cache) > 64:
            cls._video_file_id_cache.clear()
        if force_gc or removed > 0:
            gc.collect()
        return removed

    @classmethod
    async def get_user_avatar_bytes(cls, bot: Optional[Bot], user_id: int) -> Optional[bytes]:
        """Fetches & caches a tiny 80x80 JPEG avatar thumbnail (<5 KB) in bounded RAM."""
        if not bot or not user_id or user_id <= 0:
            return None

        now = time.time()
        cached = cls._avatar_cache.get(user_id)
        if cached is not None:
            ts, raw_bytes = cached
            if now - ts <= cls.AVATAR_TTL_SECONDS:
                cls._avatar_cache.move_to_end(user_id)
                return raw_bytes
            cls._avatar_cache.pop(user_id, None)

        try:
            photos = await bot.get_user_profile_photos(user_id=user_id, limit=1)
            photo_sets = getattr(photos, "photos", None) or []
            if not photo_sets or not photo_sets[0]:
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

            from PIL import Image
            with Image.open(io.BytesIO(raw)) as im:
                rgb = im.convert("RGB").resize((80, 80), Image.Resampling.BILINEAR)
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=75, optimize=False)
                thumb = out.getvalue()
                out.close()
                rgb.close()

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

    @classmethod
    async def send_with_image(
        cls,
        bot: Bot,
        chat_id: int,
        image_key: str,
        caption: str,
        reply_markup=None
    ) -> Optional[Message]:
        """
        Sends an image + caption to a chat using cached file_id when available.
        Falls back cleanly to plain text if image is missing or send_photo fails.
        """
        img_path = cls.IMAGES.get(image_key)
        cached_id = cls._file_id_cache.get(image_key)

        if cached_id or (img_path and img_path.exists()):
            photo = cached_id or FSInputFile(str(img_path))
            safe_cap, overflow = cls._safe_html_caption(caption)
            try:
                msg = await bot.send_photo(
                    chat_id=chat_id,
                    photo=photo,
                    caption=safe_cap,
                    reply_markup=reply_markup if not overflow else None,
                    parse_mode="HTML"
                )
                # Cache Telegram's file_id after first upload for zero-bandwidth reuse
                if not cached_id and getattr(msg, "photo", None):
                    fid = getattr(msg.photo[-1], "file_id", None)
                    if isinstance(fid, str) and fid:
                        cls._file_id_cache[image_key] = fid
                if overflow:
                    try:
                        await bot.send_message(chat_id=chat_id, text=overflow, reply_markup=reply_markup, parse_mode="HTML")
                    except Exception:
                        pass
                return msg
            except Exception as e:
                logger.warning(f"send_photo fallback to text ({image_key}): {e}")

        return await bot.send_message(
            chat_id=chat_id,
            text=caption,
            reply_markup=reply_markup,
            parse_mode="HTML"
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
        reply_markup=None
    ) -> Optional[Message]:
        """
        Delivers an in-memory generated JPEG directly to Telegram without storing it
        on disk or in the database. Falls back to plain text if send_photo fails.
        """
        safe_cap, overflow = cls._safe_html_caption(caption)
        try:
            photo = BufferedInputFile(image_bytes, filename=filename)
            msg = await bot.send_photo(
                chat_id=chat_id,
                photo=photo,
                caption=safe_cap,
                reply_markup=reply_markup if not overflow else None,
                parse_mode="HTML"
            )
            if overflow:
                try:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=overflow,
                        reply_markup=reply_markup,
                        parse_mode="HTML"
                    )
                except Exception as ov_err:
                    logger.warning(f"Overflow caption send error ({filename}): {ov_err}")
            return msg
        except Exception as e:
            logger.warning(f"send_generated_image fallback to text ({filename}): {e}")
            return await bot.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=reply_markup,
                parse_mode="HTML"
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
        reply_markup=None
    ) -> Optional[Message]:
        """
        Sends an MP4 clip (randomly choosing among variants like 6.mp4 / 6(1).mp4)
        via send_animation (plays inline like a GIF) with send_video & text fallback.
        Caches Telegram file_id per filename for zero-bandwidth reuse.
        """
        candidates = cls.VIDEOS.get(video_key, [])
        available = [
            (name, None if name in cls._video_file_id_cache else cls._resolve_video_path(name))
            for name in candidates
        ]
        available = [(name, path) for name, path in available if cls._video_file_id_cache.get(name) or path]

        if available:
            filename, path = random.choice(available)
            cached_id = cls._video_file_id_cache.get(filename)
            media = cached_id or FSInputFile(str(path))
            safe_cap, _ = cls._safe_html_caption(caption)
            for sender in ("send_animation", "send_video"):
                try:
                    fn = getattr(bot, sender)
                    kwargs = {
                        "chat_id": chat_id,
                        "caption": safe_cap,
                        "reply_markup": reply_markup,
                        "parse_mode": "HTML",
                    }
                    if sender == "send_animation":
                        kwargs["animation"] = media
                    else:
                        kwargs["video"] = media
                    msg = await fn(**kwargs)
                    if not cached_id:
                        anim = getattr(msg, "animation", None)
                        vid = getattr(msg, "video", None)
                        fid = getattr(anim, "file_id", None) or getattr(vid, "file_id", None)
                        if isinstance(fid, str) and fid:
                            cls._video_file_id_cache[filename] = fid
                    return msg
                except Exception as e:
                    logger.debug(f"{sender} fallback ({filename}): {e}")

        return await bot.send_message(
            chat_id=chat_id,
            text=caption,
            reply_markup=reply_markup,
            parse_mode="HTML"
        )
