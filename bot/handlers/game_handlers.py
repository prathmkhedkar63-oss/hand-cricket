from aiogram import Router, F, Bot
from aiogram.types import Message
from bot.services.game_service import GameService
from game_engine.models import MatchStatus

router = Router(name="game_handlers")


async def _send_once_per_turn_hint(message: Message, target_match, text: str) -> None:
    """Sends at most one invalid-input hint per delivery to avoid spam bounce loops."""
    cur_inn = target_match.second_innings if target_match.current_innings == 2 else target_match.first_innings
    turn_key = (target_match.current_innings, cur_inn.balls if cur_inn else 0)
    if GameService._warned_turn_keys.get(target_match.match_id) == turn_key:
        return
    GameService._warned_turn_keys[target_match.match_id] = turn_key
    err_msg = await message.reply(text)
    GameService.track_transient(target_match.match_id, message.chat.id, err_msg)


# 1. PRIVATE CHAT TYPED INPUT (Bowling in DM, or Batting in a DM /challenge_bot match)
@router.message(F.chat.type == "private", F.text, ~F.text.startswith("/"))
async def on_private_typed_input(message: Message, bot: Bot):
    if not message.from_user:
        return
    user_id = message.from_user.id
    raw = message.text.strip()

    # Ensure active_matches is hydrated if bot restarted mid-match
    await GameService.ensure_recovered()

    # Check if user is active bowler OR active DM batsman in a /challenge_bot match (O(1) index lookup)
    bowl_match = GameService.get_active_bowler_match(user_id)
    dm_bat_match = None if bowl_match else GameService.get_active_dm_batsman_match(user_id)

    target_match = bowl_match or dm_bat_match
    if not target_match:
        # Provide one clear status hint if user is in a live/paused match but typed a digit out-of-phase or in DM instead of group
        if raw.isdigit() and 0 <= int(raw) <= 6:
            for m in GameService.active_matches.values():
                if m.status == MatchStatus.PAUSED and user_id in (m.current_bowler_id, m.current_batsman_id):
                    await _send_once_per_turn_hint(message, m, "⏸️ Match is currently paused by the host/admin.")
                    return
                if m.status == MatchStatus.IN_PROGRESS and m.current_bowler_id == user_id and m.pending_bowler_number is not None:
                    await _send_once_per_turn_hint(
                        message, m,
                        f"🔒 You already bowled <b>{m.pending_bowler_number}</b>! Waiting for <b>{m.current_batsman_username.lstrip('@')}</b> to bat.",
                    )
                    return
                if m.status == MatchStatus.IN_PROGRESS and m.current_batsman_id == user_id and m.group_chat_id != user_id:
                    await _send_once_per_turn_hint(
                        message, m,
                        "🏏 Your match is in the group chat! Please type your batting number there.",
                    )
                    return
        return

    # Validate numeric input
    if not raw.isdigit():
        role_label = "bowl" if bowl_match else "bat"
        await _send_once_per_turn_hint(
            message,
            target_match,
            f"⚠️ Invalid input! Please type a valid number between {target_match.min_number} and {target_match.max_number} to {role_label}.",
        )
        return

    number = int(raw)
    if number < target_match.min_number or number > target_match.max_number:
        await _send_once_per_turn_hint(
            message,
            target_match,
            f"⚠️ Out of range! Numbers must be between {target_match.min_number} and {target_match.max_number}.",
        )
        return

    if bowl_match:
        success, msg = await GameService.handle_bowler_delivery(
            bowl_match.match_id, user_id, number, bot, source_message=message
        )
        if not success and msg:
            await message.reply(f"⚠️ {msg}")
    else:
        success, msg = await GameService.handle_batsman_shot(
            dm_bat_match.match_id, user_id, number, bot, source_message=message
        )
        if not success and msg:
            await message.reply(f"⚠️ {msg}")

# 2. GROUP CHAT TYPED INPUT (Batsman typing in group)
@router.message(F.chat.type.in_({"group", "supergroup"}), F.text, ~F.text.startswith("/"))
async def on_group_typed_input(message: Message, bot: Bot):
    if not message.from_user:
        return
    user_id = message.from_user.id
    chat_id = message.chat.id
    raw = message.text.strip()

    # Ensure active_matches is hydrated if bot restarted mid-match
    await GameService.ensure_recovered()

    # Find active or paused match in this group in O(1)
    grp_match = GameService.get_active_match_for_group(chat_id, include_paused=True)
    target_match = (
        grp_match
        if (
            grp_match
            and grp_match.status == MatchStatus.IN_PROGRESS
            and grp_match.current_batsman_id == user_id
            and grp_match.pending_bowler_number is not None
        )
        else None
    )

    if not target_match:
        if grp_match and raw.isdigit() and 0 <= int(raw) <= 6:
            if grp_match.status == MatchStatus.PAUSED and user_id in (grp_match.current_batsman_id, grp_match.current_bowler_id):
                await _send_once_per_turn_hint(message, grp_match, "⏸️ Match is currently paused by the host/admin.")
                return
            if grp_match.current_batsman_id == user_id and grp_match.pending_bowler_number is None:
                await _send_once_per_turn_hint(
                    message, grp_match,
                    f"⏳ Waiting for <b>{grp_match.current_bowler_username.lstrip('@')}</b> to bowl in Bot DM first!",
                )
                return
            if grp_match.current_bowler_id == user_id and grp_match.pending_bowler_number is None:
                from bot.keyboards.game_keyboards import get_go_to_dm_keyboard
                nudge = await message.reply(
                    "🎯 You are bowling! Please type your number privately in Bot DM:",
                    reply_markup=get_go_to_dm_keyboard(GameService._get_bot_username(bot))
                )
                GameService.track_transient(grp_match.match_id, chat_id, nudge)
        return

    # Validate numeric input; silently ignore multi-word chat conversation while waiting
    if not raw.isdigit():
        if " " in raw:
            return
        await _send_once_per_turn_hint(
            message,
            target_match,
            f"⚠️ Invalid input! Type a number between {target_match.min_number} and {target_match.max_number} to play your shot.",
        )
        return

    number = int(raw)
    if number < target_match.min_number or number > target_match.max_number:
        await _send_once_per_turn_hint(
            message,
            target_match,
            f"⚠️ Out of range! Batting numbers must be between {target_match.min_number} and {target_match.max_number}.",
        )
        return

    success, msg = await GameService.handle_batsman_shot(
        target_match.match_id, user_id, number, bot, source_message=message
    )
    if not success and msg:
        await message.reply(f"⚠️ {msg}")
