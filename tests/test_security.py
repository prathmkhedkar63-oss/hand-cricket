import pytest
from game_engine.engine import GameEngine
from game_engine.models import MatchStatus

def test_security_unauthorized_bowler():
    match = GameEngine.create_match("sec_m1", 101, "bat1", 202, "bowl1")
    
    # Random unauthorized user attempts to bowl
    success, msg = GameEngine.record_bowler_choice(match, bowler_id=999, number=4)
    assert not success
    assert "not the designated bowler" in msg
    assert match.pending_bowler_number is None

def test_security_unauthorized_batsman():
    match = GameEngine.create_match("sec_m2", 101, "bat1", 202, "bowl1")
    GameEngine.record_bowler_choice(match, bowler_id=202, number=3)
    
    # Random unauthorized user attempts to bat
    success, msg, ball = GameEngine.record_batsman_choice(match, batsman_id=999, number=3)
    assert not success
    assert "not the active batsman" in msg
    assert ball is None

def test_security_bat_before_bowl():
    match = GameEngine.create_match("sec_m3", 101, "bat1", 202, "bowl1")
    # Batsman tries to submit before bowler has delivered
    success, msg, ball = GameEngine.record_batsman_choice(match, batsman_id=101, number=5)
    assert not success
    assert "bowler has not bowled yet" in msg

def test_security_invalid_numbers():
    match = GameEngine.create_match("sec_m4", 101, "bat1", 202, "bowl1")
    
    # Bowler tries negative or > 6
    success, msg = GameEngine.record_bowler_choice(match, bowler_id=202, number=7)
    assert not success

    success, msg = GameEngine.record_bowler_choice(match, bowler_id=202, number=-1)
    assert not success

@pytest.mark.asyncio
async def test_admin_username_and_bot_start_stop():
    from bot.middlewares.auth_middleware import is_admin_user
    from database.json_manager import db

    # @prathamesh63 is recognized as Super Admin
    assert await is_admin_user(999999999, "prathamesh63")
    assert await is_admin_user(999999999, "@Prathamesh63")
    assert not await is_admin_user(888888888, "random_user")

    # Verify bot_enabled setting toggles cleanly
    sys_settings = await db.load("settings")
    sys_settings["bot_enabled"] = False
    await db.save("settings", sys_settings)
    assert (await db.load("settings"))["bot_enabled"] is False

    sys_settings["bot_enabled"] = True
    await db.save("settings", sys_settings)
    assert (await db.load("settings"))["bot_enabled"] is True

@pytest.mark.asyncio
async def test_rate_limit_anti_spam_and_pruning():
    from unittest.mock import AsyncMock, MagicMock
    from bot.middlewares.rate_limit_middleware import RateLimitMiddleware

    rl = RateLimitMiddleware(limit_seconds=0.0, flood_count=3, flood_window=5.0, mute_seconds=10.0)
    handler = AsyncMock(return_value="ok")

    msg = MagicMock()
    msg.reply = AsyncMock()
    user = MagicMock(id=55555)
    data = {"event_from_user": user}

    # First 2 pass, 3rd triggers flood mute
    assert await rl(handler, msg, data) == "ok"
    assert await rl(handler, msg, data) == "ok"
    res = await rl(handler, msg, data)
    assert res is None
    assert 55555 in rl.muted_until

    # Verify stale pruning keeps memory bounded
    for i in range(505):
        rl.user_last_action[100000 + i] = 0.0
    rl._prune_stale(999999999.0)
    assert len(rl.user_last_action) < 10

    # Verify dispatcher callback_query middleware never throttles rapid button clicks with "Please slow down!"
    # yet still triggers flood spam mute on >=12 rapid clicks in 5s
    from aiogram.types import CallbackQuery
    from bot.bot_instance import create_dispatcher
    dp = create_dispatcher()
    cb_rl = dp.callback_query.middleware._middlewares[0]
    fast_handler = AsyncMock(return_value="ok")
    for _ in range(10):
        cb = MagicMock(spec=CallbackQuery)
        cb.answer = AsyncMock()
        res_cb = await cb_rl(fast_handler, cb, {"event_from_user": MagicMock(id=777888)})
        assert res_cb == "ok"
        cb.answer.assert_not_awaited()

    cb11 = MagicMock(spec=CallbackQuery)
    cb11.answer = AsyncMock()
    assert await cb_rl(fast_handler, cb11, {"event_from_user": MagicMock(id=777888)}) == "ok"

    cb12 = MagicMock(spec=CallbackQuery)
    cb12.answer = AsyncMock()
    assert await cb_rl(fast_handler, cb12, {"event_from_user": MagicMock(id=777888)}) is None
    assert 777888 in cb_rl.muted_until
    cb12.answer.assert_awaited_once()
    assert "Spam detected" in cb12.answer.call_args[0][0]

    # Verify heavy command cooldown (/score) & extreme digit flood spam cap (16 digits in 5s)
    from aiogram.types import Message
    msg_rl = RateLimitMiddleware(limit_seconds=0.0, flood_count=8, flood_window=5.0, mute_seconds=10.0, heavy_cmd_cooldown=2.0)
    cmd1 = MagicMock(spec=Message, text="/score")
    cmd1.reply = AsyncMock()
    assert await msg_rl(fast_handler, cmd1, {"event_from_user": MagicMock(id=99100)}) == "ok"
    cmd2 = MagicMock(spec=Message, text="/score")
    cmd2.reply = AsyncMock()
    assert await msg_rl(fast_handler, cmd2, {"event_from_user": MagicMock(id=99100)}) is None
    cmd2.reply.assert_awaited_once()

    digit_rl = RateLimitMiddleware(limit_seconds=0.0, flood_count=8, flood_window=5.0, mute_seconds=10.0)
    for idx in range(15):
        dm = MagicMock(spec=Message, text="6")
        dm.reply = AsyncMock()
        assert await digit_rl(fast_handler, dm, {"event_from_user": MagicMock(id=99200)}) == "ok"
    dm16 = MagicMock(spec=Message, text="6")
    dm16.reply = AsyncMock()
    assert await digit_rl(fast_handler, dm16, {"event_from_user": MagicMock(id=99200)}) is None
    assert 99200 in digit_rl.muted_until
    dm16.reply.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_aiogram_buttons_and_commands_no_gather_typeerror(tmp_path):
    import time
    from unittest.mock import AsyncMock, MagicMock, patch
    from aiogram.types import Update
    from bot import setup_bot
    from bot.bot_instance import setup_bot_commands
    from database.json_manager import JSONDatabaseManager

    bot, dp = setup_bot()
    sent_methods = []

    async def fake_request(b, method, **kwargs):
        name = type(method).__name__
        sent_methods.append(name)
        if name == "SendPhoto":
            return MagicMock(message_id=200, photo=[MagicMock(file_id="fid_1")])
        if name in ("SendMessage", "EditMessageText"):
            return MagicMock(message_id=201, text="ok")
        return True

    bot.session.make_request = AsyncMock(side_effect=fake_request)
    await setup_bot_commands(bot)
    assert sent_methods.count("SetMyCommands") == 3

    tmp_db = JSONDatabaseManager(data_dir=tmp_path)
    with patch("database.json_manager.db", tmp_db), \
         patch("bot.middlewares.auth_middleware.db", tmp_db), \
         patch("bot.services.stats_service.db", tmp_db), \
         patch("bot.handlers.player_handlers.db", tmp_db):
        for idx, cb_data in enumerate(["hub:profile", "hub:stats", "hub:card", "hub:main", "rules:basics", "lb:wins"], 1):
            sent_methods.clear()
            upd = Update.model_validate({
                "update_id": idx,
                "callback_query": {
                    "id": f"cb_{idx}",
                    "from": {"id": 888999, "is_bot": False, "first_name": "Fast", "username": "fast_user"},
                    "chat_instance": "ci_test",
                    "data": cb_data,
                    "message": {
                        "message_id": 200,
                        "date": int(time.time()),
                        "chat": {"id": 888999, "type": "private"},
                        "text": "menu",
                    },
                },
            })
            await dp.feed_update(bot, upd)
            assert "AnswerCallbackQuery" in sent_methods, f"{cb_data} failed to answer callback"


@pytest.mark.asyncio
async def test_administrator_and_revoke_admin():
    from unittest.mock import AsyncMock, MagicMock
    from bot.handlers.admin_handlers import cmd_administrator, cmd_revoke_admin
    from bot.middlewares.auth_middleware import is_admin_user
    from config.settings import settings

    # Grant admin by @username
    grant_msg = MagicMock()
    grant_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    grant_msg.reply_to_message = None
    grant_msg.text = "/administrator @new_mod_user"
    grant_msg.answer = AsyncMock()

    await cmd_administrator(grant_msg)
    grant_msg.answer.assert_awaited_once()
    assert "@new_mod_user is admin now" in grant_msg.answer.call_args[0][0]
    assert await is_admin_user(888002, "new_mod_user")

    # Promoted admin CANNOT stop or start the bot (only Bot Owner can)
    from bot.handlers.admin_handlers import cmd_stop_bot, cmd_start_bot
    mod_stop = MagicMock()
    mod_stop.from_user = MagicMock(id=888002, username="new_mod_user")
    mod_stop.answer = AsyncMock()
    await cmd_stop_bot(mod_stop, MagicMock())
    assert "Only the Bot Owner" in mod_stop.answer.call_args[0][0]

    mod_start = MagicMock()
    mod_start.from_user = MagicMock(id=888002, username="new_mod_user")
    mod_start.answer = AsyncMock()
    await cmd_start_bot(mod_start)
    assert "Only the Bot Owner" in mod_start.answer.call_args[0][0]

    # Revoke admin rights
    revoke_msg = MagicMock()
    revoke_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    revoke_msg.reply_to_message = None
    revoke_msg.text = "/revoke_admin @new_mod_user"
    revoke_msg.answer = AsyncMock()

    await cmd_revoke_admin(revoke_msg)
    revoke_msg.answer.assert_awaited_once()
    assert "admin rights revoked" in revoke_msg.answer.call_args[0][0]
    assert not await is_admin_user(888002, "new_mod_user")


@pytest.mark.asyncio
async def test_messege_push_broadcast():
    from unittest.mock import AsyncMock, MagicMock
    from bot.handlers.admin_handlers import cmd_messege_push
    from config.settings import settings
    from database.json_manager import db

    users = await db.load("users")
    users["70001"] = {"user_id": 70001, "username": "dm_user_1"}
    await db.save("users", users)

    mock_bot = AsyncMock()
    push_msg = MagicMock()
    push_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    push_msg.reply_to_message = None
    push_msg.text = "/messege_push Tournament tonight at 9 PM!"
    push_msg.answer = AsyncMock()

    await cmd_messege_push(push_msg, mock_bot)
    assert mock_bot.send_message.await_count >= 1
    assert "MESSAGE PUSH COMPLETE" in push_msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_admin_delete_bot_message():
    from unittest.mock import AsyncMock, MagicMock
    from bot.handlers.admin_handlers import cmd_delete_bot_message
    from config.settings import settings

    mock_bot = AsyncMock()
    mock_bot.id = 8345716216

    # Non-admin blocked
    user_msg = MagicMock()
    user_msg.from_user = MagicMock(id=555111, username="regular_player")
    user_msg.answer = AsyncMock()
    await cmd_delete_bot_message(user_msg, mock_bot)
    assert "Access denied" in user_msg.answer.call_args[0][0]

    # Admin without reply receives usage prompt
    no_reply_msg = MagicMock()
    no_reply_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    no_reply_msg.reply_to_message = None
    no_reply_msg.answer = AsyncMock()
    await cmd_delete_bot_message(no_reply_msg, mock_bot)
    assert "Reply to any bot message" in no_reply_msg.answer.call_args[0][0]
    mock_bot.delete_message.assert_not_awaited()

    # Admin replying to another user's message is rejected
    other_user_msg = MagicMock()
    other_user_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    other_user_msg.reply_to_message = MagicMock(message_id=1111, from_user=MagicMock(id=555111))
    other_user_msg.answer = AsyncMock()
    await cmd_delete_bot_message(other_user_msg, mock_bot)
    assert "only delete messages sent by the bot" in other_user_msg.answer.call_args[0][0]
    mock_bot.delete_message.assert_not_awaited()

    # Admin deletes bot's replied message and trigger message
    del_msg = MagicMock()
    del_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    del_msg.chat = MagicMock(id=-100999111)
    del_msg.reply_to_message = MagicMock(message_id=4242, from_user=MagicMock(id=8345716216))
    del_msg.delete = AsyncMock()
    del_msg.answer = AsyncMock()

    await cmd_delete_bot_message(del_msg, mock_bot)
    mock_bot.delete_message.assert_awaited_once_with(chat_id=-100999111, message_id=4242)
    del_msg.delete.assert_awaited_once()

    # If deleting bot message fails, error is reported and trigger message is preserved
    failing_bot = AsyncMock()
    failing_bot.id = 8345716216
    failing_bot.delete_message = AsyncMock(side_effect=RuntimeError("message can't be deleted"))
    fail_msg = MagicMock()
    fail_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    fail_msg.chat = MagicMock(id=-100999111)
    fail_msg.reply_to_message = MagicMock(message_id=4243, from_user=MagicMock(id=8345716216))
    fail_msg.delete = AsyncMock()
    fail_msg.answer = AsyncMock()

    await cmd_delete_bot_message(fail_msg, failing_bot)
    assert "Could not delete message" in fail_msg.answer.call_args[0][0]
    fail_msg.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_bot_single_system_health_check():
    from unittest.mock import AsyncMock, MagicMock
    from bot.handlers.admin_handlers import cmd_start_bot, cmd_systemstats
    from config.settings import settings
    from database.json_manager import db

    mock_bot = AsyncMock()
    mock_bot.get_me = AsyncMock(return_value=MagicMock(username="IPL_CS_BOT"))

    start_msg = MagicMock()
    start_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    start_msg.bot = mock_bot
    start_msg.answer = AsyncMock()

    await cmd_start_bot(start_msg)
    start_msg.answer.assert_awaited_once()
    report = start_msg.answer.call_args[0][0]
    assert "BOT STARTED!" in report
    assert "SYSTEM HEALTH CHECK" in report
    assert "Telegram API: Connected" in report
    assert "Database:" in report
    assert "Web Panel & API:" in report
    assert "Game Engine:" in report
    assert "Media & Pillow:" in report

    # Simulate broken PG + failing Telegram ping -> warnings appear cleanly in single check
    old_url, old_failed = db.database_url, db._pg_failed
    try:
        db.database_url = "postgresql://broken"
        db._pg_failed = True
        bad_bot = AsyncMock()
        bad_bot.get_me = AsyncMock(side_effect=RuntimeError("network unreachable"))

        stat_msg = MagicMock()
        stat_msg.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
        stat_msg.bot = bad_bot
        stat_msg.answer = AsyncMock()
        await cmd_systemstats(stat_msg)
        stat_msg.answer.assert_awaited_once()
        warn_report = stat_msg.answer.call_args[0][0]
        assert "Telegram API: Error" in warn_report
        assert "Local JSON Fallback" in warn_report
        assert "Attention Needed" in warn_report
    finally:
        db.database_url = old_url
        db._pg_failed = old_failed


@pytest.mark.asyncio
async def test_cmd_bot_mention_parsing_and_rate_limit_resilience():
    from unittest.mock import AsyncMock, MagicMock, patch
    from aiogram.types import Message
    from bot.handlers.host_handlers import resolve_player
    from bot.handlers.player_handlers import cmd_toss, _active_tosses
    from bot.handlers.admin_handlers import on_admin_callback
    from bot.middlewares.rate_limit_middleware import RateLimitMiddleware
    from config.settings import settings
    from database.json_manager import db

    # 1. /cmd@BotName without extra args does NOT resolve the bot username as a player
    msg = MagicMock(spec=Message)
    msg.reply_to_message = None
    assert await resolve_player(msg, "/add_a@IPL_CS_BOT") == []
    with_player = await resolve_player(msg, "/add_a@IPL_CS_BOT @RealPlayerX")
    assert len(with_player) == 1 and with_player[0][1] == "RealPlayerX"

    # Cleanup synthetic user created by resolve_player
    users = await db.load("users")
    for k in [k for k, u in users.items() if isinstance(u, dict) and u.get("username") == "RealPlayerX"]:
        users.pop(k, None)
    await db.save("users", users)

    # 2. /toss@BotName does NOT treat BotName as opponent
    toss_msg = MagicMock()
    toss_msg.from_user = MagicMock(id=50101, username="TossCaller", full_name="TossCaller", first_name="TossCaller", last_name=None)
    toss_msg.chat = MagicMock(id=-100881234, type="private")
    toss_msg.text = "/toss@IPL_CS_BOT"
    toss_msg.reply_to_message = None
    toss_msg.answer = AsyncMock()
    await cmd_toss(toss_msg)
    tid_toss = list(_active_tosses.keys())[-1]
    assert _active_tosses[tid_toss]["opp_name"] is None
    _active_tosses.pop(tid_toss, None)

    # 3. RateLimitMiddleware absorbs reply/answer exceptions without propagating
    rl = RateLimitMiddleware(limit_seconds=5.0, flood_count=2, flood_window=5.0, mute_seconds=10.0)
    handler = AsyncMock(return_value="ok")
    spam_msg = MagicMock(spec=Message)
    spam_msg.text = "hello"
    spam_msg.reply = AsyncMock(side_effect=RuntimeError("Forbidden: bot was blocked"))
    data = {"event_from_user": MagicMock(id=990077)}
    await rl(handler, spam_msg, data)
    # Trigger cooldown/mute notice error path
    await rl(handler, spam_msg, data)
    rl.muted_until[990077] = rl.user_last_action[990077] + 10.0
    await rl(handler, spam_msg, data)

    # 4. Admin callbacks for tournaments, settings, audit, and Windows-safe backup basename
    with patch("bot.handlers.admin_handlers.db.create_backup", AsyncMock(return_value=r"C:\backups\admin_manual_123.zip")):
        for act in ("backup", "tournaments", "settings", "audit"):
            cb = MagicMock()
            cb.from_user = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
            cb.data = f"admin:{act}"
            cb.message = MagicMock(reply=AsyncMock())
            cb.answer = AsyncMock()
            await on_admin_callback(cb)
            if act == "backup":
                assert cb.answer.call_args[0][0] == "Backup created: admin_manual_123.zip"
            else:
                cb.message.reply.assert_awaited_once()
                cb.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_commands_reply_to_sender_message():
    from unittest.mock import AsyncMock, MagicMock
    from bot.handlers.player_handlers import cmd_rules, cmd_help
    from bot.services.media_service import MediaService

    rules_msg = MagicMock()
    rules_msg.message_id = 8842
    rules_msg.answer = AsyncMock()
    await cmd_rules(rules_msg)
    rules_msg.answer.assert_awaited_once()
    assert rules_msg.answer.call_args.kwargs.get("reply_to_message_id") == 8842
    assert rules_msg.answer.call_args.kwargs.get("allow_sending_without_reply") is True

    help_msg = MagicMock()
    help_msg.message_id = 8843
    help_msg.answer = AsyncMock()
    await cmd_help(help_msg)
    assert help_msg.answer.call_args.kwargs.get("reply_to_message_id") == 8843

    mock_bot = AsyncMock()
    mock_bot.send_photo.return_value = MagicMock(message_id=101, photo=None)
    await MediaService.send_with_image(mock_bot, -1001, "welcome", "hello", reply_to_message_id=9921)
    mock_bot.send_photo.assert_awaited_once()
    assert mock_bot.send_photo.call_args.kwargs.get("reply_to_message_id") == 9921
    assert mock_bot.send_photo.call_args.kwargs.get("allow_sending_without_reply") is True

    # Generated images also preserve reply targeting on fallback
    fail_bot = AsyncMock()
    fail_bot.send_photo = AsyncMock(side_effect=RuntimeError("photo err"))
    fail_bot.send_message = AsyncMock()
    await MediaService.send_generated_image(fail_bot, -1001, b"jpg", "card.jpg", "cap", reply_to_message_id=777)
    assert fail_bot.send_message.call_args.kwargs.get("reply_to_message_id") == 777
    assert fail_bot.send_message.call_args.kwargs.get("allow_sending_without_reply") is True

    # Shared group arena broadcasts stay standalone without reply_to_message_id
    import inspect
    from bot.services.game_service import GameService
    from bot.services.solo_tournament_service import SoloTournamentService

    broadcast_bot = AsyncMock()
    broadcast_bot.send_photo.return_value = MagicMock(message_id=102, photo=None)
    await MediaService.send_with_image(broadcast_bot, -1001, "welcome", "public host card")
    assert "reply_to_message_id" not in broadcast_bot.send_photo.call_args.kwargs
    assert "allow_sending_without_reply" not in broadcast_bot.send_photo.call_args.kwargs

    await MediaService.send_generated_image(broadcast_bot, -1001, b"jpg", "vs.jpg", "match start")
    assert "reply_to_message_id" not in broadcast_bot.send_photo.call_args.kwargs

    assert "reply_to_message_id" not in inspect.signature(SoloTournamentService.start_countdown).parameters
    assert "reply_to_message_id" not in inspect.signature(GameService.start_new_match).parameters


@pytest.mark.asyncio
async def test_auth_version_fast_path_and_skip_unchanged_bot_commands(tmp_path):
    from unittest.mock import AsyncMock, MagicMock, patch
    from bot import setup_bot
    from bot.bot_instance import setup_bot_commands
    from bot.middlewares.auth_middleware import AuthMiddleware
    from database.json_manager import JSONDatabaseManager

    # 1. AuthMiddleware version-guarded fast path avoids redundant db.load("users")/"settings" on warm hits
    #    and immediately sees live bot_enabled / ban updates
    iso_db = JSONDatabaseManager(data_dir=tmp_path / "auth_fast")
    auth_mw = AuthMiddleware()
    handler = AsyncMock(return_value="ok")
    user_obj = MagicMock(id=712345, username="ZeroLookup", full_name="Zero Lookup", first_name="Zero")
    ev = MagicMock(chat=None, text="4", answer=AsyncMock(), reply=AsyncMock())

    with patch("bot.middlewares.auth_middleware.db", iso_db), \
         patch("bot.services.stats_service.db", iso_db):
        assert await auth_mw(handler, ev, {"event_from_user": user_obj}) == "ok"
        with patch.object(iso_db, "load", wraps=iso_db.load) as spy_load:
            assert await auth_mw(handler, ev, {"event_from_user": user_obj}) == "ok"
            # Warm repeat with unchanged users & settings performs 0 db.load calls
            assert spy_load.await_count == 0

        # Toggling bot_enabled bumps settings table_version -> immediately enforces stop
        s = await iso_db.load("settings")
        s["bot_enabled"] = False
        await iso_db.save("settings", s)
        assert await auth_mw(handler, ev, {"event_from_user": user_obj}) is None

    AuthMiddleware._seen_users.pop(712345, None)
    AuthMiddleware._seen_user_records.pop(712345, None)

    # 2. setup_bot_commands(..., skip_if_unchanged=True) registers once and skips repeat API syncs
    from bot.bot_instance import create_bot
    bot = create_bot()
    calls = []

    async def fake_req(b, method, **kwargs):
        calls.append(type(method).__name__)
        return True

    bot.session.make_request = AsyncMock(side_effect=fake_req)
    with patch("database.json_manager.db", iso_db):
        await setup_bot_commands(bot, skip_if_unchanged=True)
        assert calls.count("SetMyCommands") == 3
        calls.clear()
        await setup_bot_commands(bot, skip_if_unchanged=True)
        assert calls.count("SetMyCommands") == 0


@pytest.mark.asyncio
async def test_owner_live_health_monitor_and_auto_stop_on_command(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from aiogram.types import Message
    from database.json_manager import JSONDatabaseManager
    from bot.handlers import admin_handlers
    from bot.middlewares.auth_middleware import AuthMiddleware
    from config.settings import settings

    iso_db = JSONDatabaseManager(data_dir=tmp_path / "owner_health")
    owner_id = 91929394
    other_id = 51525354
    assert admin_handlers._HEALTH_TICK_INTERVAL_SECONDS == 0.5
    assert admin_handlers._HEALTH_MAX_TICKS is None
    monkeypatch.setattr(settings, "SUPER_ADMIN_ID", owner_id)
    monkeypatch.setattr(admin_handlers, "_HEALTH_TICK_INTERVAL_SECONDS", 0.01)

    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    sent_msg = MagicMock(message_id=777, chat=MagicMock(id=owner_id))

    # 1. Non-owner cannot start live /health monitor
    non_owner_msg = MagicMock(spec=Message)
    non_owner_msg.from_user = MagicMock(id=other_id, username="random_player")
    non_owner_msg.chat = MagicMock(id=other_id, type="private")
    non_owner_msg.text = "/health"
    non_owner_msg.bot = bot
    non_owner_msg.answer = AsyncMock()
    await admin_handlers.cmd_health(non_owner_msg)
    assert admin_handlers.has_active_health_monitor(other_id) is False
    non_owner_msg.answer.assert_awaited_once()
    assert "Owner" in non_owner_msg.answer.await_args.args[0]

    # 2. Owner /health starts text-only live monitor that updates tick-to-tick
    owner_msg = MagicMock(spec=Message)
    owner_msg.from_user = MagicMock(id=owner_id, username="OwnerDev", full_name="Owner Dev", first_name="Owner")
    owner_msg.chat = MagicMock(id=owner_id, type="private")
    owner_msg.text = "/health"
    owner_msg.bot = bot
    owner_msg.answer = AsyncMock(return_value=sent_msg)

    try:
        await admin_handlers.cmd_health(owner_msg)
        assert admin_handlers.has_active_health_monitor(owner_id) is True
        initial_text = owner_msg.answer.await_args.args[0]
        initial_kb = owner_msg.answer.await_args.kwargs.get("reply_markup")
        assert initial_kb is not None
        assert initial_kb.inline_keyboard[0][0].callback_data == f"health_stop:{owner_id}"
        assert "RAM" in initial_text and "CPU" in initial_text and "Tick #1" in initial_text
        assert "╔" in initial_text and "╝" in initial_text and "<pre>" in initial_text

        await asyncio.sleep(0.05)
        assert bot.edit_message_text.await_count >= 2
        tick_texts = [c.kwargs["text"] for c in bot.edit_message_text.await_args_list]
        assert any("Tick #2" in t and "RAM" in t and "CPU" in t for t in tick_texts)
        assert bot.edit_message_text.await_args_list[-1].kwargs.get("reply_markup") is not None

        # 3. Running ANY other /command via AuthMiddleware stops live updates immediately
        auth_mw = AuthMiddleware()
        next_handler = AsyncMock(return_value="handled")
        stats_msg = MagicMock(spec=Message)
        stats_msg.from_user = owner_msg.from_user
        stats_msg.chat = owner_msg.chat
        stats_msg.text = "/stats"
        stats_msg.answer = AsyncMock()
        stats_msg.reply = AsyncMock()

        with patch("bot.middlewares.auth_middleware.db", iso_db), \
             patch("bot.services.stats_service.db", iso_db):
            # Verify AuthMiddleware stops /health even when passed a real aiogram Update wrapper (dp.update middleware)
            from aiogram.types import Update
            import datetime as _dt
            upd_stats = Update.model_validate({
                "update_id": 77,
                "message": {
                    "message_id": 77,
                    "date": int(_dt.datetime.now().timestamp()),
                    "chat": {"id": owner_id, "type": "private"},
                    "from": {"id": owner_id, "is_bot": False, "first_name": "Owner", "username": "OwnerDev"},
                    "text": "/stats",
                },
            })
            res = await auth_mw(next_handler, upd_stats, {"event_from_user": owner_msg.from_user, "bot": bot})
        assert res == "handled"
        next_handler.assert_awaited_once()
        assert admin_handlers.has_active_health_monitor(owner_id) is False
        last_stop_kw = bot.edit_message_text.await_args_list[-1].kwargs
        assert "STOPPED" in last_stop_kw["text"]
        assert last_stop_kw.get("reply_markup") is None

        # Verify no more edits arrive after stopping
        edits_at_stop = bot.edit_message_text.await_count
        await asyncio.sleep(0.04)
        assert bot.edit_message_text.await_count == edits_at_stop

        # 4. Restart /health and verify inline Stop Monitoring button rejects non-owners and stops for owner
        from aiogram.types import CallbackQuery
        await admin_handlers.cmd_health(owner_msg)
        assert admin_handlers.has_active_health_monitor(owner_id) is True

        non_owner_cb = MagicMock(spec=CallbackQuery)
        non_owner_cb.from_user = MagicMock(id=other_id, username="random_player")
        non_owner_cb.data = f"health_stop:{owner_id}"
        non_owner_cb.answer = AsyncMock()
        await admin_handlers.on_health_stop_callback(non_owner_cb)
        assert admin_handlers.has_active_health_monitor(owner_id) is True
        assert "Owner" in non_owner_cb.answer.await_args.args[0]

        owner_cb = MagicMock(spec=CallbackQuery)
        owner_cb.from_user = owner_msg.from_user
        owner_cb.data = f"health_stop:{owner_id}"
        owner_cb.message = sent_msg
        owner_cb.answer = AsyncMock()
        await admin_handlers.on_health_stop_callback(owner_cb)
        assert admin_handlers.has_active_health_monitor(owner_id) is False
        last_btn_stop_kw = bot.edit_message_text.await_args_list[-1].kwargs
        assert "Stopped by button" in last_btn_stop_kw["text"]
        assert last_btn_stop_kw.get("reply_markup") is None
        edits_after_btn = bot.edit_message_text.await_count
        await asyncio.sleep(0.04)
        assert bot.edit_message_text.await_count == edits_after_btn
    finally:
        await admin_handlers.stop_health_monitor(owner_id, reason="cleanup")
        AuthMiddleware._seen_users.pop(owner_id, None)
        AuthMiddleware._seen_user_records.pop(owner_id, None)
        from bot.services.media_service import MediaService
        MediaService.invalidate_dm_verified(bot, owner_id)


@pytest.mark.asyncio
async def test_dm_ball_antispam_tier1_tier2_retry_backoff_and_lean_auth(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.types import CallbackQuery, Message
    from bot.middlewares.auth_middleware import AuthMiddleware
    from bot.middlewares.rate_limit_middleware import RateLimitMiddleware
    from bot.services.game_service import GameService
    from bot.services.media_service import MediaService
    from bot.handlers.game_handlers import on_private_typed_input
    from database.json_manager import JSONDatabaseManager
    from game_engine.bot_ai import BotPsychologyEngine

    # 1. DM digit flood mute fires at 6 digits & stays silent on subsequent spammed inputs
    rl = RateLimitMiddleware(limit_seconds=0.0, dm_digit_limit_seconds=0.0, dm_digit_flood_count=6, flood_window=5.0, mute_seconds=10.0)
    ok_handler = AsyncMock(return_value="ok")
    dm_chat = MagicMock(id=88101, type="private")
    dm_user = MagicMock(id=88101)
    for _ in range(5):
        m = MagicMock(spec=Message, text="6", chat=dm_chat)
        m.reply = AsyncMock()
        assert await rl(ok_handler, m, {"event_from_user": dm_user}) == "ok"
    m6 = MagicMock(spec=Message, text="6", chat=dm_chat)
    m6.reply = AsyncMock()
    assert await rl(ok_handler, m6, {"event_from_user": dm_user}) is None
    m6.reply.assert_awaited_once()
    m7 = MagicMock(spec=Message, text="6", chat=dm_chat)
    m7.reply = AsyncMock()
    assert await rl(ok_handler, m7, {"event_from_user": dm_user}) is None
    m7.reply.assert_not_awaited()  # Silent drop while muted

    # Default RateLimitMiddleware enforces 0.45s gap on rapid DM copy-paste digits while fast-pacing groups (0.12s)
    prod_rl = RateLimitMiddleware()
    fast_dm_user = MagicMock(id=88109)
    assert await prod_rl(ok_handler, MagicMock(spec=Message, text="6", chat=dm_chat), {"event_from_user": fast_dm_user}) == "ok"
    assert await prod_rl(ok_handler, MagicMock(spec=Message, text="6", chat=dm_chat), {"event_from_user": fast_dm_user}) is None

    # 2. Heavy callback cooldown + Per-Group shared /score throttle
    cb_rl = RateLimitMiddleware(limit_seconds=0.0, heavy_cb_cooldown=2.5, heavy_cmd_cooldown=2.0)
    cb1 = MagicMock(spec=CallbackQuery, data="hub:card", message=MagicMock(chat=dm_chat))
    cb1.answer = AsyncMock()
    assert await cb_rl(ok_handler, cb1, {"event_from_user": MagicMock(id=88102)}) == "ok"
    cb2 = MagicMock(spec=CallbackQuery, data="hub:card", message=MagicMock(chat=dm_chat))
    cb2.answer = AsyncMock()
    assert await cb_rl(ok_handler, cb2, {"event_from_user": MagicMock(id=88102)}) is None
    cb2.answer.assert_awaited_once()

    grp_chat = MagicMock(id=-1009911, type="supergroup")
    g_cmd1 = MagicMock(spec=Message, text="/score", chat=grp_chat)
    g_cmd1.reply = AsyncMock()
    assert await cb_rl(ok_handler, g_cmd1, {"event_from_user": MagicMock(id=88103)}) == "ok"
    g_cmd2 = MagicMock(spec=Message, text="/score", chat=grp_chat)
    g_cmd2.reply = AsyncMock()
    assert await cb_rl(ok_handler, g_cmd2, {"event_from_user": MagicMock(id=88104)}) is None
    g_cmd2.reply.assert_awaited_once()

    # 3. Overlapping in-flight turn in DM AI match drops silently without reply clutter & single warning per ball
    match = GameEngine.create_match(
        "m_spam_dm_1", 88201, "SpamTester",
        BotPsychologyEngine.BOT_USER_ID, BotPsychologyEngine.BOT_USERNAME,
        group_chat_id=88201, max_balls=12,
    )
    GameEngine.record_bowler_choice(match, BotPsychologyEngine.BOT_USER_ID, 4)
    GameService.active_matches[match.match_id] = match
    GameService._refresh_match_indexes(match)
    GameService._in_flight_turns.add(match.match_id)
    try:
        spam_turn_msg = MagicMock(spec=Message, text="6", chat=MagicMock(id=88201, type="private"))
        spam_turn_msg.from_user = MagicMock(id=88201)
        spam_turn_msg.react = AsyncMock()
        spam_turn_msg.reply = AsyncMock()
        await on_private_typed_input(spam_turn_msg, MagicMock())
        spam_turn_msg.reply.assert_not_awaited()
    finally:
        GameService._in_flight_turns.discard(match.match_id)

    try:
        # Non-digit typo warns once per delivery, drops repeated typos in same ball
        typo1 = MagicMock(spec=Message, text="abc", chat=MagicMock(id=88201, type="private"))
        typo1.from_user = MagicMock(id=88201)
        typo1.reply = AsyncMock(return_value=MagicMock(message_id=10))
        typo2 = MagicMock(spec=Message, text="xyz", chat=MagicMock(id=88201, type="private"))
        typo2.from_user = MagicMock(id=88201)
        typo2.reply = AsyncMock(return_value=MagicMock(message_id=11))
        await on_private_typed_input(typo1, MagicMock())
        await on_private_typed_input(typo2, MagicMock())
        typo1.reply.assert_awaited_once()
        typo2.reply.assert_not_awaited()
    finally:
        GameService.cleanup_match_cache(match.match_id)

    # 4. MediaService TelegramRetryAfter pauses outgoing sends for chat without text fallback storm
    bot_429 = AsyncMock()
    bot_429.send_photo = AsyncMock(side_effect=TelegramRetryAfter(method=MagicMock(), message="Flood", retry_after=4))
    bot_429.send_message = AsyncMock()
    try:
        res = await MediaService.send_generated_image(bot_429, -100771, b"jpg", "card.jpg", "cap")
        assert res is None
        bot_429.send_message.assert_not_awaited()
        assert MediaService._is_chat_backed_off(-100771) is True
    finally:
        MediaService._chat_backoff_until.pop(-100771, None)

    # 5. AuthMiddleware compact _seen_users avoids keeping full user dicts in _seen_user_records
    iso_db = JSONDatabaseManager(data_dir=tmp_path / "lean_auth")
    auth_mw = AuthMiddleware()
    u_obj = MagicMock(id=712999, username="lean_u", full_name="Lean U", first_name="Lean")
    ev = MagicMock(spec=Message, chat=MagicMock(id=712999, type="private"), text="/stats")
    try:
        with patch("bot.middlewares.auth_middleware.db", iso_db), \
             patch("bot.services.stats_service.db", iso_db):
            assert await auth_mw(ok_handler, ev, {"event_from_user": u_obj}) == "ok"
            assert 712999 not in AuthMiddleware._seen_user_records
    finally:
        AuthMiddleware._seen_users.pop(712999, None)

    # 6. Normal 6-ball DM over (1 ball every ~0.35s) is NOT muted by default RateLimitMiddleware
    fast_dm_rl = RateLimitMiddleware()
    fast_user = MagicMock(id=88115)
    t_now = 1000.0
    with patch("bot.middlewares.rate_limit_middleware.time.time", side_effect=lambda: t_now):
        for ball in range(6):
            msg = MagicMock(spec=Message, text=str((ball % 6) + 1), chat=dm_chat)
            msg.reply = AsyncMock()
            assert await fast_dm_rl(ok_handler, msg, {"event_from_user": fast_user}) == "ok"
            t_now += 0.35
            msg.reply.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_admin_control_center_and_all_settings(tmp_path):
    import json
    from unittest.mock import AsyncMock, MagicMock, patch
    from aiogram.types import Message
    from config.settings import settings
    from database.json_manager import JSONDatabaseManager
    from bot.handlers import admin_handlers, player_handlers
    from bot.middlewares.auth_middleware import AuthMiddleware
    from bot.middlewares.rate_limit_middleware import RateLimitMiddleware
    from bot.services import admin_panel_service, settings_service, solo_tournament_service, game_service, host_tournament_service
    from bot.services.media_service import MediaService
    from bot.services.settings_service import AdminSettingsService, SETTING_SPECS
    from game_engine.engine import GameEngine

    iso_db = JSONDatabaseManager(data_dir=tmp_path / "admin_center")
    await iso_db.save("users", {
        "7001": {"user_id": 7001, "username": "player_alpha", "is_banned": False},
        "7002": {"user_id": 7002, "username": "player_bravo", "is_banned": False},
    })
    await iso_db.save("statistics", {
        "7001": {"matches_played": 5, "matches_won": 3, "total_runs": 120, "total_wickets": 2},
    })

    owner = MagicMock(id=999001, username=settings.SUPER_ADMIN_USERNAME.lstrip("@"))
    if settings.SUPER_ADMIN_ID:
        owner.id = settings.SUPER_ADMIN_ID
    promo_admin = MagicMock(id=888555, username="helper_admin")
    await iso_db.save("admins", {
        "888555": {"user_id": 888555, "username": "helper_admin", "role": "admin", "is_active": True}
    })

    rl_inst = RateLimitMiddleware()
    try:
        with patch.object(settings_service, "db", iso_db), \
             patch.object(admin_panel_service, "db", iso_db), \
             patch.object(admin_handlers, "db", iso_db), \
             patch.object(player_handlers, "db", iso_db), \
             patch("bot.middlewares.auth_middleware.db", iso_db), \
             patch("bot.services.stats_service.db", iso_db), \
             patch("bot.services.tournament_service.db", iso_db), \
             patch.object(solo_tournament_service, "db", iso_db), \
             patch.object(host_tournament_service, "db", iso_db), \
             patch.object(game_service, "db", iso_db):

            # 1. /admin opens complete dashboard; /settings opens categorized settings
            adm_msg = MagicMock(spec=Message, from_user=owner, chat=MagicMock(id=owner.id, type="private"), message_id=10, text="/admin")
            adm_msg.answer = AsyncMock()
            await admin_handlers.cmd_admin(adm_msg)
            dash_txt = adm_msg.answer.call_args[0][0]
            assert "SUPER ADMIN DASHBOARD" in dash_txt
            dash_kb = adm_msg.answer.call_args.kwargs["reply_markup"]
            flat_cbs = [btn.callback_data for row in dash_kb.inline_keyboard for btn in row]
            for req_cb in ("admin:players", "admin:hosts", "admin:tournaments", "admin:matches", "admin:settings", "admin:broadcast", "admin:backup_menu", "admin:ram_clean"):
                assert req_cb in flat_cbs

            # 2. All 22 settings are exposed across modes/rules/spam/media & via /set
            set_list_msg = MagicMock(spec=Message, from_user=owner, chat=MagicMock(id=owner.id, type="private"), message_id=11, text="/set")
            set_list_msg.answer = AsyncMock()
            await admin_handlers.cmd_set_setting(set_list_msg)
            listed = set_list_msg.answer.call_args[0][0]
            for key in SETTING_SPECS:
                assert key in listed

            # 3. Promoted admin cannot toggle owner-only bot_enabled, while Owner can
            cb_denied = MagicMock(from_user=promo_admin, data="admin:tg:modes:bot_enabled", message=MagicMock(chat=MagicMock(id=promo_admin.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_denied)
            assert "Bot Owner" in cb_denied.answer.call_args[0][0]

            # Toggle maintenance_mode ON -> regular player blocked from launches, admin allowed
            cb_maint = MagicMock(from_user=owner, data="admin:tg:modes:maintenance_mode", message=MagicMock(chat=MagicMock(id=owner.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_maint)
            ok_user, reason_user, _ = await player_handlers._check_launch_gate("solo", 7001, "player_alpha")
            assert ok_user is False and "Maintenance" in reason_user
            ok_adm, _, _ = await player_handlers._check_launch_gate("solo", owner.id, owner.username)
            assert ok_adm is True
            # Disable maintenance, disable solo_mode -> everyone blocked from solo launch
            await AdminSettingsService.set_setting("maintenance_mode", False)
            await AdminSettingsService.set_setting("solo_mode_enabled", False)
            ok_solo, solo_reason, _ = await player_handlers._check_launch_gate("solo", owner.id, owner.username)
            assert ok_solo is False and "Solo" in solo_reason

            # 4. Preset & custom pending-input update propagates to runtime services
            cb_maxballs = MagicMock(from_user=owner, data="admin:sv:max_balls:24", message=MagicMock(chat=MagicMock(id=owner.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_maxballs)
            assert (await iso_db.load("settings"))["max_balls"] == 24

            cb_prompt = MagicMock(from_user=owner, data="admin:pr:turn_timeout_seconds", message=MagicMock(chat=MagicMock(id=owner.id), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_prompt)
            custom_msg = MagicMock(spec=Message, from_user=owner, chat=MagicMock(id=owner.id), text="45", message_id=15)
            custom_msg.answer = AsyncMock()
            assert admin_handlers._has_pending_admin_input(custom_msg) is True
            await admin_handlers.on_pending_admin_input(custom_msg)
            assert (await iso_db.load("settings"))["turn_timeout_seconds"] == 45
            assert game_service.GameService.TURN_TIMEOUT_SECONDS == 45

            # Anti-spam & media toggles sync live
            await AdminSettingsService.set_setting("dm_digit_limit_seconds", 0.5)
            assert rl_inst.dm_digit_limit_seconds == 0.5
            await AdminSettingsService.set_setting("antispam_enabled", False)
            assert rl_inst.enabled is False
            await AdminSettingsService.set_setting("media_images_enabled", False)
            await AdminSettingsService.set_setting("media_videos_enabled", False)
            assert MediaService.IMAGES_ENABLED is False
            assert MediaService.VIDEOS_ENABLED is False

            dummy_bot = AsyncMock()
            dummy_bot.send_message = AsyncMock(return_value=MagicMock(message_id=50))
            dummy_bot.send_photo = AsyncMock()
            dummy_bot.send_animation = AsyncMock()
            await MediaService.send_generated_image(dummy_bot, -1001, b"x", "a.jpg", "text fallback")
            await MediaService.send_video_or_animation(dummy_bot, -1001, "6", "six fallback")
            dummy_bot.send_photo.assert_not_awaited()
            dummy_bot.send_animation.assert_not_awaited()
            assert dummy_bot.send_message.await_count == 2

            # 5. Player ban/host/reset, match pause/override/cancel, JSON export & reset defaults
            cb_ban = MagicMock(from_user=owner, data="admin:plb:7001:0", message=MagicMock(chat=MagicMock(id=owner.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_ban)
            assert (await iso_db.load("users"))["7001"]["is_banned"] is True

            cb_host = MagicMock(from_user=owner, data="admin:plh:7002:0", message=MagicMock(chat=MagicMock(id=owner.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_host)
            assert (await iso_db.load("hosts"))["7002"]["is_active"] is True

            live_m = GameEngine.create_match("m_adm_1", 7001, "player_alpha", 7002, "player_bravo", group_chat_id=-10099)
            await game_service.GameService.save_match(live_m, flush_disk=True)
            cb_pause = MagicMock(from_user=owner, data="admin:mtpr:m_adm_1", bot=dummy_bot, message=MagicMock(chat=MagicMock(id=owner.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_pause)
            assert (await game_service.GameService.get_match("m_adm_1")).status.value == "paused"

            cb_win = MagicMock(from_user=owner, data="admin:mtw2:m_adm_1", bot=dummy_bot, message=MagicMock(chat=MagicMock(id=owner.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_win)
            assert "m_adm_1" not in await iso_db.load("active_matches")
            assert "m_adm_1" not in await iso_db.load("matches")
            audit_list = await iso_db.load("audit_logs")
            ovr_logs = [a for a in audit_list if a.get("action") == "override_match_winner" and a.get("target") == "m_adm_1"]
            assert ovr_logs and ovr_logs[-1]["details"]["winner_id"] == 7002

            raw_export, fname = await admin_panel_service.AdminPanelService.build_export_json_bytes()
            assert fname.endswith(".json")
            assert "tables" in json.loads(raw_export.decode("utf-8"))

            cb_rst = MagicMock(from_user=owner, data="admin:rst_ok", message=MagicMock(chat=MagicMock(id=owner.id), edit_text=AsyncMock(), reply=AsyncMock()), answer=AsyncMock())
            await admin_handlers.on_admin_callback(cb_rst)
            reset_s = await iso_db.load("settings")
            assert reset_s["max_balls"] == settings.DEFAULT_MAX_BALLS
            assert reset_s["solo_mode_enabled"] is True
    finally:
        RateLimitMiddleware.apply_runtime_settings(AdminSettingsService.get_defaults())
        MediaService.IMAGES_ENABLED = True
        MediaService.VIDEOS_ENABLED = True
        game_service.GameService.TURN_TIMEOUT_SECONDS = 60
        game_service.GameService.cleanup_match_cache("m_adm_1")
        AuthMiddleware._settings_ver = (-1, -1)
        admin_handlers._pending_admin_inputs.clear()


@pytest.mark.asyncio
async def test_health_unlimited_resilient_no_spam_and_reliable_inputs_commands(tmp_path, monkeypatch):
    import asyncio
    import time
    from unittest.mock import AsyncMock, MagicMock, patch
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.types import CallbackQuery, Message, Update
    from bot import setup_bot
    from bot.handlers import admin_handlers, game_handlers
    from bot.middlewares.rate_limit_middleware import RateLimitMiddleware
    from bot.services.game_service import GameService
    from config.settings import settings
    from database.json_manager import JSONDatabaseManager
    from game_engine.engine import GameEngine

    # 1. /health has zero tick limit, survives >5 network errors, and completely bypasses RateLimitMiddleware
    rl = RateLimitMiddleware()
    ok_handler = AsyncMock(return_value="ok")
    spam_uid = 994411
    rl.muted_until[spam_uid] = time.time() + 60.0
    dm_chat = MagicMock(id=spam_uid, type="private")
    try:
        for _ in range(20):
            h_msg = MagicMock(spec=Message, text="/health", chat=dm_chat)
            h_msg.reply = AsyncMock()
            assert await rl(ok_handler, h_msg, {"event_from_user": MagicMock(id=spam_uid)}) == "ok"
            h_msg.reply.assert_not_awaited()
            hs_cb = MagicMock(spec=CallbackQuery, data=f"health_stop:{spam_uid}", message=MagicMock(chat=dm_chat))
            hs_cb.answer = AsyncMock()
            assert await rl(ok_handler, hs_cb, {"event_from_user": MagicMock(id=spam_uid)}) == "ok"
    finally:
        rl.muted_until.pop(spam_uid, None)

    monkeypatch.setattr(admin_handlers, "_HEALTH_TICK_INTERVAL_SECONDS", 0.005)
    monkeypatch.setattr(admin_handlers, "_HEALTH_ERROR_BACKOFF_BASE_SECONDS", 0.002)
    monkeypatch.setattr(settings, "SUPER_ADMIN_ID", spam_uid)
    fake_bot = MagicMock()
    calls = {"n": 0}

    async def _flaky_edit(**kwargs):
        calls["n"] += 1
        if calls["n"] <= 6:
            raise TelegramNetworkError(method=MagicMock(), message="temp drop")
        return True

    fake_bot.edit_message_text = AsyncMock(side_effect=_flaky_edit)
    h_owner_msg = MagicMock(spec=Message, text="/health", chat=dm_chat, bot=fake_bot)
    h_owner_msg.from_user = MagicMock(id=spam_uid, username="OwnerHealth", full_name="Owner", first_name="Owner")
    h_owner_msg.answer = AsyncMock(return_value=MagicMock(message_id=8801, chat=dm_chat))
    await admin_handlers.cmd_health(h_owner_msg)
    for _ in range(80):
        if calls["n"] >= 7:
            break
        await asyncio.sleep(0.005)
    assert admin_handlers.has_active_health_monitor(spam_uid) is True
    assert calls["n"] >= 7
    await admin_handlers.stop_health_monitor(spam_uid, reason="done")

    # 2. Casual group chat & quick commands/digits do NOT silently drop valid commands or gameplay numbers
    grp_chat = MagicMock(id=-100555666, type="supergroup")
    p_user = MagicMock(id=994422)
    for idx in range(12):
        chat_msg = MagicMock(spec=Message, text=f"nice shot bro {idx}", chat=grp_chat)
        chat_msg.reply = AsyncMock()
        assert await rl(ok_handler, chat_msg, {"event_from_user": p_user}) == "ok"
    assert p_user.id not in rl.muted_until

    dm_p = MagicMock(id=994422, type="private")
    assert await rl(ok_handler, MagicMock(spec=Message, text="6", chat=dm_p), {"event_from_user": p_user}) == "ok"
    score_msg = MagicMock(spec=Message, text="/score", chat=grp_chat)
    score_msg.reply = AsyncMock()
    assert await rl(ok_handler, score_msg, {"event_from_user": p_user}) == "ok"
    assert await rl(ok_handler, MagicMock(spec=Message, text="/Stats", chat=dm_p), {"event_from_user": p_user}) == "ok"

    # 3. Case-insensitive Command dispatch + _in_flight_turns unlocked before prompt + helpful phase hint
    from bot.bot_instance import create_bot
    from bot.handlers.player_handlers import router as player_router
    if player_router.parent_router is not None:
        dp = player_router.parent_router
        bot = create_bot()
    else:
        bot, dp = setup_bot()
    sent_methods = []

    async def fake_req(b, method, **kwargs):
        name = type(method).__name__
        sent_methods.append(name)
        if name == "SendPhoto":
            return MagicMock(message_id=301, photo=[MagicMock(file_id="fid_start_1")])
        if name == "SendAnimation":
            return MagicMock(message_id=302, animation=MagicMock(file_id="anim_1"))
        return MagicMock(message_id=301, text="ok")

    bot.session.make_request = AsyncMock(side_effect=fake_req)
    iso_db = JSONDatabaseManager(data_dir=tmp_path / "cmd_case_test")
    with patch("database.json_manager.db", iso_db), \
         patch("bot.middlewares.auth_middleware.db", iso_db), \
         patch("bot.services.stats_service.db", iso_db), \
         patch("bot.handlers.player_handlers.db", iso_db):
        upd = Update.model_validate({
            "update_id": 901,
            "message": {
                "message_id": 901,
                "date": int(time.time()),
                "chat": {"id": 994433, "type": "private"},
                "from": {"id": 994433, "is_bot": False, "first_name": "Case", "username": "case_user"},
                "text": "/Start",
            },
        })
        await dp.feed_update(bot, upd)
    assert any(m in sent_methods for m in ("SendPhoto", "SendMessage"))

    m_hint = GameEngine.create_match("m_hint_1", 994444, "BatWait", 994455, "BowlFirst", group_chat_id=-100888777)
    GameService.active_matches[m_hint.match_id] = m_hint
    GameService._refresh_match_indexes(m_hint)
    try:
        early_bat = MagicMock(spec=Message, text="4", chat=MagicMock(id=-100888777, type="supergroup"))
        early_bat.from_user = MagicMock(id=994444)
        early_bat.reply = AsyncMock(return_value=MagicMock(message_id=404))
        await game_handlers.on_group_typed_input(early_bat, bot)
        early_bat.reply.assert_awaited_once()
        assert "Waiting for" in early_bat.reply.await_args.args[0]

        GameService._in_flight_turns.add(m_hint.match_id)
        await GameService.prompt_bowler(m_hint, bot)
        assert m_hint.match_id not in GameService._in_flight_turns
    finally:
        GameService.cleanup_match_cache(m_hint.match_id)

