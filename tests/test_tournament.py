import pytest
from bot.services.tournament_service import TournamentService
from database.json_manager import db

def test_bracket_generation_even():
    players = [
        {"user_id": 1, "username": "p1"},
        {"user_id": 2, "username": "p2"},
        {"user_id": 3, "username": "p3"},
        {"user_id": 4, "username": "p4"}
    ]
    fixtures, byes = TournamentService.generate_single_elimination_bracket(players, shuffle=False)
    assert len(fixtures) == 2
    assert len(byes) == 0
    assert fixtures[0]["player1"]["username"] == "p1"
    assert fixtures[0]["player2"]["username"] == "p2"

def test_bracket_generation_odd_with_byes():
    players = [
        {"user_id": 1, "username": "p1"},
        {"user_id": 2, "username": "p2"},
        {"user_id": 3, "username": "p3"}
    ]
    # For 3 players, next power of 2 is 4, so 1 bye awarded, 1 match played
    fixtures, byes = TournamentService.generate_single_elimination_bracket(players, shuffle=False)
    assert len(byes) == 1
    assert len(fixtures) == 1
    assert byes[0]["username"] == "p1"
    assert fixtures[0]["player1"]["username"] == "p2"
    assert fixtures[0]["player2"]["username"] == "p3"

@pytest.mark.asyncio
async def test_dynamic_group_binding():
    t = await TournamentService.create_tournament(
        tournament_id="t_dyn_1",
        name="Dynamic Arena Cup",
        description="Test",
        mode="solo",
        group_chat_id=None,
        creator_id=123
    )
    assert t["group_chat_id"] is None

    # Host or Admin binds to group -100999888
    tournaments = await db.load("tournaments")
    tournaments["t_dyn_1"]["group_chat_id"] = -100999888
    await db.save("tournaments", tournaments)

    reloaded = await db.get("tournaments", "t_dyn_1")
    assert reloaded["group_chat_id"] == -100999888

@pytest.mark.asyncio
async def test_host_claim_and_team_commands():
    import uuid
    from bot.services.host_tournament_service import HostTournamentService

    t_id = f"t_host_test_{uuid.uuid4().hex[:6]}"
    await TournamentService.create_tournament(
        tournament_id=t_id,
        name="Host Championship Test",
        description="Testing host flow",
        mode="host",
        group_chat_id=-10012345,
        creator_id=999
    )

    # 1. Add players to Team A and Team B
    success, msg = await HostTournamentService.manage_teams(t_id, "Team A", "add", 101, "virat")
    assert success
    success, msg = await HostTournamentService.manage_teams(t_id, "Team A", "add", 102, "rohit")
    assert success
    success, msg = await HostTournamentService.manage_teams(t_id, "Team B", "add", 201, "bumrah")
    assert success
    success, msg = await HostTournamentService.manage_teams(t_id, "Team B", "add", 202, "shami")
    assert success

    # 2. Set Captains
    success, msg = await HostTournamentService.set_captain(t_id, "Team A", 101, "virat")
    assert success
    success, msg = await HostTournamentService.set_captain(t_id, "Team B", 201, "bumrah")
    assert success

    # 3. Verify teams and captains
    teams = await HostTournamentService.get_teams(t_id)
    assert len(teams["Team A"]) == 2
    assert len(teams["Team B"]) == 2
    assert teams["captains"]["Team A"]["username"] == "virat"
    assert teams["captains"]["Team B"]["username"] == "bumrah"

@pytest.mark.asyncio
async def test_solo_force_start_and_countdown_registration():
    import uuid
    from unittest.mock import AsyncMock, MagicMock
    from bot.services.solo_tournament_service import SoloTournamentService

    mock_bot = AsyncMock()
    mock_bot.send_message.return_value = MagicMock(message_id=12345)
    mock_bot.send_photo.return_value = MagicMock(message_id=12345, photo=None)
    t_id = f"t_solo_force_{uuid.uuid4().hex[:6]}"
    await TournamentService.create_tournament(
        tournament_id=t_id,
        name="Force Start Cup",
        description="Test solo force start",
        mode="solo",
        group_chat_id=-100555666,
        creator_id=777
    )

    # Creator joins and starts countdown with 1 player
    ok, _ = await TournamentService.register_player(t_id, 777, "creator777")
    assert ok
    ok, msg = await SoloTournamentService.start_countdown(t_id, mock_bot, -100555666)
    assert ok

    # Force start with < 2 players should fail even for an admin
    ok, msg = await SoloTournamentService.force_start(t_id, mock_bot, actor_id=777, actor_username="creator777", is_group_admin=True)
    assert not ok
    assert "at least 2" in msg

    # Second player registers during 'countdown' status
    ok, _ = await TournamentService.register_player(t_id, 888, "challenger888")
    assert ok

    # Non-admin creator cannot force start
    ok, msg = await SoloTournamentService.force_start(t_id, mock_bot, actor_id=777, actor_username="creator777", is_group_admin=False)
    assert not ok
    assert "group admins" in msg.lower()

    # @prathamesh63 (or group admin) force starts with 2 players
    ok, msg = await SoloTournamentService.force_start(t_id, mock_bot, actor_id=99999, actor_username="prathamesh63", is_group_admin=False)
    assert ok
    t = await db.get("tournaments", t_id)
    assert t["status"] == "active"

    # Cancel any leftover countdown task and clean test match from active_matches
    task = SoloTournamentService._running_countdowns.pop(t_id, None)
    if task and not task.done():
        task.cancel()
    from bot.services.game_service import GameService
    sr_mid = f"sr_{t_id}"
    GameService.cleanup_match_cache(sr_mid)
    active_m = await db.load("active_matches")
    if sr_mid in active_m:
        active_m.pop(sr_mid, None)
        await db.save("active_matches", active_m)
    tourns = await db.load("tournaments")
    if t_id in tourns:
        tourns.pop(t_id, None)
        await db.save("tournaments", tourns)

@pytest.mark.asyncio
async def test_team_max_11_remove_swap_and_ball_batching():
    import uuid
    from bot.services.host_tournament_service import HostTournamentService
    from bot.services.game_service import GameService

    t_id = f"t_cap11_{uuid.uuid4().hex[:6]}"
    await TournamentService.create_tournament(
        tournament_id=t_id,
        name="11 Squad Cup",
        description="Test 11 cap and swap",
        mode="host",
        group_chat_id=-100777888,
        creator_id=500
    )

    # Add 11 players to Team A
    for i in range(1, 12):
        ok, _ = await HostTournamentService.manage_teams(t_id, "Team A", "add", 1000 + i, f"a_player_{i}")
        assert ok

    # 12th player must be rejected
    ok, msg = await HostTournamentService.manage_teams(t_id, "Team A", "add", 1012, "a_player_12")
    assert not ok
    assert "11" in msg

    # Set player 1 as Captain, then swap slot #1 with a substitute
    await HostTournamentService.set_captain(t_id, "Team A", 1001, "a_player_1")
    ok, swap_msg = await HostTournamentService.swap_player(t_id, 1, 2001, "sub_impact")
    assert ok
    teams = await HostTournamentService.get_teams(t_id)
    assert teams["Team A"][0]["username"] == "sub_impact"
    assert teams["captains"]["Team A"]["username"] == "sub_impact"

    # Remove player from Team A
    ok, _ = await HostTournamentService.manage_teams(t_id, "Team A", "remove", 1002, "a_player_2")
    assert ok
    teams = await HostTournamentService.get_teams(t_id)
    assert len(teams["Team A"]) == 10

    # Verify zero previous ball_history writes on flush_pending_balls
    GameService._pending_balls.append({"ball_id": "batch_b1", "runs": 6})
    await GameService.flush_pending_balls()
    assert len(GameService._pending_balls) == 0
    history = await db.load("ball_history")
    assert not any(b.get("ball_id") == "batch_b1" for b in history)


def test_solo_rotation_out_over_and_midover_bowler_takeover():
    from game_engine.engine import GameEngine
    from game_engine.models import MatchStatus
    from game_engine.scoreboard import ScoreboardFormatter
    from game_engine.scoreboard_image import ScoreboardImageGenerator

    roster = [
        {"user_id": 1, "username": "p1"},
        {"user_id": 2, "username": "p2"},
        {"user_id": 3, "username": "p3"},
        {"user_id": 4, "username": "p4"},
    ]

    # Scenario A: 6-ball over completes -> batsman stays, bowler rotates 2 -> 3
    m1 = GameEngine.create_solo_rotation_match("sr_test_1", roster, tournament_id="t1")
    assert m1.current_batsman_username == "p1"
    assert m1.current_bowler_username == "p2"

    for _ in range(6):
        GameEngine.record_bowler_choice(m1, 2, 1)
        ok, _, _ = GameEngine.record_batsman_choice(m1, 1, 4)
        assert ok

    assert m1.solo_completed_overs == 1
    assert m1.solo_over_balls == 0
    assert m1.current_batsman_username == "p1"  # Batsman only changes on OUT!
    assert m1.current_bowler_username == "p3"   # Bowler rotated 2 -> 3 after 6 balls
    assert m1.solo_player_stats["1"]["runs"] == 24

    # Ball 1 & 2 of Over 2: P3 bowls ball 1 (2 runs), ball 2 (P1 OUT!)
    GameEngine.record_bowler_choice(m1, 3, 2)
    GameEngine.record_batsman_choice(m1, 1, 5)
    GameEngine.record_bowler_choice(m1, 3, 4)
    GameEngine.record_batsman_choice(m1, 1, 4)  # Wicket!
    assert m1.current_batsman_username == "p2"  # 1 out -> 2 bats
    assert m1.current_bowler_username == "p3"   # P3 != P2, so P3 continues Over 2!
    assert m1.solo_over_balls == 2              # Over still continues (4 balls left)
    assert m1.first_innings.runs == 0           # Fresh batting score for P2

    # P3 finishes remaining 4 balls of Over 2 -> Over 2 completes -> rotates to P4
    for _ in range(4):
        GameEngine.record_bowler_choice(m1, 3, 1)
        GameEngine.record_batsman_choice(m1, 2, 2)
    assert m1.solo_completed_overs == 2
    assert m1.solo_over_balls == 0
    assert m1.current_batsman_username == "p2"
    assert m1.current_bowler_username == "p4"

    # Scenario B: Mid-over wicket where new batsman WAS bowling -> next bowler takes over remaining over
    m2 = GameEngine.create_solo_rotation_match("sr_test_2", roster, tournament_id="t2")
    # Ball 1 of Over 1: P2 bowls to P1 -> 6 runs
    GameEngine.record_bowler_choice(m2, 2, 1)
    GameEngine.record_batsman_choice(m2, 1, 6)
    # Ball 2 of Over 1: P2 bowls 3, P1 bats 3 -> OUT!
    GameEngine.record_bowler_choice(m2, 2, 3)
    GameEngine.record_batsman_choice(m2, 1, 3)

    assert m2.current_batsman_username == "p2"  # P2 becomes batsman
    assert m2.solo_over_balls == 2              # Over 1 still at 2/6 balls
    assert m2.current_bowler_username == "p3"   # P3 took over remaining 4 balls of Over 1!

    # P3 finishes remaining 4 balls of Over 1 (balls 3..6)
    for _ in range(4):
        GameEngine.record_bowler_choice(m2, 3, 2)
        GameEngine.record_batsman_choice(m2, 2, 6)
    assert m2.solo_completed_overs == 1
    assert m2.solo_over_balls == 0
    assert m2.current_batsman_username == "p2"
    assert m2.current_bowler_username == "p4"   # Cycle: P3 -> P4

    # Get P2 out to P4 -> P3 bats -> P4 finishes 5 balls -> over completes -> bowler cycles to P1!
    GameEngine.record_bowler_choice(m2, 4, 5)
    GameEngine.record_batsman_choice(m2, 2, 5)  # P2 out on 24 runs!
    assert m2.current_batsman_username == "p3"
    assert m2.current_bowler_username == "p4"
    assert m2.solo_over_balls == 1

    for _ in range(5):
        GameEngine.record_bowler_choice(m2, 4, 1)
        GameEngine.record_batsman_choice(m2, 3, 2)
    assert m2.solo_completed_overs == 2
    assert m2.current_bowler_username == "p1"   # Cycle wrapped around to P1!

    # Get P3 out -> P4 bats -> get P4 out -> match completes, P2 (24 runs) wins!
    GameEngine.record_bowler_choice(m2, 1, 3)
    GameEngine.record_batsman_choice(m2, 3, 3)  # P3 out (10 runs)
    assert m2.current_batsman_username == "p4"
    assert m2.current_bowler_username == "p1"

    GameEngine.record_bowler_choice(m2, 1, 4)
    GameEngine.record_batsman_choice(m2, 4, 4)  # P4 out (0 runs)
    assert m2.status == MatchStatus.COMPLETED
    assert m2.winner_username == "p2"

    # Verify text & image scoreboards render cleanly for solo rotation
    sb = ScoreboardFormatter.format_match_summary(m2)
    assert "p2" in sb
    img_over = ScoreboardImageGenerator.render_over_card(m2, m2.first_innings)
    img_match = ScoreboardImageGenerator.render_match_card(m2)
    assert img_over.startswith(b"\xff\xd8\xff")
    assert img_match.startswith(b"\xff\xd8\xff")


@pytest.mark.asyncio
async def test_single_message_live_roster_clickable_profiles_and_join_notice():
    import uuid
    from unittest.mock import AsyncMock, MagicMock
    from bot.services.solo_tournament_service import SoloTournamentService
    from bot.handlers.player_handlers import on_tournament_register
    from bot.handlers.host_handlers import format_teams_roster_card

    mock_bot = AsyncMock()
    mock_bot.send_photo.return_value = MagicMock(message_id=7771, photo=None)
    mock_bot.send_message.return_value = MagicMock(message_id=7772)

    t_id = f"t_live_{uuid.uuid4().hex[:6]}"
    await TournamentService.create_tournament(t_id, "Solo Cup #a92c", "Test", "solo", -100777111, 101)
    await SoloTournamentService.start_countdown(t_id, mock_bot, -100777111)

    # Second player clicks Register -> same countdown message updated with clickable tg://user link + join notice
    cb = MagicMock()
    cb.data = f"treg:{t_id}"
    cb.from_user = MagicMock(id=202, username=None, full_name="PRathames", first_name="PRathames", last_name=None)
    cb.message = MagicMock(chat=MagicMock(id=-100777111))
    cb.answer = AsyncMock()
    await on_tournament_register(cb, mock_bot)

    # Verify same countdown_message_id (7771) edited in place with clickable profile link
    assert mock_bot.edit_message_caption.await_count >= 1
    cap_arg = mock_bot.edit_message_caption.call_args.kwargs["caption"]
    assert 'href="tg://user?id=202"' in cap_arg and "PRathames" in cap_arg

    # Verify specific player joined message sent
    sent_texts = [c.kwargs.get("text", "") for c in mock_bot.send_message.await_args_list]
    assert any('href="tg://user?id=202"' in txt and "joined" in txt for txt in sent_texts)

    # Verify host tournament roster card also uses clickable profile links
    card = format_teams_roster_card(
        {"name": "Team Cup", "max_balls": 36, "host_id": 101, "host_username": "HostOne"},
        {"Team A": [{"user_id": 202, "username": "PRathames"}], "Team B": [], "captains": {}}
    )
    assert 'href="tg://user?id=101"' in card and 'href="tg://user?id=202"' in card

    task = SoloTournamentService._running_countdowns.pop(t_id, None)
    if task and not task.done():
        task.cancel()


@pytest.mark.asyncio
async def test_team_match_live_roster_names_toss_and_one_tap_appoint():
    import random
    import uuid
    from unittest.mock import AsyncMock, MagicMock, patch
    from bot.handlers.host_handlers import (
        on_claim_host, cmd_teamname_a, cmd_teamname_b,
        cmd_add_team_a, cmd_add_team_b, cmd_host_start_match,
        cmd_appoint_bowler, on_appoint_pick,
    )
    from bot.handlers.player_handlers import cmd_toss, on_toss_call, on_toss_pick, _active_tosses
    from bot.services.game_service import GameService
    from bot.services.stats_service import StatsService
    from game_engine.scoreboard import ScoreboardFormatter

    chat_id = -100000000 - random.randint(100000, 999999)
    host_id = 9001
    p_a1, p_a2 = 9101, 9102
    p_b1, p_b2 = 9201, 9202
    for uid, uname in [(p_a1, "AlphaOne"), (p_a2, "AlphaTwo"), (p_b1, "BetaOne"), (p_b2, "BetaTwo")]:
        await StatsService.get_or_create_user(uid, uname, uname)

    t_id = f"t_tm_{uuid.uuid4().hex[:6]}"
    await TournamentService.create_tournament(t_id, "Team Cup #1", "Team Battle", "host", chat_id, host_id)

    mock_bot = AsyncMock()
    mock_bot.send_message.return_value = MagicMock(message_id=5001)
    mock_bot.edit_message_text.return_value = MagicMock(message_id=5001)
    mock_bot._me = MagicMock(username="IPL_CS_BOT")
    live_match = None

    try:
        # 1. Host claims tournament -> single live roster message posted immediately
        claim_cb = MagicMock()
        claim_cb.data = f"claim_host:{t_id}"
        claim_cb.from_user = MagicMock(id=host_id, username="HostCap", full_name="HostCap", first_name="HostCap", last_name=None)
        claim_cb.message = MagicMock(chat=MagicMock(id=chat_id))
        claim_cb.message.edit_text = AsyncMock()
        claim_cb.message.answer = AsyncMock(return_value=MagicMock(message_id=5001))
        claim_cb.bot = mock_bot
        claim_cb.answer = AsyncMock()
        await on_claim_host(claim_cb)

        t_loaded = await db.get("tournaments", t_id)
        assert t_loaded.get("roster_message_id") == 5001

        # 2. Custom team names edit same single roster card in-place
        for cmd_fn, cmd_txt in [(cmd_teamname_a, "/teamname_a Challengers"), (cmd_teamname_b, "/teamname_b Royals")]:
            m = MagicMock()
            m.from_user = MagicMock(id=host_id, username="HostCap")
            m.chat = MagicMock(id=chat_id, type="supergroup")
            m.text = cmd_txt
            m.reply_to_message = None
            m.bot = mock_bot
            m.answer = AsyncMock()
            await cmd_fn(m)
        assert mock_bot.edit_message_text.await_count >= 2
        assert "CHALLENGERS" in mock_bot.edit_message_text.call_args.kwargs["text"]
        assert "ROYALS" in mock_bot.edit_message_text.call_args.kwargs["text"]

        # 3. Add members -> edits single live roster + posts specific join message
        for cmd_fn, cmd_txt in [(cmd_add_team_a, "/add_a @AlphaOne @AlphaTwo"), (cmd_add_team_b, "/add_b @BetaOne @BetaTwo")]:
            m = MagicMock()
            m.from_user = MagicMock(id=host_id, username="HostCap")
            m.chat = MagicMock(id=chat_id, type="supergroup")
            m.text = cmd_txt
            m.reply_to_message = None
            m.bot = mock_bot
            m.answer = AsyncMock()
            await cmd_fn(m)
            assert "joined" in m.answer.call_args[0][0]

        # 4. /toss links to Host Tournament and locks Team B (Royals) batting first
        toss_msg = MagicMock()
        toss_msg.from_user = MagicMock(id=host_id, username="HostCap", full_name="HostCap", first_name="HostCap", last_name=None)
        toss_msg.chat = MagicMock(id=chat_id, type="supergroup")
        toss_msg.text = "/toss"
        toss_msg.reply_to_message = None
        toss_msg.answer = AsyncMock()
        await cmd_toss(toss_msg)
        toss_id = list(_active_tosses.keys())[-1]

        call_cb = MagicMock()
        call_cb.data = f"toss_call:{toss_id}:heads"
        call_cb.from_user = MagicMock(id=host_id)
        call_cb.message = MagicMock(edit_text=AsyncMock())
        call_cb.answer = AsyncMock()
        with patch("bot.handlers.player_handlers.random.choice", return_value="tails"):
            await on_toss_call(call_cb)  # Team B (BetaOne) wins toss!

        pick_cb = MagicMock()
        pick_cb.data = f"toss_pick:{toss_id}:bat"
        pick_cb.from_user = MagicMock(id=p_b1, username="BetaOne")
        pick_cb.bot = mock_bot
        pick_cb.message = MagicMock(edit_text=AsyncMock())
        pick_cb.answer = AsyncMock()
        await on_toss_pick(pick_cb)

        # 5. /start_match uses toss result (Royals batting 1st) & displays all team members
        start_msg = MagicMock()
        start_msg.from_user = MagicMock(id=host_id, username="HostCap")
        start_msg.chat = MagicMock(id=chat_id, type="supergroup")
        start_msg.text = "/start_match"
        start_msg.reply_to_message = None
        start_msg.answer = AsyncMock()
        await cmd_host_start_match(start_msg, mock_bot)
        launch_txt = start_msg.answer.call_args[0][0]
        assert "Royals" in launch_txt and "Challengers" in launch_txt
        assert "AlphaTwo" in launch_txt and "BetaTwo" in launch_txt

        live_match = next(m for m in GameService.active_matches.values() if m.tournament_id == t_id)
        assert live_match.team1_name == "Royals"
        assert live_match.team2_name == "Challengers"
        assert live_match.current_batsman_id == p_b1
        sb = ScoreboardFormatter.format_live_scoreboard(live_match)
        assert "Royals" in sb and "Challengers" in sb

        # 6. /appoint_bowler with no args opens 1-tap teammate picker -> tap updates bowler
        app_msg = MagicMock()
        app_msg.from_user = MagicMock(id=host_id, username="HostCap")
        app_msg.chat = MagicMock(id=chat_id)
        app_msg.text = "/appoint_bowler"
        app_msg.reply_to_message = None
        app_msg.answer = AsyncMock()
        await cmd_appoint_bowler(app_msg, mock_bot)
        picker_kb = app_msg.answer.call_args.kwargs["reply_markup"]
        btn_callbacks = [b.callback_data for row in picker_kb.inline_keyboard for b in row]
        assert f"appoint_pick:{live_match.match_id}:bowler:{p_a2}" in btn_callbacks

        tap_cb = MagicMock()
        tap_cb.data = f"appoint_pick:{live_match.match_id}:bowler:{p_a2}"
        tap_cb.from_user = MagicMock(id=host_id, username="HostCap")
        tap_cb.message = MagicMock(edit_text=AsyncMock())
        tap_cb.answer = AsyncMock()
        await on_appoint_pick(tap_cb, mock_bot)
        assert live_match.current_bowler_id == p_a2
    finally:
        if live_match is not None:
            GameService.cleanup_match_cache(live_match.match_id)
            await db.delete("active_matches", live_match.match_id)
        for tbl in ("tournaments", "teams"):
            d = await db.load(tbl)
            d.pop(t_id, None)
            await db.save(tbl, d)


@pytest.mark.asyncio
async def test_host_bugs_and_solo_countdown_recovery_fixes():
    import uuid
    from unittest.mock import AsyncMock, MagicMock, patch
    from bot.services.host_tournament_service import HostTournamentService
    from bot.services.solo_tournament_service import SoloTournamentService
    from bot.services.tournament_service import TournamentService
    from bot.services.game_service import GameService
    from bot.handlers.host_handlers import _apply_appointment, on_host_callback
    from game_engine.models import MatchStatus

    host_uid = 880011
    t_id = f"ht_reg_{uuid.uuid4().hex[:6]}"
    solo_tid = f"solo_rec_{uuid.uuid4().hex[:6]}"
    match_id = f"hm_rec_{uuid.uuid4().hex[:6]}"
    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock(return_value=MagicMock(message_id=301))
    mock_bot.send_animation = AsyncMock(return_value=MagicMock(message_id=302, animation=MagicMock(file_id="fid")))
    mock_bot.delete_message = AsyncMock()
    mock_bot._me = MagicMock(username="TestBot")

    try:
        # 1. assign_host merges tournaments instead of overwriting previous entries or "*"
        await HostTournamentService.assign_host(host_uid, "MultiHost", ["t_alpha"], assigned_by=1)
        await HostTournamentService.assign_host(host_uid, "MultiHost", [t_id], assigned_by=1)
        hosts = await db.load("hosts")
        assert set(hosts[str(host_uid)]["assigned_tournaments"]) == {"t_alpha", t_id}

        # Wildcard host stays wildcard even when assigned another tournament
        await HostTournamentService.assign_host(host_uid, "MultiHost", ["*"], assigned_by=1)
        await HostTournamentService.assign_host(host_uid, "MultiHost", ["t_gamma"], assigned_by=1)
        hosts = await db.load("hosts")
        assert hosts[str(host_uid)]["assigned_tournaments"] == ["*"]

        # 2. set_captain enforces MAX_TEAM_SIZE and clears opposite team & captain slot
        await TournamentService.create_tournament(t_id, "Fix Cup", "desc", "host", -100777888, host_uid, host_id=host_uid)
        for i in range(11):
            ok, _ = await HostTournamentService.manage_teams(t_id, "Team A", "add", 1000 + i, f"A{i}")
            assert ok
        ok_cap, cap_msg = await HostTournamentService.set_captain(t_id, "Team A", 2999, "OverflowCap")
        assert ok_cap is False and "maximum 11 players" in cap_msg.lower()

        await HostTournamentService.manage_teams(t_id, "Team B", "add", 3001, "CapSwap")
        await HostTournamentService.set_captain(t_id, "Team B", 3001, "CapSwap")
        ok_swap, _ = await HostTournamentService.set_captain(t_id, "Team A", 1000, "A0")
        assert ok_swap is True
        await HostTournamentService.manage_teams(t_id, "Team A", "remove", 1010, "A10")
        ok_move, _ = await HostTournamentService.set_captain(t_id, "Team A", 3001, "CapSwap")
        assert ok_move is True
        teams_data = await HostTournamentService.get_teams(t_id)
        assert all(p["user_id"] != 3001 for p in teams_data["Team B"])
        assert teams_data["captains"].get("Team B") is None

        # 3. _apply_appointment prompts bowler when role=="batsman" and pending_bowler_number is None
        m = await GameService.start_new_match(
            match_id=match_id,
            player1_id=1000,
            player1_username="A0",
            player2_id=3001,
            player2_username="CapSwap",
            group_chat_id=-100777888,
            bot=mock_bot,
            tournament_id=t_id,
        )
        m.pending_bowler_number = None
        with patch.object(GameService, "prompt_bowler", AsyncMock()) as p_bowl, \
             patch.object(GameService, "prompt_batsman_in_group", AsyncMock()) as p_bat:
            await _apply_appointment(m, 1001, "A1", "batsman", mock_bot)
            p_bowl.assert_awaited_once()
            p_bat.assert_not_awaited()
            assert m.first_innings.batsman_id == 1001

        # 4. host:pause_match, host:resume_match, host:end_match, host:dec_winner, host:finish_tourn work cleanly without "matches"
        m.winner_id = 1001
        m.winner_username = "A1"
        for act in ("pause_match", "resume_match", "end_match", "dec_winner", "finish_tourn"):
            cb = MagicMock()
            cb.from_user = MagicMock(id=host_uid, username="MultiHost")
            cb.data = f"host:{act}:{t_id}"
            cb.message = MagicMock(chat=MagicMock(id=-100777888, type="supergroup"), reply=AsyncMock())
            cb.answer = AsyncMock()
            await on_host_callback(cb, mock_bot)

        assert match_id not in GameService.active_matches
        assert match_id not in await db.load("active_matches")
        assert await db.get("matches", match_id) is None
        saved_t = await db.get("tournaments", t_id)
        assert saved_t["status"] == "completed"
        assert saved_t["champion_id"] == 1001
        assert saved_t["champion_username"] == "A1"

        # 5. SoloTournamentService recovers countdown_end_time=None without TypeError and caps caption length
        tournaments = await db.load("tournaments")
        tournaments[solo_tid] = {
            "tournament_id": solo_tid,
            "name": "<Evil Cup & More>",
            "mode": "solo",
            "status": "countdown",
            "group_chat_id": -100777999,
            "countdown_end_time": None,
        }
        await db.save("tournaments", tournaments)
        with patch.object(SoloTournamentService, "_launch_solo_tournament", AsyncMock()) as launch_mock:
            await SoloTournamentService.recover_active_countdowns(mock_bot)
            launch_mock.assert_any_await(solo_tid, mock_bot)

        many_parts = [{"user_id": 5000 + i, "username": f"LongPlayerName_{i:02d}_XYZ"} for i in range(50)]
        cap = SoloTournamentService.build_countdown_caption(tournaments[solo_tid], many_parts, 45)
        assert len(cap) <= 1024
        assert "&lt;Evil Cup &amp; More&gt;" in cap
        assert "more player" in cap
    finally:
        GameService.cleanup_match_cache(match_id)
        for tbl in ("tournaments", "teams", "hosts", "active_matches", "matches"):
            d = await db.load(tbl)
            if isinstance(d, dict):
                d.pop(t_id, None)
                d.pop(solo_tid, None)
                d.pop(str(host_uid), None)
                d.pop(match_id, None)
                await db.save(tbl, d)
