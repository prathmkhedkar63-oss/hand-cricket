import asyncio
import html
import random
import time
import logging
from typing import Optional, Dict, Any, Tuple, List
from aiogram import Bot
from aiogram.types import Message, ReactionTypeEmoji
from config.settings import settings
from database.json_manager import db
from game_engine.models import MatchState, MatchStatus
from game_engine.engine import GameEngine
from game_engine.scoreboard import ScoreboardFormatter
from game_engine.bot_ai import BotPsychologyEngine
from bot.keyboards.game_keyboards import get_go_to_dm_keyboard
from bot.services.stats_service import StatsService, format_user_tag
from bot.services.media_service import MediaService

logger = logging.getLogger("game_service")

class GameService:
    # In-memory active matches cache for fast live gameplay: match_id -> MatchState
    active_matches: Dict[str, MatchState] = {}
    # O(1) lookup indexes for hot message routing (fallback-safe on direct active_matches edits)
    _idx_by_group: Dict[int, MatchState] = {}
    _idx_by_bowler: Dict[int, MatchState] = {}
    # Active 60-second turn timers: match_id -> asyncio.Task
    _turn_timers: Dict[str, asyncio.Task] = {}
    # Recent runs per innings for streak/achievement commentary
    _recent_innings_runs: Dict[str, list] = {}
    # Kept empty for backwards telemetry compatibility; previous ball events are not stored
    _pending_balls: list = []
    # Psychological history buffers for 1v1 Bot matches
    _bot_human_bat_history: Dict[str, List[int]] = {}
    _bot_human_bowl_history: Dict[str, List[int]] = {}
    _bot_last_shot: Dict[str, int] = {}
    # Last temporary turn-prompt message ID in group chat so we auto-clean prompt spam
    _last_prompt_msg_id: Dict[str, int] = {}
    # Transient timer reminders ("15s left") & typo hints auto-deleted when turns resolve
    _transient_msgs: Dict[str, List[Tuple[int, int]]] = {}
    # In-flight turn guard + AI DM reaction throttle + single-warning typo tracking
    _in_flight_turns: set = set()
    _last_busy_react_ts: Dict[str, float] = {}
    _bot_prompt_ready_at: Dict[str, float] = {}
    _warned_turn_keys: Dict[str, Tuple[int, int]] = {}
    _recovered_once: bool = False
    _post_cleanup_task: Optional[asyncio.Task] = None
    TURN_TIMEOUT_SECONDS: int = 60
    POSITIVE_REACTIONS: List[str] = ["🔥", "⚡", "👏", "👍", "🎉", "💯", "🤩"]

    @classmethod
    async def _try_enter_turn(cls, match: MatchState, actor_id: int, source_message: Optional[Message]) -> bool:
        """Atomically acquires the turn slot for a match; drops true in-flight overlapping collisions."""
        mid = match.match_id
        now = time.monotonic()
        if mid in cls._in_flight_turns:
            if source_message is not None and (now - cls._last_busy_react_ts.get(mid, 0.0)) >= 2.0:
                cls._last_busy_react_ts[mid] = now
                try:
                    await source_message.react([ReactionTypeEmoji(emoji="⏳")])
                except Exception:
                    pass
            return False
        cls._in_flight_turns.add(mid)
        return True

    @classmethod
    async def _ensure_turn_watchdog(cls, match: MatchState, bot: Bot) -> None:
        """Guarantees an IN_PROGRESS match never stalls without a turn timer after partial send errors."""
        if match.status != MatchStatus.IN_PROGRESS:
            return
        mid = match.match_id
        timer = cls._turn_timers.get(mid)
        if timer is not None and not timer.done():
            return
        if match.pending_bowler_number is None:
            if match.current_bowler_id == BotPsychologyEngine.BOT_USER_ID:
                await cls.prompt_bowler(match, bot)
            else:
                cls.start_turn_timer(mid, "bowler", bot)
        else:
            if match.current_batsman_id == BotPsychologyEngine.BOT_USER_ID:
                await cls.prompt_batsman_in_group(match, bot)
            else:
                cls.start_turn_timer(mid, "batsman", bot)

    @classmethod
    async def react_positive(cls, message: Message):
        """Reacts to a player's valid delivery or shot with a random positive emoji."""
        emoji = random.choice(cls.POSITIVE_REACTIONS)
        try:
            await message.react([ReactionTypeEmoji(emoji=emoji)])
        except Exception:
            pass

    @classmethod
    async def flush_pending_balls(cls):
        """Clears any transient buffered ball events without storing ball history."""
        cls._pending_balls.clear()

    @classmethod
    def cancel_turn_timer(cls, match_id: str):
        task = cls._turn_timers.pop(match_id, None)
        if task and not task.done():
            task.cancel()

    @classmethod
    def _refresh_match_indexes(cls, match: MatchState) -> None:
        if match.status in (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK):
            if match.group_chat_id is not None:
                cls._idx_by_group[match.group_chat_id] = match
            if match.current_bowler_id is not None:
                cls._idx_by_bowler[match.current_bowler_id] = match
        else:
            cls._drop_match_indexes(match.match_id)

    @classmethod
    def _drop_match_indexes(cls, match_id: str) -> None:
        for idx_map in (cls._idx_by_group, cls._idx_by_bowler):
            stale_keys = [k for k, v in idx_map.items() if v.match_id == match_id]
            for k in stale_keys:
                idx_map.pop(k, None)

    @classmethod
    def get_active_match_for_group(cls, chat_id: int, include_paused: bool = False) -> Optional[MatchState]:
        allowed = (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK) if include_paused else (MatchStatus.IN_PROGRESS,)
        m = cls._idx_by_group.get(chat_id)
        if m is not None and cls.active_matches.get(m.match_id) is m and m.group_chat_id == chat_id and m.status in allowed:
            return m
        for match in cls.active_matches.values():
            if match.status in allowed and match.group_chat_id == chat_id:
                cls._refresh_match_indexes(match)
                return match
        return None

    @classmethod
    def get_active_bowler_match(cls, user_id: int) -> Optional[MatchState]:
        m = cls._idx_by_bowler.get(user_id)
        if (
            m is not None
            and cls.active_matches.get(m.match_id) is m
            and m.status == MatchStatus.IN_PROGRESS
            and m.current_bowler_id == user_id
            and m.pending_bowler_number is None
        ):
            return m
        for match in cls.active_matches.values():
            if (
                match.status == MatchStatus.IN_PROGRESS
                and match.current_bowler_id == user_id
                and match.pending_bowler_number is None
            ):
                cls._refresh_match_indexes(match)
                return match
        return None

    @classmethod
    def get_active_dm_batsman_match(cls, user_id: int) -> Optional[MatchState]:
        m = cls._idx_by_group.get(user_id)
        if (
            m is not None
            and cls.active_matches.get(m.match_id) is m
            and m.status == MatchStatus.IN_PROGRESS
            and m.group_chat_id == user_id
            and m.current_batsman_id == user_id
            and m.pending_bowler_number is not None
        ):
            return m
        for match in cls.active_matches.values():
            if (
                match.status == MatchStatus.IN_PROGRESS
                and match.group_chat_id == user_id
                and match.current_batsman_id == user_id
                and match.pending_bowler_number is not None
            ):
                cls._refresh_match_indexes(match)
                return match
        return None

    @classmethod
    def cleanup_match_cache(cls, match_id: str):
        """Frees in-memory caches for a finished or cancelled match."""
        cls.active_matches.pop(match_id, None)
        cls._drop_match_indexes(match_id)
        cls.cancel_turn_timer(match_id)
        cls._recent_innings_runs.pop(f"{match_id}_1", None)
        cls._recent_innings_runs.pop(f"{match_id}_2", None)
        cls._bot_human_bat_history.pop(match_id, None)
        cls._bot_human_bowl_history.pop(match_id, None)
        cls._bot_last_shot.pop(match_id, None)
        cls._last_prompt_msg_id.pop(match_id, None)
        cls._transient_msgs.pop(match_id, None)
        cls._in_flight_turns.discard(match_id)
        cls._last_busy_react_ts.pop(match_id, None)
        cls._bot_prompt_ready_at.pop(match_id, None)
        cls._warned_turn_keys.pop(match_id, None)
        MediaService.prune_caches()

    @classmethod
    def track_transient(cls, match_id: str, chat_id: Optional[int], msg: Any) -> None:
        """Records temporary reminders or typo hints so they auto-delete once the turn settles."""
        mid = getattr(msg, "message_id", None)
        if chat_id and isinstance(mid, int):
            bucket = cls._transient_msgs.setdefault(match_id, [])
            bucket.append((chat_id, mid))
            if len(bucket) > 12:
                del bucket[:-12]

    @staticmethod
    async def _safe_delete_message(bot: Optional[Bot], chat_id: Optional[int], message_id: Optional[int]) -> None:
        if bot and chat_id and isinstance(message_id, int):
            try:
                await bot.delete_message(chat_id=chat_id, message_id=message_id)
            except Exception:
                pass

    @classmethod
    async def cleanup_transients(cls, match_id: str, bot: Optional[Bot]) -> None:
        items = cls._transient_msgs.pop(match_id, [])
        if not bot or not items:
            return
        await asyncio.gather(*(cls._safe_delete_message(bot, cid, mid) for cid, mid in items))

    @classmethod
    async def _delete_last_prompt(cls, match_id: str, chat_id: Optional[int], bot: Optional[Bot]):
        msg_id = cls._last_prompt_msg_id.pop(match_id, None)
        await cls._safe_delete_message(bot, chat_id, msg_id)

    @classmethod
    async def ensure_recovered(cls) -> None:
        if not cls._recovered_once or not cls.active_matches:
            await cls.recover_active_matches()

    @classmethod
    async def recover_active_matches(cls):
        """Reloads any IN_PROGRESS matches from active_matches DB into memory after a restart."""
        cls._recovered_once = True
        matches_db = await db.load("active_matches")
        if not isinstance(matches_db, dict):
            return
        for mid, m_data in matches_db.items():
            if mid in cls.active_matches or not isinstance(m_data, dict):
                continue
            try:
                match = MatchState(**m_data)
                if match.status in (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK):
                    cls.active_matches[mid] = match
                    cls._refresh_match_indexes(match)
            except Exception:
                continue

    @classmethod
    async def purge_previous_match_data(cls, max_active_age_seconds: Optional[float] = 21600.0) -> Dict[str, int]:
        """
        Clears stored previous match archives, ball history, finished/stale active_matches
        leftovers, and legacy `recent_matches` blobs while keeping active games & stats.
        """
        cls._pending_balls.clear()
        summary = {"matches_cleared": 0, "balls_cleared": 0, "stale_active_cleared": 0, "stats_cleaned": 0}

        matches_db = await db.load("matches")
        if isinstance(matches_db, dict) and matches_db:
            summary["matches_cleared"] = len(matches_db)
            await db.save("matches", {})

        balls_db = await db.load("ball_history")
        if isinstance(balls_db, list) and balls_db:
            summary["balls_cleared"] = len(balls_db)
            await db.save("ball_history", [])
        elif isinstance(balls_db, dict) and balls_db:
            summary["balls_cleared"] = len(balls_db)
            await db.save("ball_history", [])

        active_db = await db.load("active_matches")
        if isinstance(active_db, dict) and active_db:
            live_statuses = {
                MatchStatus.IN_PROGRESS.value,
                MatchStatus.PAUSED.value,
                MatchStatus.INNINGS_BREAK.value,
            }
            now = time.time()
            cleaned_active = {}
            for mid, m in active_db.items():
                if not isinstance(m, dict) or m.get("status") not in live_statuses:
                    continue
                if max_active_age_seconds is not None:
                    ts = float(m.get("updated_at") or m.get("created_at") or 0.0)
                    if ts <= 0 or (now - ts) > max_active_age_seconds:
                        continue
                cleaned_active[mid] = m
            removed = len(active_db) - len(cleaned_active)
            if removed > 0:
                summary["stale_active_cleared"] = removed
                await db.save("active_matches", cleaned_active)

        stats_db = await db.load("statistics")
        if isinstance(stats_db, dict) and stats_db:
            dirty_stats = False
            for rec in stats_db.values():
                if isinstance(rec, dict) and "recent_matches" in rec:
                    rec.pop("recent_matches", None)
                    summary["stats_cleaned"] += 1
                    dirty_stats = True
            if dirty_stats:
                await db.save("statistics", stats_db)

        if hasattr(db, "_evict_tables"):
            db._evict_tables(["matches", "ball_history"])
        return summary

    @classmethod
    async def cleanup_match_db(cls, match_id: str, max_completed_matches: int = 20, max_completed_tournaments: int = 30):
        """
        Prunes finished match leftovers and old completed tournaments beyond retention
        limits so RAM and storage stay lean without retaining previous match logs.
        """
        cls._pending_balls.clear()

        tournaments_db = await db.load("tournaments")
        if isinstance(tournaments_db, dict):
            done_t_statuses = {"completed", "cancelled", "archived"}
            completed_t = [
                (tid, t.get("completed_at") or t.get("created_at") or 0.0)
                for tid, t in tournaments_db.items()
                if isinstance(t, dict) and t.get("status") in done_t_statuses
            ]
            if len(completed_t) > max_completed_tournaments:
                completed_t.sort(key=lambda item: item[1])
                pruned_tids = {tid for tid, _ in completed_t[:len(completed_t) - max_completed_tournaments]}
                for tid in pruned_tids:
                    tournaments_db.pop(tid, None)
                await db.save("tournaments", tournaments_db)

                teams_db = await db.load("teams")
                if isinstance(teams_db, dict) and any(tid in teams_db for tid in pruned_tids):
                    for tid in pruned_tids:
                        teams_db.pop(tid, None)
                    await db.save("teams", teams_db)

                parts_db = await db.load("participants")
                if isinstance(parts_db, list) and any(isinstance(p, dict) and p.get("tournament_id") in pruned_tids for p in parts_db):
                    filtered_parts = [p for p in parts_db if not (isinstance(p, dict) and p.get("tournament_id") in pruned_tids)]
                    await db.save("participants", filtered_parts)
        db.evict_cold_caches()
        cls.schedule_post_match_cleanup()

    @classmethod
    def schedule_post_match_cleanup(cls, delay_seconds: float = 5.0) -> None:
        """Schedule a coalesced RAM trim right after match completion instead of waiting minutes."""
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if cls._post_cleanup_task and not cls._post_cleanup_task.done():
            cls._post_cleanup_task.cancel()

        async def _worker() -> None:
            try:
                await asyncio.sleep(max(0.0, delay_seconds))
                from bot.services.system_metrics import perform_ram_cleanup

                perform_ram_cleanup(aggressive=False, render_idle_seconds=max(0.0, delay_seconds * 0.5))
            except asyncio.CancelledError:
                return
            except Exception as e:
                logger.debug(f"Post-match cleanup error: {e}")

        task = running_loop.create_task(_worker())
        cls._post_cleanup_task = task

        def _clear_ref(done_task: asyncio.Task) -> None:
            if cls._post_cleanup_task is done_task:
                cls._post_cleanup_task = None

        task.add_done_callback(_clear_ref)

    @classmethod
    def start_turn_timer(cls, match_id: str, role: str, bot: Bot, timeout_seconds: Optional[int] = None):
        cls.cancel_turn_timer(match_id)
        if timeout_seconds is None:
            cached_s = getattr(db, "_cache", {}).get("settings") if hasattr(db, "_cache") else None
            if isinstance(cached_s, dict) and cached_s.get("turn_timeout_seconds"):
                cls.TURN_TIMEOUT_SECONDS = max(15, min(300, int(cached_s["turn_timeout_seconds"])))
        timeout = timeout_seconds if timeout_seconds is not None else cls.TURN_TIMEOUT_SECONDS
        task = asyncio.create_task(cls._turn_timer_worker(match_id, role, bot, timeout))
        cls._turn_timers[match_id] = task

    @classmethod
    async def _turn_timer_worker(cls, match_id: str, role: str, bot: Bot, timeout_seconds: int):
        try:
            # Auto-Ping 15s before timeout (at 45s of a 60s turn)
            if timeout_seconds > 15:
                await asyncio.sleep(timeout_seconds - 15)
                sys_settings = await db.load("settings")
                if not sys_settings.get("bot_enabled", True):
                    return
                match_mid = await cls.get_match(match_id)
                if not match_mid or match_mid.status != MatchStatus.IN_PROGRESS:
                    return
                if role == "bowler" and match_mid.pending_bowler_number is not None:
                    return
                if role == "batsman" and match_mid.pending_bowler_number is None:
                    return

                if role == "bowler":
                    tag = format_user_tag(match_mid.current_bowler_id, match_mid.current_bowler_username)
                    if match_mid.current_bowler_id != BotPsychologyEngine.BOT_USER_ID:
                        try:
                            dm_rem = await bot.send_message(
                                chat_id=match_mid.current_bowler_id,
                                text=f"⏳ <b>15s left</b> to type your bowling number (<b>{match_mid.min_number}–{match_mid.max_number}</b>)!",
                                parse_mode="HTML"
                            )
                            cls.track_transient(match_id, match_mid.current_bowler_id, dm_rem)
                        except Exception:
                            pass
                        if match_mid.group_chat_id and match_mid.group_chat_id != match_mid.current_bowler_id:
                            try:
                                grp_rem = await bot.send_message(
                                    chat_id=match_mid.group_chat_id,
                                    text=f"⏳ {tag} — <b>15s left</b> to bowl in DM!",
                                    parse_mode="HTML"
                                )
                                cls.track_transient(match_id, match_mid.group_chat_id, grp_rem)
                            except Exception:
                                pass
                else:
                    tag = format_user_tag(match_mid.current_batsman_id, match_mid.current_batsman_username)
                    if match_mid.group_chat_id and match_mid.current_batsman_id != BotPsychologyEngine.BOT_USER_ID:
                        try:
                            bat_rem = await bot.send_message(
                                chat_id=match_mid.group_chat_id,
                                text=f"⏳ {tag} — <b>15s left</b> to bat!",
                                parse_mode="HTML"
                            )
                            cls.track_transient(match_id, match_mid.group_chat_id, bat_rem)
                        except Exception:
                            pass
                await asyncio.sleep(15)
            else:
                await asyncio.sleep(timeout_seconds)

            sys_settings = await db.load("settings")
            if not sys_settings.get("bot_enabled", True):
                return
            match = await cls.get_match(match_id)
            if not match or match.status != MatchStatus.IN_PROGRESS:
                return

            # Ensure we are still waiting on this exact role
            if role == "bowler" and match.pending_bowler_number is not None:
                return
            if role == "batsman" and match.pending_bowler_number is None:
                return

            old_innings = match.current_innings
            res = GameEngine.apply_turn_timeout_penalty(match, role)
            if not res.get("applied"):
                return

            await cls.cleanup_transients(match_id, bot)
            await cls.save_match(match)

            offender_id = res["offender_id"]
            offender = res["offender_username"]
            offender_tag = format_user_tag(offender_id, offender)
            warnings = res["warnings"]
            delta_str = "+6 runs to batsman" if res["runs_delta"] > 0 else "-6 runs penalty"

            if match.group_chat_id:
                warn_text = (
                    f"⏱️ <b>TURN TIMEOUT ({timeout_seconds}s)!</b>\n"
                    f"⚠️ Warning <b>{warnings}/3</b> for {role.title()} {offender_tag} ({delta_str})\n"
                )
                if res.get("needs_appointment"):
                    warn_text += (
                        f"🛑 {offender_tag} dismissed after 3 warnings! "
                        f"Host/Captain: <code>/appoint_bowler @username</code>"
                    )
                elif res["dismissed"] and role == "bowler" and match.is_solo_rotation:
                    bowl_tag = format_user_tag(match.current_bowler_id, match.current_bowler_username)
                    warn_text += f"🔄 {offender_tag} skipped! Next bowler: {bowl_tag}"
                elif res["dismissed"] and role == "batsman":
                    warn_text += f"💥 {offender_tag} is <b>AUTO-OUT</b> after 3 warnings!"
                    if match.is_solo_rotation and match.status == MatchStatus.IN_PROGRESS:
                        bat_tag = format_user_tag(match.current_batsman_id, match.current_batsman_username)
                        bowl_tag = format_user_tag(match.current_bowler_id, match.current_bowler_username)
                        warn_text += f"\n🏏 Next: {bat_tag} | 🎯 Bowler: {bowl_tag}"

                try:
                    await bot.send_message(chat_id=match.group_chat_id, text=warn_text, parse_mode="HTML")
                except Exception as e:
                    logger.error(f"Failed to send timeout warning: {e}")

                await cls._refresh_group_scoreboard(match, bot)

            # Auto Super Over on Tie (when batsman dismissed on 3rd warning with scores level)
            if match.status == MatchStatus.TIED and not match.is_super_over:
                if GameEngine.start_super_over(match):
                    await cls.save_match(match)
                    if match.group_chat_id:
                        try:
                            bat_tag = format_user_tag(match.current_batsman_id, match.current_batsman_username)
                            bowl_tag = format_user_tag(match.current_bowler_id, match.current_bowler_username)
                            await bot.send_message(
                                chat_id=match.group_chat_id,
                                text=(
                                    f"🔥 <b>MATCH TIED — SUPER OVER!</b>\n"
                                    f"⚔️ 1 Over (6 Balls) per side\n"
                                    f"🏏 Bat 1st: {bat_tag} • 🎯 Bowl 1st: {bowl_tag}"
                                ),
                                parse_mode="HTML"
                            )
                        except Exception:
                            pass
                    await cls.prompt_bowler(match, bot)
                    return

            # Handle match completion
            if match.status in [MatchStatus.COMPLETED, MatchStatus.TIED]:
                cls.cleanup_match_cache(match.match_id)
                await StatsService.update_match_stats(match)
                await cls.cleanup_match_db(match.match_id)
                if match.group_chat_id:
                    res_clean = html.escape((match.result_text or "").replace("@", ""), quote=False)
                    if match.status == MatchStatus.TIED or not match.winner_id:
                        over_msg = (
                            f"🏁 <b>MATCH OVER</b>\n"
                            f"🤝 <b>Match Tied!</b>\n"
                            f"📝 {res_clean}"
                        )
                    else:
                        winner_tag = format_user_tag(match.winner_id, match.winner_username or "Winner")
                        over_msg = (
                            f"🏁 <b>MATCH OVER</b>\n"
                            f"🏆 <b>Winner:</b> {winner_tag}\n"
                            f"📝 {res_clean}"
                        )
                    try:
                        await bot.send_message(
                            chat_id=match.group_chat_id,
                            text=over_msg,
                            parse_mode="HTML"
                        )
                    except Exception:
                        pass
                if match.tournament_id:
                    await cls.handle_tournament_match_completion(match, bot)
                return

            # If paused waiting for host/captain appointment, stop here
            if match.status == MatchStatus.PAUSED:
                return

            # Handle innings switch if batsman got auto-out in 1st innings
            if match.current_innings != old_innings and match.group_chat_id:
                bat_tag = format_user_tag(match.current_batsman_id, match.current_batsman_username)
                bowl_tag = format_user_tag(match.current_bowler_id, match.current_bowler_username)
                break_text = (
                    f"🔔 <b>INNINGS BREAK</b> • 1st Inn: <b>{match.first_innings.runs}/{match.first_innings.wickets}</b>\n"
                    f"🎯 <b>Target:</b> {match.target} runs\n"
                    f"🏏 Bat: {bat_tag} • 🎯 Bowl: {bowl_tag}"
                )
                try:
                    await cls._send_chase_target_card(bot, match, break_text)
                    await MediaService.send_video_or_animation(bot, match.group_chat_id, "batters_enter", "🏏 <b>2nd Innings Begins!</b>")
                except Exception:
                    try:
                        await MediaService.send_video_or_animation(bot, match.group_chat_id, "batters_enter", break_text)
                    except Exception:
                        pass

            # Continue turn
            if role == "batsman" and not res["dismissed"]:
                # Bowler's pending delivery is still locked; re-prompt batsman & restart batsman timer
                await cls.prompt_batsman_in_group(match, bot)
            else:
                await cls.prompt_bowler(match, bot)

        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Error in turn timer worker for {match_id}: {e}")

    @classmethod
    async def _send_chase_target_card(cls, bot: Bot, match: MatchState, caption: str) -> Optional[Message]:
        """Renders & sends the 720p Innings Break / Chase Target card with cached avatars."""
        from game_engine.scoreboard_image import ScoreboardImageGenerator
        def_id = match.first_innings.batsman_id if match.first_innings else 0
        av_def, av_ch = await asyncio.gather(
            MediaService.get_user_avatar_bytes(bot, def_id),
            MediaService.get_user_avatar_bytes(bot, match.current_batsman_id),
        )
        chase_bytes = await asyncio.to_thread(
            ScoreboardImageGenerator.render_chase_target_card,
            match,
            {def_id: av_def, match.current_batsman_id: av_ch},
        )
        return await MediaService.send_generated_image(
            bot, match.group_chat_id, chase_bytes, "chase_target.jpg", caption
        )

    @classmethod
    async def _refresh_group_scoreboard(cls, match: MatchState, bot: Bot):
        if not match.group_chat_id:
            return
        sb_text = ScoreboardFormatter.format_live_scoreboard(match)
        if match.group_scoreboard_msg_id:
            try:
                await bot.edit_message_text(
                    chat_id=match.group_chat_id,
                    message_id=match.group_scoreboard_msg_id,
                    text=sb_text,
                    parse_mode="HTML"
                )
                return
            except Exception as e:
                if "message is not modified" in str(e).lower():
                    return
        try:
            new_sb = await bot.send_message(chat_id=match.group_chat_id, text=sb_text, parse_mode="HTML")
            if new_sb and isinstance(getattr(new_sb, "message_id", None), int):
                match.group_scoreboard_msg_id = new_sb.message_id
                await cls.save_match(match)
        except Exception:
            pass

    @classmethod
    async def get_match(cls, match_id: str) -> Optional[MatchState]:
        if match_id in cls.active_matches:
            return cls.active_matches[match_id]

        matches_db = await db.load("active_matches")
        if isinstance(matches_db, dict) and match_id in matches_db:
            match = MatchState(**matches_db[match_id])
            if match.status in (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK):
                cls.active_matches[match_id] = match
                cls._refresh_match_indexes(match)
            return match
        return None

    @classmethod
    async def save_match(cls, match: MatchState, flush_disk: bool = True):
        is_active = match.status in (MatchStatus.IN_PROGRESS, MatchStatus.PAUSED, MatchStatus.INNINGS_BREAK)
        if is_active:
            cls.active_matches[match.match_id] = match
            cls._refresh_match_indexes(match)
        else:
            cls.active_matches.pop(match.match_id, None)
            cls._drop_match_indexes(match.match_id)
        if flush_disk:
            active_db = await db.load("active_matches")
            if is_active:
                active_db[match.match_id] = match.model_dump()
                await db.save("active_matches", active_db)
            elif isinstance(active_db, dict) and match.match_id in active_db:
                del active_db[match.match_id]
                await db.save("active_matches", active_db)

    @classmethod
    async def start_new_match(
        cls,
        match_id: str,
        player1_id: int,
        player1_username: str,
        player2_id: int,
        player2_username: str,
        group_chat_id: int,
        bot: Bot,
        tournament_id: Optional[str] = None,
        round_name: str = "Round 1",
        max_balls: int = 36,
        wickets: int = 1,
        mode: str = "host",
        min_number: int = 0,
        max_number: int = 6,
        team1_name: Optional[str] = None,
        team2_name: Optional[str] = None,
        team1_members: Optional[List[Dict[str, Any]]] = None,
        team2_members: Optional[List[Dict[str, Any]]] = None,
    ) -> MatchState:
        match = GameEngine.create_match(
            match_id=match_id,
            player1_id=player1_id,
            player1_username=player1_username,
            player2_id=player2_id,
            player2_username=player2_username,
            tournament_id=tournament_id,
            round_name=round_name,
            group_chat_id=group_chat_id,
            max_balls=max_balls,
            wickets_per_innings=wickets,
            mode=mode,
            min_number=min_number,
            max_number=max_number,
            team1_name=team1_name,
            team2_name=team2_name,
            team1_members=team1_members,
            team2_members=team2_members,
        )

        _, av1, av2 = await asyncio.gather(
            cls.save_match(match),
            MediaService.get_user_avatar_bytes(bot, match.player1_id),
            MediaService.get_user_avatar_bytes(bot, match.player2_id),
        )

        # 1. Send clean AI Arena / VS Match Start graphic + caption (zero Ball-0 scorecard spam)
        try:
            from game_engine.scoreboard_image import ScoreboardImageGenerator
            p1_clean = html.escape(match.player1_username.lstrip("@"), quote=False)
            p2_clean = html.escape(match.player2_username.lstrip("@"), quote=False)
            t1_label = html.escape(match.team1_name, quote=False) if match.team1_name else p1_clean
            t2_label = html.escape(match.team2_name, quote=False) if match.team2_name else p2_clean
            bat_clean = html.escape(match.current_batsman_username.lstrip("@"), quote=False)
            bowl_clean = html.escape(match.current_bowler_username.lstrip("@"), quote=False)
            is_bot_match = (match.player1_id < 0 or match.player2_id < 0)
            if is_bot_match:
                human_av = av2 if match.player1_id < 0 else av1
                start_bytes = await asyncio.to_thread(
                    ScoreboardImageGenerator.render_bot_challenge_card,
                    match,
                    human_av,
                )
                start_fname = "bot_challenge.jpg"
            else:
                start_bytes = await asyncio.to_thread(
                    ScoreboardImageGenerator.render_versus_card,
                    match,
                    {match.player1_id: av1, match.player2_id: av2},
                )
                start_fname = "match_vs.jpg"
            vs_caption = (
                f"⚔️ <b>{t1_label}</b> vs <b>{t2_label}</b> ({html.escape(match.round_name, quote=False)})\n"
                f"🏏 Batting 1st: <b>{bat_clean}</b> • 🎯 Bowling 1st: <b>{bowl_clean}</b>\n"
                f"<i>Use /score anytime for the live card.</i>"
            )
            await MediaService.send_generated_image(
                bot, group_chat_id, start_bytes, start_fname, vs_caption,
            )
        except Exception as e:
            logger.warning(f"VS match start image fallback: {e}")

        # 2. Prompt the first bowler (or auto-bowl if Bot is bowling)
        await cls.prompt_bowler(match, bot)

        return match

    @staticmethod
    def _get_bot_username(bot: Bot) -> str:
        me = getattr(bot, "_me", None)
        uname = getattr(me, "username", None) if me else None
        if isinstance(uname, str) and uname:
            return uname
        return settings.BOT_USERNAME

    @classmethod
    async def prompt_bowler(cls, match: MatchState, bot: Bot):
        """
        If Bot is bowling: uses BotPsychologyEngine to choose & deliver immediately.
        If Human is bowling: sends private DM prompt (typed-only) + group 'Go to Bot DM' URL button.
        """
        bowler_id = match.current_bowler_id
        current_inn = match.second_innings if match.current_innings == 2 else match.first_innings

        if bowler_id == BotPsychologyEngine.BOT_USER_ID:
            human_bat_hist = cls._bot_human_bat_history.get(match.match_id, [])
            bot_num = BotPsychologyEngine.choose_bowling_number(
                human_bat_history=human_bat_hist,
                human_runs=current_inn.runs if current_inn else 0,
                balls_played=current_inn.balls if current_inn else 0,
                innings_num=match.current_innings,
                target=match.target,
                max_balls=match.max_balls,
                min_num=match.min_number,
                max_num=match.max_number
            )
            await cls.handle_bowler_delivery(match.match_id, bowler_id, bot_num, bot, _internal_ai=True)
            return

        score_info = f"{current_inn.runs}/{current_inn.wickets} (Ball {current_inn.balls + 1})" if current_inn else "0/0"
        bat_clean = html.escape(match.current_batsman_username.lstrip("@"), quote=False)
        if match.is_solo_rotation:
            header_line = f"🏆 Solo Arena ({len(match.solo_roster)} Players)"
            score_line = f"📊 Bat: {current_inn.runs if current_inn else 0} ({current_inn.balls if current_inn else 0}b) • Ov {match.solo_completed_overs}.{match.solo_over_balls}"
        else:
            p1_esc = html.escape(match.player1_username.lstrip("@"), quote=False)
            p2_esc = html.escape(match.player2_username.lstrip("@"), quote=False)
            header_line = f"⚔️ {p1_esc} vs {p2_esc}"
            score_line = f"📊 Inn {match.current_innings}: {score_info}"
        dm_text = (
            f"🎯 <b>YOUR TURN TO BOWL</b>\n"
            f"{header_line}\n"
            f"🏏 Facing: <b>{bat_clean}</b> • {score_line}\n"
            f"Type <b>{match.min_number}–{match.max_number}</b> here (secret, 60s)"
        )

        async def _send_dm() -> None:
            try:
                await bot.send_message(chat_id=bowler_id, text=dm_text, parse_mode="HTML")
            except Exception as e:
                from bot.services.media_service import MediaService

                MediaService.invalidate_dm_verified(bot, bowler_id)
                logger.warning(f"Could not send private message to bowler {bowler_id}: {e}. Bowler must /start the bot.")

        async def _send_group_prompt() -> None:
            if not (match.group_chat_id and match.group_chat_id != bowler_id):
                return
            bot_uname = cls._get_bot_username(bot)
            bowl_tag = format_user_tag(bowler_id, match.current_bowler_username)
            try:
                p_msg = await MediaService.send_video_or_animation(
                    bot=bot,
                    chat_id=match.group_chat_id,
                    video_key="bowler_turn",
                    caption=f"🎯 {bowl_tag}, bowl in DM (<b>{match.min_number}–{match.max_number}</b>) • ⏱️ 60s",
                    reply_markup=get_go_to_dm_keyboard(bot_uname),
                )
                if p_msg and isinstance(getattr(p_msg, "message_id", None), int):
                    cls._last_prompt_msg_id[match.match_id] = p_msg.message_id
            except Exception as e:
                logger.error(f"Failed to send Go-to-DM prompt in group: {e}")

        # Unlock in-flight turn guard right before prompting human bowler so replies after seeing prompt are never dropped
        cls._in_flight_turns.discard(match.match_id)
        tasks = [_send_dm()]
        if match.group_chat_id and match.group_chat_id != bowler_id:
            tasks.append(cls._delete_last_prompt(match.match_id, match.group_chat_id, bot))
            tasks.append(_send_group_prompt())
        await asyncio.gather(*tasks, return_exceptions=True)

        cls.start_turn_timer(match.match_id, "bowler", bot)

    @classmethod
    async def prompt_batsman_in_group(cls, match: MatchState, bot: Bot):
        batsman_id = match.current_batsman_id
        current_inn = match.second_innings if match.current_innings == 2 else match.first_innings

        if batsman_id == BotPsychologyEngine.BOT_USER_ID:
            human_bowl_hist = cls._bot_human_bowl_history.get(match.match_id, [])
            last_bot_shot = cls._bot_last_shot.get(match.match_id)
            bot_num = BotPsychologyEngine.choose_batting_number(
                human_bowl_history=human_bowl_hist,
                bot_runs=current_inn.runs if current_inn else 0,
                balls_played=current_inn.balls if current_inn else 0,
                innings_num=match.current_innings,
                target=match.target,
                max_balls=match.max_balls,
                last_bot_shot=last_bot_shot,
                min_num=match.min_number,
                max_num=match.max_number
            )
            cls._bot_last_shot[match.match_id] = bot_num
            await cls.handle_batsman_shot(match.match_id, batsman_id, bot_num, bot, _internal_ai=True)
            return

        if match.group_chat_id:
            bat_tag = format_user_tag(batsman_id, match.current_batsman_username)
            group_prompt = f"🏏 {bat_tag}, play your shot (<b>{match.min_number}–{match.max_number}</b>) • ⏱️ 60s"

            async def _send_bat_prompt() -> None:
                try:
                    p_msg = await bot.send_message(
                        chat_id=match.group_chat_id,
                        text=group_prompt,
                        parse_mode="HTML"
                    )
                    if p_msg and isinstance(getattr(p_msg, "message_id", None), int):
                        cls._last_prompt_msg_id[match.match_id] = p_msg.message_id
                except Exception as e:
                    logger.error(f"Failed to send batting prompt to group: {e}")

            # Unlock turn guard right before prompting human batsman so fast replies to the prompt always register
            cls._in_flight_turns.discard(match.match_id)
            await asyncio.gather(
                cls._delete_last_prompt(match.match_id, match.group_chat_id, bot),
                _send_bat_prompt(),
                return_exceptions=True,
            )
        cls.start_turn_timer(match.match_id, "batsman", bot)

    @classmethod
    async def handle_bowler_delivery(
        cls,
        match_id: str,
        bowler_id: int,
        number: int,
        bot: Bot,
        source_message: Optional[Message] = None,
        _internal_ai: bool = False,
    ) -> Tuple[bool, str]:
        match = await cls.get_match(match_id)
        if not match:
            return False, "Match not found."
        if not _internal_ai and not await cls._try_enter_turn(match, bowler_id, source_message):
            return False, ""
        try:
            return await cls._process_bowler_delivery(match, bowler_id, number, bot, source_message)
        except Exception as e:
            logger.error(f"Recovering from delivery error in {match_id}: {e}", exc_info=True)
            try:
                await cls._ensure_turn_watchdog(match, bot)
            except Exception:
                pass
            return False, "Temporary error while processing delivery; your turn timer is active."
        finally:
            if not _internal_ai:
                cls._in_flight_turns.discard(match_id)

    @classmethod
    async def _process_bowler_delivery(
        cls,
        match: MatchState,
        bowler_id: int,
        number: int,
        bot: Bot,
        source_message: Optional[Message] = None,
    ) -> Tuple[bool, str]:
        match_id = match.match_id
        success, msg = GameEngine.record_bowler_choice(match, bowler_id, number)
        if not success:
            return False, msg
        cls._warned_turn_keys.pop(match_id, None)

        if bowler_id != BotPsychologyEngine.BOT_USER_ID and (
            match.player1_id == BotPsychologyEngine.BOT_USER_ID or match.player2_id == BotPsychologyEngine.BOT_USER_ID
        ):
            cls._bot_human_bowl_history.setdefault(match_id, []).append(number)

        cls.cancel_turn_timer(match_id)
        await cls.save_match(match, flush_disk=False)

        bat_clean = html.escape(match.current_batsman_username.lstrip("@"), quote=False)
        is_vs_bot = (match.current_batsman_id == BotPsychologyEngine.BOT_USER_ID)
        confirm_text = (
            f"🔒 Bowled <b>{number}</b> — @HandCricketAI batting..."
            if is_vs_bot
            else f"🔒 Bowled <b>{number}</b>! Waiting for <b>{bat_clean}</b> to bat."
        )

        async def _safe_reply_dm() -> None:
            if source_message is None:
                return
            try:
                await source_message.reply(confirm_text, parse_mode="HTML")
            except Exception as e:
                logger.debug(f"Could not reply to DM delivery message: {e}")

        if is_vs_bot:
            pre_ops = [cls.cleanup_transients(match_id, bot)]
            if source_message is not None:
                pre_ops.append(cls.react_positive(source_message))
                pre_ops.append(_safe_reply_dm())
            await asyncio.gather(*pre_ops, return_exceptions=True)
            await cls.prompt_batsman_in_group(match, bot)
        else:
            concurrent_ops = [
                cls.cleanup_transients(match_id, bot),
                cls.prompt_batsman_in_group(match, bot),
            ]
            if source_message is not None:
                concurrent_ops.append(cls.react_positive(source_message))
                concurrent_ops.append(_safe_reply_dm())
            await asyncio.gather(*concurrent_ops, return_exceptions=True)

        await cls._ensure_turn_watchdog(match, bot)
        return True, f"🔒 Bowled <b>{number}</b>! Waiting for <b>{bat_clean}</b> to bat."

    _RUN_VIDEO_KEYS: Dict[int, str] = {0: "dot", 1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6"}

    @classmethod
    async def _send_ball_outcome(cls, match: MatchState, ball: Any, recent: list, prev_part: int, is_match_end: bool, bot: Bot) -> None:
        if not match.group_chat_id:
            return
        ball_text = ScoreboardFormatter.format_ball_result(ball, match, recent_runs=recent)
        prev_runs = ball.current_score - (0 if ball.is_wicket else ball.runs_scored)
        inn_after = match.second_innings if ball.innings_num == 2 else match.first_innings
        new_part = inn_after.partnership_runs if inn_after else 0
        part_balls = inn_after.partnership_balls if inn_after else 0
        hit_hundred = (not ball.is_wicket) and (prev_runs < 100 <= ball.current_score)
        hit_fifty = (not ball.is_wicket) and (prev_runs < 50 <= ball.current_score)
        stand_milestone = next(
            (m for m in (25, 50, 75, 100, 150, 200) if not ball.is_wicket and prev_part < m <= new_part),
            None,
        )
        try:
            if ball.is_wicket:
                await MediaService.send_video_or_animation(bot, match.group_chat_id, "out", ball_text)
            elif hit_hundred or hit_fifty:
                from game_engine.scoreboard_image import ScoreboardImageGenerator
                vkey = "100" if hit_hundred else "50"
                m_title = "💯 CENTURY!" if hit_hundred else "🔥 HALF-CENTURY!"
                m_file = "milestone_100.jpg" if hit_hundred else "milestone_50.jpg"
                m_cap = (
                    f"👑 <b>CENTURY!</b> {html.escape(ball.batsman_username.lstrip('@'), quote=False)} reaches <b>{ball.current_score}*</b>!"
                    if hit_hundred
                    else f"🔥 <b>FIFTY!</b> {html.escape(ball.batsman_username.lstrip('@'), quote=False)} reaches <b>{ball.current_score}*</b>!"
                )
                _, av = await asyncio.gather(
                    MediaService.send_video_or_animation(bot, match.group_chat_id, vkey, ball_text),
                    MediaService.get_user_avatar_bytes(bot, ball.batsman_id),
                )
                try:
                    ms_bytes = await asyncio.to_thread(
                        ScoreboardImageGenerator.render_milestone_card,
                        ball.batsman_username, m_title, f"{ball.current_score}* ({ball.ball_number} balls)", av,
                    )
                    await MediaService.send_generated_image(bot, match.group_chat_id, ms_bytes, m_file, m_cap)
                except Exception:
                    pass
            else:
                vkey = cls._RUN_VIDEO_KEYS.get(ball.runs_scored)
                if vkey:
                    await MediaService.send_video_or_animation(bot, match.group_chat_id, vkey, ball_text)
                else:
                    await bot.send_message(chat_id=match.group_chat_id, text=ball_text, parse_mode="HTML")

            if stand_milestone and not is_match_end and not (hit_hundred or hit_fifty):
                bat_tag = format_user_tag(ball.batsman_id, ball.batsman_username)
                await MediaService.send_video_or_animation(
                    bot,
                    match.group_chat_id,
                    "partnership",
                    f"🤝 <b>{stand_milestone}-RUN PARTNERSHIP!</b>\n🏏 {bat_tag} powers the unbroken stand to <b>{new_part}*</b> ({part_balls}b)!",
                )
        except Exception as e:
            logger.error(f"Failed to announce ball result: {e}")

    @classmethod
    async def handle_batsman_shot(
        cls,
        match_id: str,
        batsman_id: int,
        number: int,
        bot: Bot,
        source_message: Optional[Message] = None,
        _internal_ai: bool = False,
    ) -> Tuple[bool, str]:
        match = await cls.get_match(match_id)
        if not match:
            return False, "Match not found."
        if not _internal_ai and not await cls._try_enter_turn(match, batsman_id, source_message):
            return False, ""
        try:
            return await cls._process_batsman_shot(match, batsman_id, number, bot, source_message)
        except Exception as e:
            logger.error(f"Recovering from batsman turn error in {match_id}: {e}", exc_info=True)
            try:
                await cls._ensure_turn_watchdog(match, bot)
            except Exception:
                pass
            return False, "Temporary error while processing shot; resuming match."
        finally:
            if not _internal_ai:
                cls._in_flight_turns.discard(match_id)

    @classmethod
    async def _process_batsman_shot(
        cls,
        match: MatchState,
        batsman_id: int,
        number: int,
        bot: Bot,
        source_message: Optional[Message] = None,
    ) -> Tuple[bool, str]:
        match_id = match.match_id
        old_innings = match.current_innings
        prev_bat_id = match.current_batsman_id
        prev_bat_uname = match.current_batsman_username
        prev_bowl_id = match.current_bowler_id
        prev_completed_overs = match.solo_completed_overs
        inn_before = match.second_innings if match.current_innings == 2 else match.first_innings
        prev_part = inn_before.partnership_runs if inn_before else 0

        success, msg, ball = GameEngine.record_batsman_choice(match, batsman_id, number)
        if not success:
            return False, msg
        cls._warned_turn_keys.pop(match_id, None)

        if batsman_id != BotPsychologyEngine.BOT_USER_ID and (
            match.player1_id == BotPsychologyEngine.BOT_USER_ID or match.player2_id == BotPsychologyEngine.BOT_USER_ID
        ):
            cls._bot_human_bat_history.setdefault(match_id, []).append(number)

        cls.cancel_turn_timer(match_id)

        # Update in-memory match cache immediately; disk flush occurs on over/innings/match end
        is_over_end = (
            (match.solo_completed_overs > prev_completed_overs)
            if match.is_solo_rotation
            else (ball.ball_number > 0 and ball.ball_number % 6 == 0)
        )
        is_innings_break = (match.current_innings != old_innings)
        is_match_end = (match.status in [MatchStatus.COMPLETED, MatchStatus.TIED])
        should_flush = is_over_end or is_innings_break or is_match_end
        await cls.save_match(match, flush_disk=False)

        # Track recent runs for achievement commentary (e.g. hat-trick of sixes)
        inn_key = f"{match.match_id}_{ball.innings_num}"
        recent = cls._recent_innings_runs.setdefault(inn_key, [])
        if not ball.is_wicket:
            recent.append(ball.runs_scored)
        else:
            recent.clear()

        async def _persist_if_needed() -> None:
            if not should_flush:
                return
            try:
                await cls.save_match(match, flush_disk=True)
            except Exception as e:
                logger.warning(f"Non-fatal match persistence hiccup for {match_id}: {e}")

        inn_obj = (match.first_innings if ball.innings_num == 1 else match.second_innings) if (is_over_end and not is_innings_break and not is_match_end) else None

        # Wave 1: Execute cleanup, prompt deletion, DB flush, emoji reaction, ball clip & over avatar fetch concurrently
        wave1: list = [
            cls.cleanup_transients(match_id, bot),
            _persist_if_needed(),
        ]
        if source_message is not None:
            wave1.append(cls.react_positive(source_message))
        if match.group_chat_id:
            wave1.append(cls._delete_last_prompt(match.match_id, match.group_chat_id, bot))
            wave1.append(cls._send_ball_outcome(match, ball, recent, prev_part, is_match_end, bot))
        need_over_av = bool(match.group_chat_id and inn_obj is not None)
        if need_over_av:
            wave1.append(MediaService.get_user_avatar_bytes(bot, inn_obj.batsman_id))

        wave1_res = await asyncio.gather(*wave1, return_exceptions=True)
        raw_av = wave1_res[-1] if (need_over_av and wave1_res) else None
        bat_av = None if isinstance(raw_av, BaseException) else raw_av

        # 2. Post Over Scoreboard image at end of over (compact caption + Solo rotation folded in)
        if match.group_chat_id:
            solo_note = None
            if match.is_solo_rotation and not is_match_end:
                bat_tag = format_user_tag(match.current_batsman_id, match.current_batsman_username)
                bowl_tag = format_user_tag(match.current_bowler_id, match.current_bowler_username)
                if ball.is_wicket:
                    out_st = match.solo_player_stats.get(str(prev_bat_id), {})
                    prev_clean = html.escape(prev_bat_uname.lstrip("@"), quote=False)
                    out_line = f"🔄 <b>{prev_clean}</b> out ({out_st.get('runs', ball.current_score)} off {out_st.get('balls', ball.ball_number)}b)"
                    if is_over_end:
                        solo_note = f"{out_line}\n🏏 Bat: {bat_tag} • 🎯 Bowl: {bowl_tag}"
                    elif prev_bowl_id != match.current_bowler_id:
                        rem = 6 - match.solo_over_balls
                        solo_note = f"{out_line}\n🏏 Bat: {bat_tag} • 🎯 {bowl_tag} takes over ({rem}b left)"
                    else:
                        rem = 6 - match.solo_over_balls
                        solo_note = f"{out_line}\n🏏 Bat: {bat_tag} • 🎯 {bowl_tag} continues ({rem}b left)"
                elif is_over_end:
                    solo_note = f"🔄 Next Over • Bat: {bat_tag} • Bowl: {bowl_tag}"

            if not is_match_end and (is_over_end or is_innings_break):
                sb_text = ScoreboardFormatter.format_live_scoreboard(match)
                try:
                    if is_over_end and not is_innings_break and inn_obj:
                        from game_engine.scoreboard_image import ScoreboardImageGenerator
                        over_bytes = await asyncio.to_thread(
                            ScoreboardImageGenerator.render_over_card,
                            match,
                            inn_obj,
                            None,
                            {inn_obj.batsman_id: bat_av},
                        )
                        over_cap = ScoreboardFormatter.format_over_caption(match, inn_obj, solo_note=solo_note)
                        new_sb = await MediaService.send_generated_image(
                            bot, match.group_chat_id, over_bytes, "over_summary.jpg", over_cap
                        )
                    else:
                        new_sb = await cls._send_chase_target_card(bot, match, sb_text)
                    if new_sb and isinstance(getattr(new_sb, "message_id", None), int):
                        match.group_scoreboard_msg_id = new_sb.message_id
                        await cls.save_match(match, flush_disk=False)
                except Exception as e:
                    logger.error(f"Over scoreboard error, falling back to text: {e}")
                    try:
                        await bot.send_message(chat_id=match.group_chat_id, text=sb_text, parse_mode="HTML")
                    except Exception:
                        pass
            elif solo_note:
                # Mid-over wicket in Solo Rotation (over-end rotation is already in over_summary.jpg caption)
                try:
                    await bot.send_message(
                        chat_id=match.group_chat_id,
                        text=solo_note,
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

        # 3. Auto Super Over on Tie!
        if match.status == MatchStatus.TIED and not match.is_super_over:
            pre1, pre2 = match.first_innings, match.second_innings
            tied_summary = f"{pre1.runs}/{pre1.wickets} vs {pre2.runs}/{pre2.wickets}" if (pre1 and pre2) else None
            if GameEngine.start_super_over(match):
                await cls.save_match(match)
                if match.group_chat_id:
                    bat_tag = format_user_tag(match.current_batsman_id, match.current_batsman_username)
                    bowl_tag = format_user_tag(match.current_bowler_id, match.current_bowler_username)
                    so_text = (
                        f"🔥 <b>MATCH TIED — SUPER OVER!</b>\n"
                        f"⚔️ 1 Over (6 Balls) per side\n"
                        f"🏏 Bat 1st: {bat_tag} • 🎯 Bowl 1st: {bowl_tag}"
                    )
                    try:
                        from game_engine.scoreboard_image import ScoreboardImageGenerator
                        av_b1, av_b2 = await asyncio.gather(
                            MediaService.get_user_avatar_bytes(bot, match.current_batsman_id),
                            MediaService.get_user_avatar_bytes(bot, match.current_bowler_id),
                        )
                        so_bytes = await asyncio.to_thread(
                            ScoreboardImageGenerator.render_super_over_card,
                            match,
                            tied_summary,
                            {match.current_batsman_id: av_b1, match.current_bowler_id: av_b2},
                        )
                        await MediaService.send_generated_image(
                            bot, match.group_chat_id, so_bytes, "super_over.jpg", so_text
                        )
                    except Exception:
                        try:
                            await bot.send_message(chat_id=match.group_chat_id, text=so_text, parse_mode="HTML")
                        except Exception:
                            pass
                await cls.prompt_bowler(match, bot)
                await cls._ensure_turn_watchdog(match, bot)
                return True, "Super Over started!"

        # 4. Check if Match Completed
        if match.status in [MatchStatus.COMPLETED, MatchStatus.TIED]:
            cls.cleanup_match_cache(match.match_id)
            summary_text = ScoreboardFormatter.format_match_summary(match)
            match_caption = ScoreboardFormatter.format_match_caption(match)

            if match.group_chat_id:
                avatar_ids = (
                    [int(p["user_id"]) for p in list(match.solo_player_stats.values())[:4]]
                    if match.is_solo_rotation and match.solo_player_stats
                    else [match.player1_id, match.player2_id]
                )

                async def _send_match_over_clip() -> None:
                    try:
                        await MediaService.send_video_or_animation(
                            bot, match.group_chat_id, "match_over", "🏁 <b>MATCH OVER!</b>"
                        )
                    except Exception:
                        pass

                _, _, _, *av_list = await asyncio.gather(
                    StatsService.update_match_stats(match),
                    cls.cleanup_match_db(match.match_id),
                    _send_match_over_clip(),
                    *(MediaService.get_user_avatar_bytes(bot, uid) for uid in avatar_ids),
                )
                try:
                    from game_engine.scoreboard_image import ScoreboardImageGenerator
                    from bot.keyboards.game_keyboards import get_match_end_keyboard
                    avatars_map = dict(zip(avatar_ids, av_list))
                    card_bytes = await asyncio.to_thread(ScoreboardImageGenerator.render_match_card, match, avatars_map)
                    await MediaService.send_generated_image(
                        bot,
                        match.group_chat_id,
                        card_bytes,
                        "match_scorecard.jpg",
                        match_caption,
                        reply_markup=get_match_end_keyboard()
                    )
                except Exception as e:
                    logger.error(f"Match scorecard error, falling back to text: {e}")
                    try:
                        await bot.send_message(chat_id=match.group_chat_id, text=summary_text, parse_mode="HTML")
                    except Exception:
                        pass
            else:
                await asyncio.gather(
                    StatsService.update_match_stats(match),
                    cls.cleanup_match_db(match.match_id),
                )

            # If this is part of a solo tournament, progress tournament automatically!
            if match.tournament_id:
                await cls.handle_tournament_match_completion(match, bot)

            return True, "Match completed!"

        # 5. Check if Innings Break occurred -> keep order: break banner BEFORE next bowler prompt!
        if match.current_innings != old_innings:
            bat_tag = format_user_tag(match.current_batsman_id, match.current_batsman_username)
            bowl_tag = format_user_tag(match.current_bowler_id, match.current_bowler_username)
            break_text = (
                f"🔔 <b>INNINGS BREAK</b> • 1st Inn: <b>{match.first_innings.runs}/{match.first_innings.wickets}</b>\n"
                f"🎯 <b>Target:</b> {match.target} runs\n"
                f"🏏 Bat: {bat_tag} • 🎯 Bowl: {bowl_tag}"
            )
            if match.group_chat_id:
                try:
                    await MediaService.send_video_or_animation(bot, match.group_chat_id, "batters_enter", break_text)
                except Exception:
                    pass

        # 5. Prompt bowler for the next ball and verify active timer
        await cls.prompt_bowler(match, bot)
        await cls._ensure_turn_watchdog(match, bot)
        return True, "Ball processed."

    @classmethod
    async def handle_tournament_match_completion(cls, match: MatchState, bot: Bot):
        tournaments = await db.load("tournaments")
        t = tournaments.get(match.tournament_id)
        if not t:
            return

        if match.winner_id:
            t["last_winner_id"] = match.winner_id
            t["last_winner_username"] = match.winner_username
            if t.get("mode") != "solo":
                await db.save("tournaments", tournaments)
                return

        if t.get("mode") == "solo":
            if match.is_solo_rotation or t.get("solo_rotation"):
                t["status"] = "completed"
                t["completed_at"] = time.time()
                t["champion_id"] = match.winner_id
                t["champion_username"] = match.winner_username
                await db.save("tournaments", tournaments)

                stats = await db.load("statistics")
                uid_str = str(match.winner_id)
                if uid_str in stats:
                    stats[uid_str]["tournament_victories"] = stats[uid_str].get("tournament_victories", 0) + 1
                    StatsService.evaluate_badges(stats[uid_str])
                    await db.save("statistics", stats)

                champ_text = (
                    f"🏆 <b>SOLO CHAMPION — {html.escape(t['name'], quote=False)}</b>\n"
                    f"👑 Winner: {format_user_tag(match.winner_id or 0, match.winner_username or 'Champion')}\n"
                    f"📝 {html.escape((match.result_text or '').replace('@', ''), quote=False)}"
                )
                try:
                    from game_engine.scoreboard_image import ScoreboardImageGenerator
                    av = await MediaService.get_user_avatar_bytes(bot, match.winner_id or 0)
                    champ_bytes = await asyncio.to_thread(
                        ScoreboardImageGenerator.render_champion_card,
                        t["name"],
                        (match.winner_username or "Champion").lstrip("@"),
                        (match.result_text or "Solo Cup Champion!").replace("@", ""),
                        av,
                    )
                    await MediaService.send_generated_image(bot, t["group_chat_id"], champ_bytes, "champion.jpg", champ_text)
                except Exception:
                    try:
                        await bot.send_message(chat_id=t["group_chat_id"], text=champ_text, parse_mode="HTML")
                    except Exception:
                        pass
                return

            fixtures = t.get("round_fixtures", [])
            idx = t.get("current_fixture_index", 0)
            if idx < len(fixtures):
                fixtures[idx]["status"] = "completed"
                fixtures[idx]["winner"] = {
                    "user_id": match.winner_id,
                    "username": match.winner_username
                }
                t.setdefault("round_winners", []).append({
                    "user_id": match.winner_id,
                    "username": match.winner_username
                })

            t["current_fixture_index"] = idx + 1
            await db.save("tournaments", tournaments)

            # Check if more fixtures remain in this round
            if t["current_fixture_index"] < len(fixtures):
                # Start next fixture after short pause
                await asyncio.sleep(3)
                await cls.start_solo_match_fixture(t["tournament_id"], t["current_fixture_index"], bot)
            else:
                # Round completed! Collect round winners + byes
                advancing = list(t.get("round_winners", [])) + list(t.get("round_byes", []))
                if len(advancing) <= 1:
                    # Tournament champion crowned!
                    champ = advancing[0] if advancing else {"user_id": match.winner_id, "username": match.winner_username}
                    t["status"] = "completed"
                    t["completed_at"] = time.time()
                    t["champion_id"] = champ["user_id"]
                    t["champion_username"] = champ["username"]
                    await db.save("tournaments", tournaments)

                    # Update stats for champion
                    stats = await db.load("statistics")
                    uid_str = str(champ["user_id"])
                    if uid_str in stats:
                        stats[uid_str]["tournament_victories"] = stats[uid_str].get("tournament_victories", 0) + 1
                        StatsService.evaluate_badges(stats[uid_str])
                        await db.save("statistics", stats)

                    champ_text = (
                        f"🏆 <b>TOURNAMENT CHAMPION — {html.escape(t['name'], quote=False)}</b>\n"
                        f"👑 Winner: {format_user_tag(champ['user_id'], champ['username'])}"
                    )
                    try:
                        from game_engine.scoreboard_image import ScoreboardImageGenerator
                        av = await MediaService.get_user_avatar_bytes(bot, champ["user_id"])
                        champ_bytes = await asyncio.to_thread(
                            ScoreboardImageGenerator.render_champion_card,
                            t["name"],
                            champ["username"].lstrip("@"),
                            "Tournament Champion!",
                            av,
                        )
                        await MediaService.send_generated_image(bot, t["group_chat_id"], champ_bytes, "champion.jpg", champ_text)
                    except Exception:
                        try:
                            await bot.send_message(chat_id=t["group_chat_id"], text=champ_text, parse_mode="HTML")
                        except Exception:
                            pass
                else:
                    # Prepare next round
                    t["current_round"] += 1
                    t["round_name"] = f"Round {t['current_round']}"
                    next_fixtures, next_byes = TournamentService.generate_single_elimination_bracket(advancing, shuffle=True)
                    t["round_fixtures"] = next_fixtures
                    t["round_byes"] = next_byes
                    t["round_winners"] = []
                    t["current_fixture_index"] = 0
                    await db.save("tournaments", tournaments)

                    round_announcement = (
                        f"🔥 <b>{t['round_name'].upper()} STARTING</b> • 🏆 <b>{t['name']}</b>\n"
                    )
                    for i, f in enumerate(next_fixtures, 1):
                        p1t = format_user_tag(f["player1"]["user_id"], f["player1"]["username"])
                        p2t = format_user_tag(f["player2"]["user_id"], f["player2"]["username"])
                        round_announcement += f"{i}. {p1t} vs {p2t}\n"
                    if next_byes:
                        b_str = ", ".join(format_user_tag(b["user_id"], b["username"]) for b in next_byes)
                        round_announcement += f"🎟️ Byes: {b_str}\n"

                    try:
                        await bot.send_message(chat_id=t["group_chat_id"], text=round_announcement, parse_mode="HTML")
                    except Exception:
                        pass

                    await asyncio.sleep(3)
                    await cls.start_solo_match_fixture(t["tournament_id"], 0, bot)

    @classmethod
    async def start_solo_rotation_match(
        cls,
        tournament: Dict[str, Any],
        roster: List[Dict[str, Any]],
        bot: Bot
    ) -> MatchState:
        """Starts the automated multi-player Solo Rotation Tournament match."""
        tournament_id = tournament["tournament_id"]
        match_id = f"sr_{tournament_id}"
        group_chat_id = tournament["group_chat_id"]
        match = GameEngine.create_solo_rotation_match(
            match_id=match_id,
            roster=roster,
            tournament_id=tournament_id,
            round_name=tournament.get("name", "Solo Arena"),
            group_chat_id=group_chat_id,
            min_number=1,
            max_number=6,
        )
        await cls.save_match(match)

        try:
            order_lines = []
            for idx, p in enumerate(roster, 1):
                role_tag = " 🏏 <i>(Bat 1st)</i>" if idx == 1 else (" 🎯 <i>(Bowl Ov 1)</i>" if idx == 2 else "")
                order_lines.append(f"{idx}. <b>{html.escape(p['username'].lstrip('@'), quote=False)}</b>{role_tag}")
            await MediaService.send_video_or_animation(
                bot=bot,
                chat_id=group_chat_id,
                video_key="on_ready",
                caption=(
                    f"🚀 <b>{html.escape(tournament['name'], quote=False)} • SOLO ARENA</b> ({len(roster)} Players)\n"
                    + "\n".join(order_lines)
                    + "\n<i>Use /score anytime for the live card.</i>"
                ),
            )
        except Exception:
            pass

        await cls.prompt_bowler(match, bot)
        return match

    @classmethod
    async def start_solo_match_fixture(cls, tournament_id: str, fixture_index: int, bot: Bot):
        tournaments = await db.load("tournaments")
        t = tournaments.get(tournament_id)
        if not t:
            return

        fixtures = t.get("round_fixtures", [])
        if fixture_index >= len(fixtures):
            return

        f = fixtures[fixture_index]
        p1 = f["player1"]
        p2 = f["player2"]
        match_id = f"sm_{t['tournament_id']}_r{t['current_round']}_m{fixture_index + 1}"

        await cls.start_new_match(
            match_id=match_id,
            player1_id=p1["user_id"],
            player1_username=p1["username"],
            player2_id=p2["user_id"],
            player2_username=p2["username"],
            group_chat_id=t["group_chat_id"],
            bot=bot,
            tournament_id=tournament_id,
            round_name=t.get("round_name", f"Round {t['current_round']}"),
            max_balls=t.get("max_balls", 36),
            wickets=1,
            mode="solo",
            min_number=1,
            max_number=6
        )
