import asyncio
import html
import time
import logging
from typing import Optional, Dict, Any, List, Tuple
from database.json_manager import db
from bot.services.tournament_service import TournamentService
from bot.services.stats_service import format_user_tag
from bot.keyboards.game_keyboards import get_tournament_register_keyboard
from config.settings import settings

logger = logging.getLogger("solo_tournament_service")

class SoloTournamentService:
    """
    100% Automated Solo Player Tournament Engine:
    - 120-second countdown with restart recovery
    - Auto-bracket generation with byes
    - Automatic progression from round to round
    - Automatic champion announcement
    """
    _running_countdowns: Dict[str, asyncio.Task] = {}
    _last_refresh_ts: Dict[str, float] = {}
    _pending_refresh_tasks: Dict[str, asyncio.Task] = {}
    _transient_reminders: Dict[str, List[Tuple[int, int]]] = {}
    REFRESH_DEBOUNCE_SECONDS: float = 1.5

    @classmethod
    def _clear_tournament_state(cls, tournament_id: str) -> None:
        cls._last_refresh_ts.pop(tournament_id, None)
        pending = cls._pending_refresh_tasks.pop(tournament_id, None)
        if pending and not pending.done():
            pending.cancel()

    @classmethod
    def prune_stale(cls, max_age: float = 3600.0) -> int:
        now = time.monotonic()
        stale_ts = [
            tid
            for tid, ts in list(cls._last_refresh_ts.items())
            if tid not in cls._running_countdowns and (now - ts) > max_age
        ]
        for tid in stale_ts:
            cls._clear_tournament_state(tid)
        for tid, task in list(cls._pending_refresh_tasks.items()):
            if task.done():
                cls._pending_refresh_tasks.pop(tid, None)
        return len(stale_ts)

    @staticmethod
    def build_countdown_caption(t: Dict[str, Any], participants: List[Dict[str, Any]], time_str: str) -> str:
        t_name = html.escape(str(t["name"]), quote=False)
        header = (
            f"🏏 <b>JPL CRICKET BOT • SOLO TOURNAMENT</b>\n\n"
            f"🏆 <b>{t_name}</b>\n"
            f"🔢 Numbers: <b>1 to 6</b> | ⏱️ Turn Timer: <b>60s</b>\n"
            f"👥 Joined Players (<b>{len(participants)}</b>):\n"
        )
        footer = f"\n\n⏳ Starts in: <b>{time_str}</b>"
        raw_lines = [f"{i}. {format_user_tag(p['user_id'], p['username'])}" for i, p in enumerate(participants, 1)]
        if not raw_lines:
            return f"{header}None yet{footer}"

        kept: List[str] = []
        used = len(header) + len(footer)
        for idx, line in enumerate(raw_lines):
            reserve = 32 if idx < len(raw_lines) - 1 else 0
            if used + len(line) + 1 + reserve > 1000 and kept:
                kept.append(f"<i>...and {len(raw_lines) - idx} more player(s)</i>")
                break
            kept.append(line)
            used += len(line) + 1
        return header + "\n".join(kept) + footer

    @classmethod
    async def _do_refresh_countdown_message(cls, tournament_id: str, bot_instance) -> bool:
        """Executes the in-place Telegram message edit for the solo countdown banner."""
        cls._last_refresh_ts[tournament_id] = time.monotonic()
        tournaments = await db.load("tournaments")
        t = tournaments.get(tournament_id)
        if not t or t.get("status") not in ["registration", "countdown"]:
            return False
        msg_id = t.get("countdown_message_id")
        chat_id = t.get("group_chat_id")
        if not isinstance(msg_id, int) or not chat_id:
            return False

        end_time = t.get("countdown_end_time") or time.time()
        remaining = max(0, int(end_time - time.time()))
        mins, secs = divmod(remaining, 60)
        time_str = f"{mins:02d}:{secs:02d}"

        participants = await TournamentService.get_tournament_participants(tournament_id)
        caption = cls.build_countdown_caption(t, participants, time_str)
        kb = get_tournament_register_keyboard(tournament_id)

        for method_name, arg_name in (("edit_message_caption", "caption"), ("edit_message_text", "text")):
            try:
                fn = getattr(bot_instance, method_name)
                await fn(chat_id=chat_id, message_id=msg_id, **{arg_name: caption}, reply_markup=kb, parse_mode="HTML")
                return True
            except Exception as e:
                if "message is not modified" in str(e).lower():
                    return True
                continue
        return False

    @classmethod
    async def refresh_countdown_message(cls, tournament_id: str, bot_instance) -> bool:
        """
        Edits the single solo countdown banner in-place whenever a player joins or leaves.
        Leading call runs immediately; rapid bursts within 1.5s coalesce into one trailing edit.
        """
        now = time.monotonic()
        last_ts = cls._last_refresh_ts.get(tournament_id, 0.0)
        elapsed = now - last_ts

        if elapsed >= cls.REFRESH_DEBOUNCE_SECONDS:
            pending = cls._pending_refresh_tasks.pop(tournament_id, None)
            if pending and not pending.done():
                pending.cancel()
            return await cls._do_refresh_countdown_message(tournament_id, bot_instance)

        existing = cls._pending_refresh_tasks.get(tournament_id)
        if existing and not existing.done():
            return True

        delay = max(0.05, cls.REFRESH_DEBOUNCE_SECONDS - elapsed)

        async def _trailing_refresh():
            try:
                await asyncio.sleep(delay)
                cls._pending_refresh_tasks.pop(tournament_id, None)
                await cls._do_refresh_countdown_message(tournament_id, bot_instance)
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.error(f"Trailing countdown refresh error for {tournament_id}: {e}")

        try:
            asyncio.get_running_loop()
            cls._pending_refresh_tasks[tournament_id] = asyncio.create_task(_trailing_refresh())
            return True
        except RuntimeError:
            return await cls._do_refresh_countdown_message(tournament_id, bot_instance)

    @classmethod
    async def start_countdown(cls, tournament_id: str, bot_instance, group_chat_id: int):
        tournaments = await db.load("tournaments")
        t = tournaments.get(tournament_id)
        if not t:
            return False, "Tournament not found."

        if t["mode"] != "solo":
            return False, "This tournament is not a Solo Tournament."

        if t["status"] not in ["registration", "countdown"]:
            return False, f"Tournament is already {t['status']}."

        participants = await TournamentService.get_tournament_participants(tournament_id)

        now = time.time()
        sys_settings = await db.load("settings")
        raw_cd = sys_settings.get("solo_countdown_seconds") if isinstance(sys_settings, dict) else None
        countdown_secs = max(15, min(600, int(raw_cd or settings.SOLO_TOURNAMENT_COUNTDOWN_SECONDS)))
        end_time = now + countdown_secs

        t["status"] = "countdown"
        t["countdown_end_time"] = end_time
        await db.save("tournaments", tournaments)

        # Cancel any previous task if existing
        if tournament_id in cls._running_countdowns:
            cls._running_countdowns[tournament_id].cancel()

        # Announce start of countdown with dynamic Solo Lobby image + clickable profile names
        init_timer = f"{countdown_secs // 60:02d}:{countdown_secs % 60:02d}"
        announcement = cls.build_countdown_caption(t, participants, init_timer)
        try:
            from bot.services.media_service import MediaService
            from game_engine.scoreboard_image import ScoreboardImageGenerator
            lobby_bytes = await asyncio.to_thread(
                ScoreboardImageGenerator.render_solo_lobby_card,
                t["name"],
                "1 TO 6",
                countdown_secs,
                init_timer,
            )
            msg = await MediaService.send_generated_image(
                bot=bot_instance,
                chat_id=group_chat_id,
                image_bytes=lobby_bytes,
                filename="solo_lobby.jpg",
                caption=announcement,
                reply_markup=get_tournament_register_keyboard(tournament_id),
            )
            if msg and isinstance(getattr(msg, "message_id", None), int):
                t["countdown_message_id"] = msg.message_id
                await db.save("tournaments", tournaments)
        except Exception as e:
            logger.error(f"Failed to send countdown message: {e}")

        # Spawn countdown background worker
        task = asyncio.create_task(cls._countdown_worker(tournament_id, bot_instance, group_chat_id))
        cls._running_countdowns[tournament_id] = task
        return True, "120-second countdown started!"

    @classmethod
    async def force_start(
        cls,
        tournament_id: str,
        bot_instance,
        actor_id: int,
        actor_username: str,
        is_group_admin: bool = False
    ) -> Tuple[bool, str]:
        """
        Immediately ends the countdown and launches the solo tournament.
        Restricted ONLY to group admins and @prathamesh63 / Super Admins.
        """
        tournaments = await db.load("tournaments")
        t = tournaments.get(tournament_id)
        if not t:
            return False, "Tournament not found."

        if t.get("mode") != "solo":
            return False, "Force start is only for Solo Tournaments."

        if t.get("status") not in ["registration", "countdown"]:
            return False, f"Tournament is already {t.get('status')}."

        from bot.middlewares.auth_middleware import is_admin_user
        if not is_group_admin and not await is_admin_user(actor_id, actor_username):
            return False, "Only Group Admins or Bot Admins can force start!"

        participants = await TournamentService.get_tournament_participants(tournament_id)
        if len(participants) < 2:
            return False, "Need at least 2 registered players to force start!"

        # Cancel active countdown worker if running
        task = cls._running_countdowns.pop(tournament_id, None)
        if task and not task.done():
            task.cancel()

        if t.get("group_chat_id"):
            try:
                actor_clean = html.escape((actor_username or str(actor_id)).lstrip("@"), quote=False)
                t_name = html.escape(str(t["name"]), quote=False)
                await bot_instance.send_message(
                    chat_id=t["group_chat_id"],
                    text=f"⚡ <b>FORCE START!</b>\n🏆 <b>{t_name}</b> launched early by <b>{actor_clean}</b>.",
                    parse_mode="HTML"
                )
            except Exception as e:
                logger.error(f"Failed to send force start notice: {e}")

        await cls._launch_solo_tournament(tournament_id, bot_instance)
        return True, "Tournament force started!"

    @classmethod
    async def cancel_countdown(cls, tournament_id: str, bot_instance, admin_id: int) -> Tuple[bool, str]:
        if tournament_id in cls._running_countdowns:
            cls._running_countdowns[tournament_id].cancel()
            del cls._running_countdowns[tournament_id]
        cls._clear_tournament_state(tournament_id)
        await cls._cleanup_reminders(tournament_id, bot_instance)

        tournaments = await db.load("tournaments")
        t = tournaments.get(tournament_id)
        if not t:
            return False, "Tournament not found."

        t["status"] = "registration"
        t["countdown_end_time"] = None
        await db.save("tournaments", tournaments)

        try:
            await bot_instance.send_message(
                chat_id=t["group_chat_id"],
                text=f"⚠️ Solo Tournament <b>{t['name']}</b> countdown was cancelled by an admin.",
                parse_mode="HTML"
            )
        except Exception:
            pass

        return True, "Countdown cancelled."

    @classmethod
    async def recover_active_countdowns(cls, bot_instance):
        """
        Invoked on bot startup: resumes any countdown that was interrupted by a restart.
        """
        tournaments = await db.load("tournaments")
        now = time.time()
        for t_id, t in tournaments.items():
            if t.get("mode") == "solo" and t.get("status") == "countdown":
                if not t.get("group_chat_id"):
                    continue
                end_time = t.get("countdown_end_time") or 0
                if end_time > now:
                    logger.info(f"Recovering solo tournament countdown for {t_id}. Remaining: {int(end_time - now)}s")
                    task = asyncio.create_task(cls._countdown_worker(t_id, bot_instance, t["group_chat_id"]))
                    cls._running_countdowns[t_id] = task
                else:
                    logger.info(f"Countdown expired during downtime for {t_id}. Launching immediately...")
                    await cls._launch_solo_tournament(t_id, bot_instance)

    @classmethod
    async def _countdown_worker(cls, tournament_id: str, bot_instance, group_chat_id: int):
        # Non-spam milestones: edit countdown card in-place at 60s & 30s, single reminder at 10s
        milestones = [60, 30, 10]
        edit_milestones = {60, 30}
        notified = set()

        try:
            while True:
                tournaments = await db.load("tournaments")
                t = tournaments.get(tournament_id)
                if not t or t.get("status") != "countdown":
                    break

                end_time = t.get("countdown_end_time") or 0
                remaining = int(end_time - time.time())

                if remaining <= 0:
                    break

                for m in milestones:
                    if remaining <= m and m not in notified:
                        notified.add(m)
                        mins, secs = divmod(m, 60)
                        time_str = f"{mins:02d}:{secs:02d}"
                        msg_id = t.get("countdown_message_id")

                        if m in edit_milestones and isinstance(msg_id, int):
                            participants = await TournamentService.get_tournament_participants(tournament_id)
                            caption = cls.build_countdown_caption(t, participants, time_str)
                            kb = get_tournament_register_keyboard(tournament_id)
                            edited = False
                            for method_name, arg_name in (("edit_message_caption", "caption"), ("edit_message_text", "text")):
                                try:
                                    fn = getattr(bot_instance, method_name)
                                    await fn(chat_id=group_chat_id, message_id=msg_id, **{arg_name: caption}, reply_markup=kb, parse_mode="HTML")
                                    edited = True
                                    break
                                except Exception:
                                    continue
                            if not edited:
                                try:
                                    await bot_instance.send_message(
                                        chat_id=group_chat_id,
                                        text=f"⏳ <b>{time_str} left!</b> Join <b>{t['name']}</b> ({len(participants)} joined)",
                                        reply_markup=kb,
                                        parse_mode="HTML"
                                    )
                                except Exception:
                                    pass
                        elif m == 10:
                            try:
                                rem_msg = await bot_instance.send_message(
                                    chat_id=group_chat_id,
                                    text=f"⏳ Starting in <b>10s</b>! Tap Register above before Solo Arena locks.",
                                    parse_mode="HTML"
                                )
                                rem_id = getattr(rem_msg, "message_id", None)
                                if isinstance(rem_id, int):
                                    cls._transient_reminders.setdefault(tournament_id, []).append((group_chat_id, rem_id))
                            except Exception as e:
                                logger.error(f"Error sending 10s reminder: {e}")
                        break

                pending = [m for m in milestones if m not in notified and m < remaining]
                next_target = max(pending) if pending else 0
                now_rem = max(0.25, end_time - time.time() - next_target)
                await asyncio.sleep(now_rem)

            # Launch tournament
            await cls._launch_solo_tournament(tournament_id, bot_instance)

        except asyncio.CancelledError:
            logger.info(f"Countdown for tournament {tournament_id} was cancelled.")
        finally:
            cls._running_countdowns.pop(tournament_id, None)

    @classmethod
    async def _cleanup_reminders(cls, tournament_id: str, bot_instance) -> None:
        items = cls._transient_reminders.pop(tournament_id, [])
        for cid, mid in items:
            try:
                await bot_instance.delete_message(chat_id=cid, message_id=mid)
            except Exception:
                pass

    @classmethod
    async def _launch_solo_tournament(cls, tournament_id: str, bot_instance):
        cls._clear_tournament_state(tournament_id)
        await cls._cleanup_reminders(tournament_id, bot_instance)
        tournaments = await db.load("tournaments")
        t = tournaments.get(tournament_id)
        if not t or t.get("status") not in ["registration", "countdown"]:
            return
        if not t.get("group_chat_id"):
            t["status"] = "registration"
            t["countdown_end_time"] = None
            await db.save("tournaments", tournaments)
            return

        participants = await TournamentService.get_tournament_participants(tournament_id)
        if len(participants) < 2:
            t["status"] = "registration"
            t["countdown_end_time"] = None
            await db.save("tournaments", tournaments)
            try:
                await bot_instance.send_message(
                    chat_id=t["group_chat_id"],
                    text="❌ Tournament could not start: fewer than 2 participants registered.",
                    parse_mode="HTML"
                )
            except Exception:
                pass
            return

        t["status"] = "active"
        t["started_at"] = time.time()
        t["current_round"] = 1
        t["round_name"] = "Solo Arena"
        t["solo_rotation"] = True
        t["solo_roster"] = [
            {"user_id": p["user_id"], "username": p["username"].lstrip("@")}
            for p in participants
        ]
        await db.save("tournaments", tournaments)

        # Start the Solo Rotation match (announces on_ready clip + lineup together, avoiding double posts)
        from bot.services.game_service import GameService
        await GameService.start_solo_rotation_match(t, t["solo_roster"], bot_instance)
