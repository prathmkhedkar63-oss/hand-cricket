import pytest
from game_engine.engine import GameEngine
from game_engine.models import MatchStatus

def test_match_creation():
    match = GameEngine.create_match(
        match_id="test_m1",
        player1_id=101,
        player1_username="player1",
        player2_id=202,
        player2_username="player2"
    )
    assert match.status == MatchStatus.IN_PROGRESS
    assert match.current_innings == 1
    assert match.current_batsman_id == 101
    assert match.current_bowler_id == 202

def test_bowler_private_choice():
    match = GameEngine.create_match("test_m2", 101, "player1", 202, "player2")
    
    # Unauthorized bowler
    success, msg = GameEngine.record_bowler_choice(match, bowler_id=999, number=4)
    assert not success

    # Valid bowler
    success, msg = GameEngine.record_bowler_choice(match, bowler_id=202, number=4)
    assert success
    assert match.pending_bowler_number == 4

def test_wicket_and_innings_switch():
    match = GameEngine.create_match("test_m3", 101, "player1", 202, "player2", wickets_per_innings=1)
    
    # Ball 1: runs scored (bowler 4, batsman 2)
    GameEngine.record_bowler_choice(match, 202, 4)
    success, msg, ball = GameEngine.record_batsman_choice(match, 101, 2)
    assert success
    assert not ball.is_wicket
    assert ball.runs_scored == 2
    assert match.first_innings.runs == 2

    # Ball 2: Wicket! (both select 3)
    GameEngine.record_bowler_choice(match, 202, 3)
    success, msg, ball = GameEngine.record_batsman_choice(match, 101, 3)
    assert success
    assert ball.is_wicket
    assert match.first_innings.is_completed
    assert match.target == 3  # 2 + 1
    assert match.current_innings == 2
    assert match.current_batsman_id == 202
    assert match.current_bowler_id == 101

def test_chase_target_win():
    match = GameEngine.create_match("test_m4", 101, "player1", 202, "player2", wickets_per_innings=1)
    
    # 1st Innings: Out immediately on 4 (runs: 0, target: 1)
    GameEngine.record_bowler_choice(match, 202, 4)
    GameEngine.record_batsman_choice(match, 101, 4)
    assert match.target == 1

    # 2nd Innings: Player 2 bats, Player 1 bowls. Bowler chooses 2, Batsman chooses 3 -> 3 runs >= target 1 -> Win!
    GameEngine.record_bowler_choice(match, 101, 2)
    success, msg, ball = GameEngine.record_batsman_choice(match, 202, 3)
    assert success
    assert match.status == MatchStatus.COMPLETED
    assert match.winner_id == 202
    assert match.winner_username == "player2"

def test_solo_numbers_1_to_6_only():
    match = GameEngine.create_match("test_solo_16", 101, "p1", 202, "p2", mode="solo", min_number=1, max_number=6)
    ok, msg = GameEngine.record_bowler_choice(match, 202, 0)
    assert not ok
    assert "between 1 and 6" in msg

    ok, _ = GameEngine.record_bowler_choice(match, 202, 1)
    assert ok
    ok, msg, ball = GameEngine.record_batsman_choice(match, 101, 0)
    assert not ok
    assert "between 1 and 6" in msg

def test_turn_timeout_penalties_and_3_warnings():
    # 1. Bowler 3 warnings -> +6 each time -> dismissed in solo -> batsman wins
    m_solo = GameEngine.create_match("test_to_solo", 101, "bat1", 202, "bowl1", mode="solo", min_number=1, max_number=6)
    res1 = GameEngine.apply_turn_timeout_penalty(m_solo, "bowler")
    assert res1["warnings"] == 1 and m_solo.first_innings.runs == 6 and not res1["dismissed"]
    res2 = GameEngine.apply_turn_timeout_penalty(m_solo, "bowler")
    assert res2["warnings"] == 2 and m_solo.first_innings.runs == 12 and not res2["dismissed"]
    res3 = GameEngine.apply_turn_timeout_penalty(m_solo, "bowler")
    assert res3["warnings"] == 3 and m_solo.first_innings.runs == 18 and res3["dismissed"]
    assert m_solo.status == MatchStatus.COMPLETED
    assert m_solo.winner_id == 101

    # 2. Host tournament bowler 3 warnings -> paused for host/captain appointment
    m_host = GameEngine.create_match("test_to_host", 101, "bat1", 202, "bowl1", mode="host")
    GameEngine.apply_turn_timeout_penalty(m_host, "bowler")
    GameEngine.apply_turn_timeout_penalty(m_host, "bowler")
    res_h3 = GameEngine.apply_turn_timeout_penalty(m_host, "bowler")
    assert res_h3["needs_appointment"] is True
    assert m_host.status == MatchStatus.PAUSED

    # 3. Batsman 3 warnings -> -6 each time -> auto-OUT and switches to 2nd innings
    m_bat = GameEngine.create_match("test_to_bat", 101, "bat1", 202, "bowl1", mode="solo", min_number=1, max_number=6)
    m_bat.first_innings.runs = 10
    b1 = GameEngine.apply_turn_timeout_penalty(m_bat, "batsman")
    assert b1["warnings"] == 1 and m_bat.first_innings.runs == 4
    b2 = GameEngine.apply_turn_timeout_penalty(m_bat, "batsman")
    assert b2["warnings"] == 2 and m_bat.first_innings.runs == 0
    b3 = GameEngine.apply_turn_timeout_penalty(m_bat, "batsman")
    assert b3["warnings"] == 3 and b3["dismissed"] is True
    assert m_bat.current_innings == 2
    assert m_bat.target == 1

def test_commentary_engine_and_achievements():
    from game_engine.commentary import CommentaryEngine

    # Test 0 to 6 randomized commentary
    for r in range(7):
        res = CommentaryEngine.generate_ball_commentary("virat", "bumrah", r, False, 10, 10 + r, 5)
        assert res["commentary"]
        assert "virat" in res["commentary"] or "bumrah" in res["commentary"]
        assert "@" not in res["commentary"]

    # Test wicket & golden duck
    res_gd = CommentaryEngine.generate_ball_commentary("virat", "bumrah", 0, True, 0, 0, 1)
    assert res_gd["commentary"]
    assert res_gd["achievement"] is not None and "GOLDEN DUCK" in res_gd["achievement"] or "FIRST-BALL" in res_gd["achievement"]

    # Test fastest 50 (<= 15 balls)
    res_f50 = CommentaryEngine.generate_ball_commentary("virat", "bumrah", 6, False, 46, 52, 10)
    assert res_f50["achievement"] is not None and "50" in res_f50["achievement"]

    # Test 100 milestone
    res_100 = CommentaryEngine.generate_ball_commentary("virat", "bumrah", 4, False, 96, 100, 30)
    assert res_100["achievement"] is not None and any(
        k in res_100["achievement"] for k in ["100", "CENTURY", "TON UP", "triple figures"]
    )

    # Test hat-trick of sixes
    res_ht = CommentaryEngine.generate_ball_commentary("virat", "bumrah", 6, False, 12, 18, 3, recent_runs=[6, 6, 6])
    assert res_ht["achievement"] is not None and any(
        k in res_ht["achievement"] for k in ["SIXES", "6, 6, 6", "THREE IN A ROW", "maximums"]
    )

def test_scoreboard_crr_rrr_chase_meter_and_summary():
    from game_engine.scoreboard import ScoreboardFormatter

    match = GameEngine.create_match("test_sb_1", 101, "p1", 202, "p2", max_balls=12)
    # Ball 1: 4 runs, Ball 2: 6 runs, Ball 3: Wicket
    GameEngine.record_bowler_choice(match, 202, 2)
    GameEngine.record_batsman_choice(match, 101, 4)
    GameEngine.record_bowler_choice(match, 202, 3)
    GameEngine.record_batsman_choice(match, 101, 6)
    GameEngine.record_bowler_choice(match, 202, 5)
    GameEngine.record_batsman_choice(match, 101, 5)

    assert match.first_innings.fours == 1
    assert match.first_innings.sixes == 1
    assert match.first_innings.recent_balls == ["4", "6", "W"]
    assert match.current_innings == 2
    assert match.target == 11

    # 2nd innings ball 1: 2 runs
    GameEngine.record_bowler_choice(match, 101, 4)
    GameEngine.record_batsman_choice(match, 202, 2)

    sb = ScoreboardFormatter.format_live_scoreboard(match)
    assert "CRR:" in sb
    assert "Chase Meter:" in sb
    assert "RRR:" in sb
    assert "This Over: 2 (2 runs)" in sb

    summary = ScoreboardFormatter.format_match_summary(match)
    assert "MATCH SUMMARY" in summary
    assert "Man of the Match:" in summary
    assert "4s:" in summary and "6s:" in summary
    assert "@" not in summary

def test_2line_commentary_and_lightweight_assets():
    from game_engine.commentary import CommentaryEngine
    from bot.services.media_service import MediaService

    res = CommentaryEngine.generate_ball_commentary("virat", "bumrah", 6, False, 10, 16, 4)
    assert "\n" in res["commentary"]
    assert len(res["commentary"].splitlines()) == 2
    assert "@" not in res["commentary"]

    for key, path in MediaService.IMAGES.items():
        assert path.exists(), f"Missing image asset: {key}"
        assert path.stat().st_size < 50 * 1024, f"Asset {key} too large"

def test_super_over_on_tie():
    match = GameEngine.create_match("test_so_1", 101, "p1", 202, "p2", max_balls=1, wickets_per_innings=1)
    # 1st innings: 1 ball -> 4 runs (target 5)
    GameEngine.record_bowler_choice(match, 202, 2)
    GameEngine.record_batsman_choice(match, 101, 4)
    assert match.current_innings == 2
    assert match.target == 5

    # 2nd innings: 1 ball -> 4 runs -> TIED!
    GameEngine.record_bowler_choice(match, 101, 2)
    GameEngine.record_batsman_choice(match, 202, 4)
    assert match.status == MatchStatus.TIED

    # Trigger Super Over
    started = GameEngine.start_super_over(match)
    assert started is True
    assert match.is_super_over is True
    assert match.status == MatchStatus.IN_PROGRESS
    assert match.max_balls == 6
    assert match.current_batsman_id == 202  # 2nd innings chaser bats first in Super Over
    assert match.current_bowler_id == 101

def test_bot_psychology_engine_and_randomizer():
    from game_engine.bot_ai import BotPsychologyEngine

    # 1. Persona profiling: Double-Tapper vs Switcher
    dt_profile = BotPsychologyEngine.profile_player([6, 6, 6, 4, 4, 4])
    assert dt_profile["repeat_rate"] > 0.25
    assert dt_profile["greed_index"] == 1.0

    sw_profile = BotPsychologyEngine.profile_player([1, 4, 2, 5, 3, 6])
    assert sw_profile["repeat_rate"] < 0.15

    # 2. Non-deterministic randomized action sampling across repeated trials
    bowl_samples = [
        BotPsychologyEngine.choose_bowling_number(
            human_bat_history=[1, 1, 2, 1],
            human_runs=47,  # Nervous 40s trigger
            balls_played=10,
            innings_num=2,
            target=60,
            max_balls=12
        )
        for _ in range(30)
    ]
    assert all(0 <= x <= 6 for x in bowl_samples)
    assert len(set(bowl_samples)) > 1  # Randomized, never a fixed single step

    bat_samples = [
        BotPsychologyEngine.choose_batting_number(
            human_bowl_history=[6, 4, 6, 6],
            bot_runs=10,
            balls_played=4,
            innings_num=2,
            target=15,
            max_balls=12,
            last_bot_shot=6  # Tilt avoidance
        )
        for _ in range(30)
    ]
    assert all(0 <= x <= 6 for x in bat_samples)
    assert len(set(bat_samples)) > 1

@pytest.mark.asyncio
async def test_typed_inputs_dm_button_reactions_and_challenge_bot():
    import uuid
    from unittest.mock import AsyncMock, MagicMock
    from bot.keyboards.game_keyboards import get_go_to_dm_keyboard
    from bot.handlers.game_handlers import on_private_typed_input, on_group_typed_input
    from bot.services.game_service import GameService
    from game_engine.bot_ai import BotPsychologyEngine

    # 1. Go to Bot DM URL button
    kb = get_go_to_dm_keyboard("@TestCricketBot")
    btn = kb.inline_keyboard[0][0]
    assert "Go to Bot DM" in btn.text
    assert btn.url == "https://t.me/TestCricketBot"

    # 2. Setup a 1v1 match where human bats first vs BotPsychologyEngine
    mock_bot = AsyncMock()
    mock_bot.send_message.return_value = MagicMock(message_id=999)
    mock_bot._me = MagicMock(username="TestCricketBot")

    m_id = f"test_cb_{uuid.uuid4().hex[:6]}"
    match = await GameService.start_new_match(
        match_id=m_id,
        player1_id=3001,
        player1_username="human3001",
        player2_id=BotPsychologyEngine.BOT_USER_ID,
        player2_username=BotPsychologyEngine.BOT_USERNAME,
        group_chat_id=-100888999,
        bot=mock_bot,
        max_balls=12,
        mode="host",
        min_number=0,
        max_number=6
    )
    # Bot was bowler, so it already bowled its secret choice immediately!
    assert match.pending_bowler_number is not None

    # 3. Non-numeric single-word input triggers validation hint; multi-word chat banter is ignored
    bad_msg = MagicMock()
    bad_msg.from_user = MagicMock(id=3001)
    bad_msg.chat = MagicMock(id=-100888999)
    bad_msg.text = "hello"
    bad_msg.reply = AsyncMock()
    bad_msg.react = AsyncMock()
    await on_group_typed_input(bad_msg, mock_bot)
    bad_msg.reply.assert_awaited_once()
    assert "Invalid input" in bad_msg.reply.call_args[0][0]

    chat_msg = MagicMock()
    chat_msg.from_user = MagicMock(id=3001)
    chat_msg.chat = MagicMock(id=-100888999)
    chat_msg.text = "nice shot bro"
    chat_msg.reply = AsyncMock()
    await on_group_typed_input(chat_msg, mock_bot)
    chat_msg.reply.assert_not_awaited()

    # 4. Valid typed number in group -> resolves ball & triggers positive reaction
    good_msg = MagicMock()
    good_msg.from_user = MagicMock(id=3001)
    good_msg.chat = MagicMock(id=-100888999)
    good_msg.text = "4"
    good_msg.reply = AsyncMock()
    good_msg.react = AsyncMock()
    await on_group_typed_input(good_msg, mock_bot)
    good_msg.react.assert_awaited_once()

    GameService.cleanup_match_cache(m_id)
    from database.json_manager import db
    await db.delete("active_matches", m_id)


@pytest.mark.asyncio
async def test_dynamic_scoreboard_images_and_db_auto_cleanup(tmp_path):
    import uuid
    from game_engine.scoreboard_image import ScoreboardImageGenerator
    from bot.services.game_service import GameService
    from database.json_manager import db

    m_id = f"m_img_{uuid.uuid4().hex[:6]}"
    match = GameEngine.create_match(m_id, 1, "virat", 2, "bumrah", max_balls=12)
    for b in [6, 4, 1, 6, 0, 4]:
        GameEngine.record_bowler_choice(match, 2, 5)
        GameEngine.record_batsman_choice(match, 1, b)

    over_bytes = ScoreboardImageGenerator.render_over_card(match, match.first_innings)
    assert over_bytes.startswith(b"\xff\xd8\xff")
    assert len(over_bytes) < 220 * 1024
    import io
    from PIL import Image, ImageFont
    with Image.open(io.BytesIO(over_bytes)) as over_im:
        assert over_im.width >= 1280

    live_bytes = ScoreboardImageGenerator.render_over_card(
        match, match.first_innings, title_override="LIVE SCORECARD • INN 1"
    )
    assert live_bytes.startswith(b"\xff\xd8\xff")

    # Verify bitmap font fallback never crashes on anchor alignment
    from unittest.mock import patch
    with patch("game_engine.scoreboard_image._load_font", return_value=ImageFont.load_default()):
        bm_over = ScoreboardImageGenerator.render_over_card(match, match.first_innings)
        assert bm_over.startswith(b"\xff\xd8\xff")

    # Finish 1st & 2nd innings
    GameEngine.record_bowler_choice(match, 2, 3)
    GameEngine.record_batsman_choice(match, 1, 3)
    GameEngine.record_bowler_choice(match, 1, 6)
    GameEngine.record_batsman_choice(match, 2, 6)

    match_bytes = ScoreboardImageGenerator.render_match_card(match)
    assert match_bytes.startswith(b"\xff\xd8\xff")
    assert len(match_bytes) < 220 * 1024

    # Verify purge_previous_match_data clears legacy archives & ball_history without dropping career stats
    from database.json_manager import JSONDatabaseManager
    purge_db = JSONDatabaseManager(data_dir=tmp_path / "purge_tmp")
    await purge_db.save("matches", {m_id: {"match_id": m_id, "status": "completed"}})
    await purge_db.save("ball_history", [{"match_id": m_id, "runs_scored": 6}])
    await purge_db.save("statistics", {"1": {"total_runs": 50, "recent_matches": [{"match_id": m_id}]}})
    with patch("bot.services.game_service.db", purge_db):
        purge_res = await GameService.purge_previous_match_data()
    assert purge_res["matches_cleared"] == 1
    assert purge_res["balls_cleared"] == 1
    assert purge_res["stats_cleaned"] == 1
    assert await purge_db.load("matches") == {}
    assert await purge_db.load("ball_history") == []
    p1_after = (await purge_db.load("statistics")).get("1", {})
    assert p1_after.get("total_runs") == 50
    assert "recent_matches" not in p1_after

    # Verify all mapped MP4 clips exist in assets/videos/
    from bot.services.media_service import MediaService
    for key, filenames in MediaService.VIDEOS.items():
        assert filenames
        for fname in filenames:
            assert MediaService._resolve_video_path(fname) is not None, f"Missing video {fname} for {key}"

    # Verify interactive Rule Book & Hub keyboards
    from unittest.mock import AsyncMock, MagicMock
    from bot.handlers.player_handlers import RULEBOOK_PAGES, on_rulebook_page
    from bot.keyboards.game_keyboards import get_dm_start_keyboard, get_match_end_keyboard
    assert len(RULEBOOK_PAGES) == 5
    assert len(get_dm_start_keyboard().inline_keyboard) == 4
    match_end_kb = get_match_end_keyboard().inline_keyboard
    assert len(match_end_kb) == 2 and sum(len(r) for r in match_end_kb) == 3

    cb = MagicMock()
    cb.data = "rules:timers"
    cb.message = MagicMock(text="old")
    cb.message.edit_text = AsyncMock()
    cb.answer = AsyncMock()
    await on_rulebook_page(cb)
    cb.message.edit_text.assert_awaited_once()
    assert "SUPER OVER" in cb.message.edit_text.call_args[0][0]


@pytest.mark.asyncio
async def test_anti_pm_lockout_hidden_bowler_no_score_in_commentary_and_45s_ping():
    import uuid
    from unittest.mock import AsyncMock, MagicMock, patch
    from game_engine.scoreboard import ScoreboardFormatter
    from bot.services.stats_service import StatsService, resolve_player_name, format_user_tag
    from bot.services.tournament_service import TournamentService
    from bot.services.game_service import GameService
    from bot.handlers.player_handlers import on_tournament_register

    # 1. Players without @username use real Telegram display name instead of player_uid
    no_uname_user = MagicMock(id=444555, username=None, full_name="Aarav Verma", first_name="Aarav", last_name="Verma")
    assert resolve_player_name(no_uname_user) == "Aarav Verma"
    rec = await StatsService.get_or_create_user(444555, None, "Aarav Verma")
    assert rec["username"] == "Aarav Verma"
    tag = format_user_tag(444555, "Aarav Verma")
    assert 'href="tg://user?id=444555"' in tag and "@" not in tag

    # 2. Commentary hides bowler number AND hides running scoreboard
    m = GameEngine.create_match(f"m_sec_{uuid.uuid4().hex[:5]}", 101, "BatOne", 202, "BowlTwo")
    GameEngine.record_bowler_choice(m, 202, 5)
    _, _, ball_run = GameEngine.record_batsman_choice(m, 101, 4)
    ball_card = ScoreboardFormatter.format_ball_result(ball_run, m)
    assert "5" not in ball_card            # Bowler number MUST NOT appear!
    assert "4/0" not in ball_card          # Scoreboard MUST NOT appear in ball commentary!
    assert "Ov" not in ball_card

    GameEngine.record_bowler_choice(m, 202, 3)
    _, _, ball_out = GameEngine.record_batsman_choice(m, 101, 3)
    out_card = ScoreboardFormatter.format_ball_result(ball_out, m)
    assert "OUT!" in out_card
    assert "0/1" not in out_card

    # 3. Anti-PM Lockout Check blocks registration if send_chat_action fails
    t_id = f"t_pm_{uuid.uuid4().hex[:5]}"
    await TournamentService.create_tournament(t_id, "PM Check Cup", "Test", "solo", -1001122, 101)
    blocked_bot = AsyncMock()
    blocked_bot.send_chat_action.side_effect = Exception("Forbidden: bot can't initiate conversation")
    blocked_bot._me = MagicMock(username="IPL_CS_BOT")
    reg_cb = MagicMock()
    reg_cb.data = f"treg:{t_id}"
    reg_cb.from_user = no_uname_user
    reg_cb.answer = AsyncMock()
    await on_tournament_register(reg_cb, blocked_bot)
    reg_cb.answer.assert_awaited_once()
    assert "Open Bot DM" in reg_cb.answer.call_args[0][0]
    assert len(await TournamentService.get_tournament_participants(t_id)) == 0

    # Open DM succeeds -> registration succeeds with real display name!
    open_bot = AsyncMock()
    reg_cb2 = MagicMock()
    reg_cb2.data = f"treg:{t_id}"
    reg_cb2.from_user = no_uname_user
    reg_cb2.answer = AsyncMock()
    await on_tournament_register(reg_cb2, open_bot)
    parts = await TournamentService.get_tournament_participants(t_id)
    assert len(parts) == 1 and parts[0]["username"] == "Aarav Verma"

    # 4. Auto-Ping at 45s ("⏳ 15s left") before 60s timeout penalty
    m_timer = GameEngine.create_match(f"m_tm_{uuid.uuid4().hex[:5]}", 101, "BatOne", 202, "BowlTwo", group_chat_id=-1003344)
    GameService.active_matches[m_timer.match_id] = m_timer
    timer_bot = AsyncMock()
    timer_bot.send_message.return_value = MagicMock(message_id=9876)
    with patch("bot.services.game_service.asyncio.sleep", new=AsyncMock()):
        await GameService._turn_timer_worker(m_timer.match_id, "bowler", timer_bot, 60)
    sent_texts = [call.kwargs.get("text", "") for call in timer_bot.send_message.await_args_list]
    assert any("15s left" in txt for txt in sent_texts)
    assert any("TURN TIMEOUT" in txt for txt in sent_texts)
    GameService.cleanup_match_cache(m_timer.match_id)
    from database.json_manager import db
    await db.delete("active_matches", m_timer.match_id)


@pytest.mark.asyncio
async def test_allrounder_stats_motm_badges_and_reply_lookup():
    import random
    import uuid
    from unittest.mock import AsyncMock, MagicMock
    from database.json_manager import db
    from bot.services.stats_service import StatsService
    from bot.handlers.player_handlers import cmd_stats, _build_profile_text, on_leaderboard_category

    base = random.randint(20_000_000, 80_000_000)
    p1, p2 = base, base + 1
    await StatsService.get_or_create_user(p1, "AllRoundOne", "AllRoundOne")
    await StatsService.get_or_create_user(p2, "PaceTwo", "PaceTwo")

    m = GameEngine.create_match(f"m_ar_{uuid.uuid4().hex[:5]}", p1, "AllRoundOne", p2, "PaceTwo", max_balls=60)
    # p1 bats first, scores 54 (nine 6s) then gets bowled
    for _ in range(9):
        GameEngine.record_bowler_choice(m, p2, 1)
        GameEngine.record_batsman_choice(m, p1, 6)
    GameEngine.record_bowler_choice(m, p2, 4)
    GameEngine.record_batsman_choice(m, p1, 4)

    # p2 chases 55 and gets bowled on 0 -> p1 wins with 54 runs + 1 wicket!
    GameEngine.record_bowler_choice(m, p1, 5)
    GameEngine.record_batsman_choice(m, p2, 5)

    try:
        await StatsService.update_match_stats(m)
        assert m.motm_id == p1
        assert m.motm_username == "AllRoundOne"

        stats = await db.load("statistics")
        s1 = stats[str(p1)]
        s2 = stats[str(p2)]
        assert s1["total_runs"] == 54
        assert s1["sixes"] == 9
        assert s1["fifties"] == 1
        assert s1["wickets_taken"] == 1
        assert s1["balls_faced"] == 10
        assert s1["strike_rate"] > 0
        assert s1["motm_awards"] == 1
        assert "first_win" in s1["badges"]
        assert "half_century" in s1["badges"]
        assert s2["wickets_taken"] == 1
        assert s2["ducks"] == 1

        # Profile text includes badges & all-rounder stats
        prof = await _build_profile_text(p1)
        assert "Half-Centurion" in prof
        assert "MOTM" in prof

        # Reply /stats looks up the replied player's all-rounder stats
        reply_msg = MagicMock()
        reply_msg.from_user = MagicMock(id=p2, username="PaceTwo")
        reply_msg.text = "/stats"
        reply_msg.reply_to_message = MagicMock(from_user=MagicMock(id=p1))
        reply_msg.answer = AsyncMock()
        await cmd_stats(reply_msg)
        reply_msg.answer.assert_awaited_once()
        card_text = reply_msg.answer.call_args[0][0]
        assert "AllRoundOne" in card_text and "Econ" in card_text

        # Leaderboard wickets & sixes tabs work with clickable tags
        await StatsService.refresh_leaderboards()
        cb = MagicMock()
        cb.data = "lb:sixes"
        cb.message = MagicMock(text="old", edit_text=AsyncMock())
        cb.answer = AsyncMock()
        await on_leaderboard_category(cb)
        cb.message.edit_text.assert_awaited_once()
        assert "Sixes" in cb.message.edit_text.call_args[0][0]
    finally:
        # Clean synthetic test players from shared local DB
        for tbl in ("users", "statistics"):
            tbl_data = await db.load(tbl)
            tbl_data.pop(str(p1), None)
            tbl_data.pop(str(p2), None)
            await db.save(tbl, tbl_data)


@pytest.mark.asyncio
async def test_broadcast_image_cards_avatar_cache_and_cleanup():
    import io
    import random
    import uuid
    from pathlib import Path
    from unittest.mock import AsyncMock, MagicMock
    from PIL import Image
    from database.json_manager import db
    from game_engine.scoreboard_image import ScoreboardImageGenerator
    from bot.services.media_service import MediaService
    from bot.services.stats_service import StatsService
    from bot.handlers.player_handlers import cmd_card, on_leaderboard_image

    # 1. Confirm CricketFunService is removed
    assert not Path("bot/services/cricket_fun_service.py").exists()

    # 2. Generate sample 40x40 avatar JPEG bytes & verify bounded TTL avatar cache + prune
    av_img = Image.new("RGB", (40, 40), (235, 168, 28))
    av_buf = io.BytesIO()
    av_img.save(av_buf, format="JPEG")
    av_bytes = av_buf.getvalue()
    av_buf.close()
    av_img.close()

    m_vs = GameEngine.create_match(
        f"m_img2_{uuid.uuid4().hex[:5]}",
        101, "Alpha", 202, "Bravo",
        max_balls=12,
        team1_name="Royals",
        team2_name="Challengers",
    )
    for b in [6, 4, 1, 6, 0, 4, 6]:
        GameEngine.record_bowler_choice(m_vs, 202, 5)
        GameEngine.record_batsman_choice(m_vs, 101, b)

    vs_jpg = ScoreboardImageGenerator.render_versus_card(m_vs, {101: av_bytes, 202: None})
    match_jpg = ScoreboardImageGenerator.render_match_card(m_vs, {101: av_bytes, 202: av_bytes})
    squads_jpg = ScoreboardImageGenerator.render_squads_card(
        "Team Cup", "Royals", "Challengers",
        [{"user_id": 101, "username": "Alpha"}, {"user_id": 102, "username": "A2"}],
        [{"user_id": 202, "username": "Bravo"}],
        {"Team A": {"user_id": 101}, "Team B": {"user_id": 202}},
        overs=6,
        toss={"winner_team_name": "Royals", "choice": "bat", "batting_first": "Team A"},
    )
    champ_jpg = ScoreboardImageGenerator.render_champion_card("Solo Cup", "Alpha", "Won by 18 runs", av_bytes)
    ms_jpg = ScoreboardImageGenerator.render_milestone_card("Alpha", "HALF-CENTURY!", "54* (12 balls)", av_bytes)
    podium_jpg = ScoreboardImageGenerator.render_leaderboard_podium(
        "TOP WINS",
        [{"user_id": 101, "username": "Alpha", "matches_won": 12}],
        lambda p: f"{p['matches_won']} Wins",
    )
    chase_jpg = ScoreboardImageGenerator.render_chase_target_card(m_vs, {101: av_bytes, 202: av_bytes})
    so_jpg = ScoreboardImageGenerator.render_super_over_card(m_vs, "21/0 vs 21/0", {101: av_bytes, 202: av_bytes})
    bot_jpg = ScoreboardImageGenerator.render_bot_challenge_card(
        GameEngine.create_match("bot_tst", 101, "Alpha", -999999, "JPLBot", max_balls=12),
        av_bytes,
    )
    for jpg in (vs_jpg, match_jpg, squads_jpg, champ_jpg, ms_jpg, podium_jpg, chase_jpg, so_jpg, bot_jpg):
        assert jpg.startswith(b"\xff\xd8\xff")
        assert len(jpg) < 220 * 1024

    # 3. Multi-player Solo Rotation card (>2 players)
    m_solo = GameEngine.create_solo_rotation_match(
        f"sr_img_{uuid.uuid4().hex[:4]}",
        [{"user_id": 1, "username": "P1"}, {"user_id": 2, "username": "P2"}, {"user_id": 3, "username": "P3"}],
    )
    solo_jpg = ScoreboardImageGenerator.render_match_card(m_solo)
    assert solo_jpg.startswith(b"\xff\xd8\xff")

    # 4. /card command & lb_img: podium callback + avatar cache eviction
    uid = random.randint(30_000_000, 90_000_000)
    try:
        await StatsService.get_or_create_user(uid, "CardHero", "CardHero")
        mock_bot = AsyncMock()
        mock_bot.get_user_profile_photos = AsyncMock(return_value=MagicMock(photos=[]))
        card_msg = MagicMock()
        card_msg.from_user = MagicMock(id=uid, username="CardHero")
        card_msg.chat = MagicMock(id=-1004455)
        card_msg.text = "/card"
        card_msg.reply_to_message = None
        await cmd_card(card_msg, mock_bot)
        mock_bot.send_photo.assert_awaited()

        cb = MagicMock()
        cb.data = "lb_img:wins"
        cb.message = MagicMock(chat=MagicMock(id=-1004455))
        cb.answer = AsyncMock()
        await on_leaderboard_image(cb, mock_bot)
        assert mock_bot.send_photo.await_count >= 2

        MediaService._avatar_cache[uid] = (0.0, av_bytes)
        assert MediaService.prune_caches(force_gc=True) >= 1
        assert uid not in MediaService._avatar_cache

        # 5. Toss card, Legend/Elite/Pro cards, themed Over cards, Solo Lobby card, active tab keyboards, and Group Toss button
        from bot.keyboards.game_keyboards import get_leaderboard_keyboard, get_group_start_keyboard
        from game_engine.scoreboard_image import _load_template_bytes
        toss_jpg = ScoreboardImageGenerator.render_toss_card("🏆 Alpha", "Bravo", "heads", "bat", av_bytes, None)
        legend_jpg = ScoreboardImageGenerator.render_player_card(uid, "LegendHero", {"total_runs": 620, "matches_won": 22, "fours": 10, "sixes": 20}, av_bytes)
        elite_jpg = ScoreboardImageGenerator.render_player_card(uid, "EliteHero", {"total_runs": 210, "matches_won": 9, "fours": 8, "sixes": 12}, av_bytes)
        over_jpg = ScoreboardImageGenerator.render_over_card(m_vs, m_vs.first_innings, avatars={101: av_bytes})
        lobby_jpg = ScoreboardImageGenerator.render_solo_lobby_card("Solo Cup #a92c")
        for themed_jpg in (toss_jpg, legend_jpg, elite_jpg, over_jpg, lobby_jpg):
            assert themed_jpg.startswith(b"\xff\xd8\xff")
            assert len(themed_jpg) < 220 * 1024
        import io as _io
        from PIL import Image as _PILImage
        with _PILImage.open(_io.BytesIO(legend_jpg)) as p_im:
            assert p_im.width >= 840 and p_im.height >= 1092
        with _PILImage.open(_io.BytesIO(over_jpg)) as o_im:
            assert o_im.width >= 1280
        for tpl_name in ("crimson_clash", "royal_gold", "vs_clash", "ember_surge", "cyber_cyan", "card_neon_portrait", "card_elite_violet", "card_legend_gold"):
            raw_tpl = _load_template_bytes(tpl_name)
            assert raw_tpl is not None and len(raw_tpl) < 40 * 1024

        lb_kb = get_leaderboard_keyboard("wickets")
        flat_lb = [b for row in lb_kb.inline_keyboard for b in row]
        assert any("• 🎯 Wickets •" == b.text for b in flat_lb)
        assert any(b.callback_data == "lb_img:wickets" for b in flat_lb)

        grp_kb = get_group_start_keyboard()
        assert any(b.callback_data == "hub:toss" for row in grp_kb.inline_keyboard for b in row)
    finally:
        for tbl in ("users", "statistics"):
            tbl_data = await db.load(tbl)
            tbl_data.pop(str(uid), None)
            await db.save(tbl, tbl_data)


@pytest.mark.asyncio
async def test_score_image_fix_html_caption_and_cpu_ram_optimizations():
    import random
    import uuid
    from unittest.mock import AsyncMock, MagicMock
    from database.json_manager import db
    from bot.services.media_service import MediaService
    from bot.services.game_service import GameService
    from bot.handlers.player_handlers import cmd_live_score
    from bot.middlewares.auth_middleware import AuthMiddleware

    # 1. /score sends a generated JPEG via MediaService (was broken before import fix)
    chat_id = -100000000 - random.randint(100000, 999999)
    m = GameEngine.create_match(f"m_sc_{uuid.uuid4().hex[:5]}", 101, "BatOne", 202, "BowlTwo", group_chat_id=chat_id)
    GameEngine.record_bowler_choice(m, 202, 5)
    GameEngine.record_batsman_choice(m, 101, 6)
    GameService.active_matches[m.match_id] = m
    try:
        mock_bot = AsyncMock()
        mock_bot.get_user_profile_photos = AsyncMock(return_value=MagicMock(photos=[]))
        score_msg = MagicMock()
        score_msg.chat = MagicMock(id=chat_id)
        score_msg.answer = AsyncMock()
        await cmd_live_score(score_msg, mock_bot)
        mock_bot.send_photo.assert_awaited_once()
        score_msg.answer.assert_not_awaited()
    finally:
        GameService.cleanup_match_cache(m.match_id)
        from database.json_manager import db
        await db.delete("active_matches", m.match_id)

    # 2. Safe HTML caption splitter never truncates mid-tag on >1024-char messages
    long_html = "\n".join(f"{i}. <a href=\"tg://user?id={1000+i}\">Player{i}</a> — <b>{i*5} runs</b>" for i in range(40))
    head, overflow = MediaService._safe_html_caption(long_html)
    assert len(head) <= 1024 and overflow is not None
    assert head.count("<a ") == head.count("</a>")
    assert head.count("<b>") == head.count("</b>")

    # 3. Cold DB tables evict cleanly while hot tables remain cached
    await db.load("audit_logs")
    await db.load("users")
    assert "audit_logs" in db._cache and "users" in db._cache
    evicted = db.evict_cold_caches()
    assert evicted >= 1
    assert "audit_logs" not in db._cache
    assert "users" in db._cache

    # 4. AuthMiddleware seen-user fast cache populates cleanly & preserves live ban enforcement
    auth_mw = AuthMiddleware()
    uid = random.randint(20_000_000, 80_000_000)
    try:
        ev = MagicMock(chat=None, answer=AsyncMock(), reply=AsyncMock())
        handler = AsyncMock(return_value="ok")
        user_obj = MagicMock(id=uid, username="FastCacheUser", full_name="Fast Cache", first_name="Fast")
        assert await auth_mw(handler, ev, {"event_from_user": user_obj}) == "ok"
        assert uid in AuthMiddleware._seen_users
        # Second call hits seen-user cache
        assert await auth_mw(handler, ev, {"event_from_user": user_obj}) == "ok"
        assert handler.await_count == 2
    finally:
        AuthMiddleware._seen_users.pop(uid, None)
        for tbl in ("users", "statistics"):
            tbl_data = await db.load(tbl)
            tbl_data.pop(str(uid), None)
            await db.save(tbl, tbl_data)

    # 5. Clean natural 2-line commentary never leaks stray digits or "Ov", and image captions stay concise
    from game_engine.commentary import CommentaryEngine
    from game_engine.scoreboard import ScoreboardFormatter
    for key, wset in CommentaryEngine.WORD_SETS.items():
        for tmpl in wset["openers"] + wset["closers"]:
            assert "Ov" not in tmpl and "@" not in tmpl
            for d in "0123456":
                assert d not in tmpl
    m_cap = GameEngine.create_match(f"m_cap_{uuid.uuid4().hex[:4]}", 101, "Alpha", 202, "Bravo", max_balls=12)
    GameEngine.record_bowler_choice(m_cap, 202, 4)
    GameEngine.record_batsman_choice(m_cap, 101, 6)
    ov_cap = ScoreboardFormatter.format_over_caption(m_cap, m_cap.first_innings)
    assert len(ov_cap.splitlines()) <= 3 and "━━━━" not in ov_cap
    m_cap.winner_username = "Alpha"
    m_cap.result_text = "Alpha won by 6 runs!"
    mt_cap = ScoreboardFormatter.format_match_caption(m_cap)
    assert len(mt_cap.splitlines()) <= 3 and "Alpha" in mt_cap


@pytest.mark.asyncio
async def test_elo_ranks_clutch_badges_and_transient_cleanup():
    import random
    import uuid
    from unittest.mock import AsyncMock, MagicMock, patch
    from database.json_manager import db
    from bot.services.stats_service import StatsService
    from bot.services.game_service import GameService
    from bot.handlers.player_handlers import _build_profile_text, on_leaderboard_category
    from game_engine.scoreboard_image import ScoreboardImageGenerator

    base = random.randint(25_000_000, 85_000_000)
    p1, p2 = base, base + 1
    await StatsService.get_or_create_user(p1, "EloAce", "EloAce")
    await StatsService.get_or_create_user(p2, "EloRival", "EloRival")

    try:
        # 1. p1 bowls a maiden 6-ball over to p2 + defends <= 3 runs -> Clutch Finisher, Maiden Master, +ELO
        m = GameEngine.create_match(f"m_elo_{uuid.uuid4().hex[:5]}", p1, "EloAce", p2, "EloRival", max_balls=60)
        for _ in range(7):  # 7x6 = 42 runs by p1 -> out on 0
            GameEngine.record_bowler_choice(m, p2, 1)
            GameEngine.record_batsman_choice(m, p1, 6)
        GameEngine.record_bowler_choice(m, p2, 4)
        GameEngine.record_batsman_choice(m, p1, 4)

        # 2nd innings: p1 bowls a full maiden over (6 balls of 0) then p2 chases to 40 and gets out -> p1 wins by 2 runs
        for _ in range(6):
            GameEngine.record_bowler_choice(m, p1, 2)
            GameEngine.record_batsman_choice(m, p2, 0)
        for _ in range(6):
            GameEngine.record_bowler_choice(m, p1, 2)
            GameEngine.record_batsman_choice(m, p2, 6)
        GameEngine.record_bowler_choice(m, p1, 1)
        GameEngine.record_batsman_choice(m, p2, 4)
        GameEngine.record_bowler_choice(m, p1, 3)
        GameEngine.record_batsman_choice(m, p2, 3)

        assert m.winner_id == p1
        await StatsService.update_match_stats(m)

        stats = await db.load("statistics")
        s1 = stats[str(p1)]
        s2 = stats[str(p2)]
        assert s1["elo"] > 1000
        assert s2["elo"] < 1000
        assert "clutch_finisher" in s1["badges"]
        assert "maiden_master" in s1["badges"]
        assert StatsService.get_elo_tier(1620)[0] == "Grandmaster"

        # 2. Chase Master badge when chasing target >= 40
        m2 = GameEngine.create_match(f"m_ch2_{uuid.uuid4().hex[:5]}", p2, "EloRival", p1, "EloAce", max_balls=60)
        for _ in range(7):
            GameEngine.record_bowler_choice(m2, p1, 1)
            GameEngine.record_batsman_choice(m2, p2, 6)
        GameEngine.record_bowler_choice(m2, p1, 3)
        GameEngine.record_batsman_choice(m2, p2, 3)
        for _ in range(8):
            GameEngine.record_bowler_choice(m2, p2, 1)
            GameEngine.record_batsman_choice(m2, p1, 6)
        assert m2.winner_id == p1
        await StatsService.update_match_stats(m2)
        stats = await db.load("statistics")
        assert "chase_master" in stats[str(p1)]["badges"]

        # 3. Profile, ELO leaderboard tab & /card render ELO cleanly
        prof = await _build_profile_text(p1)
        assert "ELO" in prof
        card_jpg = ScoreboardImageGenerator.render_player_card(p1, "EloAce", stats[str(p1)], None)
        assert card_jpg.startswith(b"\xff\xd8\xff")
        await StatsService.refresh_leaderboards()
        cb = MagicMock()
        cb.data = "lb:elo"
        cb.message = MagicMock(text="old", edit_text=AsyncMock())
        cb.answer = AsyncMock()
        await on_leaderboard_category(cb)
        assert "ELO RANKINGS" in cb.message.edit_text.call_args[0][0]

        # 4. Auto-clean temporary 15s reminders & typo notices when turn completes/times out
        m_tm = GameEngine.create_match(f"m_cln_{uuid.uuid4().hex[:5]}", p1, "EloAce", p2, "EloRival", group_chat_id=-1009911)
        GameService.active_matches[m_tm.match_id] = m_tm
        tbot = AsyncMock()
        tbot.send_message.return_value = MagicMock(message_id=5555)
        with patch("bot.services.game_service.asyncio.sleep", new=AsyncMock()):
            await GameService._turn_timer_worker(m_tm.match_id, "bowler", tbot, 60)
        tbot.delete_message.assert_awaited()
        assert m_tm.match_id not in GameService._transient_msgs
        GameService.cleanup_match_cache(m_tm.match_id)
        await db.delete("active_matches", m_tm.match_id)
    finally:
        for tbl in ("users", "statistics"):
            tbl_data = await db.load(tbl)
            tbl_data.pop(str(p1), None)
            tbl_data.pop(str(p2), None)
            await db.save(tbl, tbl_data)


@pytest.mark.asyncio
async def test_new_video_clips_partnership_bowler_and_batters_enter():
    import uuid
    from unittest.mock import AsyncMock, MagicMock
    from bot.services.media_service import MediaService
    from bot.services.game_service import GameService

    # 1. All event video keys mapped and compact (< 15 MB each, well below Telegram 50 MB limit)
    expected_keys = {
        "on_ready", "batters_enter", "bowler_turn", "dot",
        "1", "2", "3", "4", "5", "6", "out", "50", "100",
        "partnership", "match_over",
    }
    assert expected_keys.issubset(set(MediaService.VIDEOS.keys()))
    for key in expected_keys:
        for fname in MediaService.VIDEOS[key]:
            path = MediaService._resolve_video_path(fname)
            assert path is not None and path.exists()
            assert path.stat().st_size < 15 * 1024 * 1024

    # 2. prompt_bowler sends bowler_turn clip + 5-run / partnership / batters_enter triggers
    mock_bot = AsyncMock()
    mock_bot.send_message.return_value = MagicMock(message_id=701)
    mock_bot.send_animation.return_value = MagicMock(message_id=702, animation=MagicMock(file_id=""))
    mock_bot.get_user_profile_photos = AsyncMock(return_value=MagicMock(photos=[]))
    mock_bot._me = MagicMock(username="TestCricketBot")

    m = GameEngine.create_match(
        f"m_vid_{uuid.uuid4().hex[:5]}",
        501, "PartnerBat", 502, "PartnerBowl",
        group_chat_id=-100778899,
        max_balls=36,
    )
    GameService.active_matches[m.match_id] = m
    try:
        # Bowler prompt dispatches bowler_turn animation with Go-to-DM button
        await GameService.prompt_bowler(m, mock_bot)
        GameService.cancel_turn_timer(m.match_id)
        anim_captions = [c.kwargs.get("caption", "") for c in mock_bot.send_animation.await_args_list]
        assert any("bowl in DM" in cap for cap in anim_captions)

        # Play 5 runs x 5 balls -> hits 25 partnership milestone & tests 5-run clip
        for _ in range(5):
            GameEngine.record_bowler_choice(m, 502, 2)
            await GameService.handle_batsman_shot(m.match_id, 501, 5, mock_bot)
            GameService.cancel_turn_timer(m.match_id)

        assert m.first_innings.partnership_runs == 25
        anim_captions = [c.kwargs.get("caption", "") for c in mock_bot.send_animation.await_args_list]
        assert any("25-RUN PARTNERSHIP" in cap for cap in anim_captions)

        # Wicket resets partnership_runs & switches innings -> triggers batters_enter on Innings Break
        GameEngine.record_bowler_choice(m, 502, 4)
        await GameService.handle_batsman_shot(m.match_id, 501, 4, mock_bot)
        GameService.cancel_turn_timer(m.match_id)
        assert m.first_innings.partnership_runs == 0
        assert m.current_innings == 2
        anim_captions = [c.kwargs.get("caption", "") for c in mock_bot.send_animation.await_args_list]
        assert any("INNINGS BREAK" in cap for cap in anim_captions)
    finally:
        GameService.cleanup_match_cache(m.match_id)
        from database.json_manager import db
        await db.delete("active_matches", m.match_id)


def test_ram_optimization_cache_eviction_and_pruning(tmp_path):
    import time
    import uvicorn
    from collections import deque
    from database.json_manager import JSONDatabaseManager
    from bot.middlewares.rate_limit_middleware import RateLimitMiddleware
    from bot.services.solo_tournament_service import SoloTournamentService
    from backend.main import app

    local_db = JSONDatabaseManager(data_dir=tmp_path)
    local_db._set_cache("audit_logs", [{"action": "test"}])
    local_db._set_cache("hosts", {"1": {"name": "h"}})
    local_db._set_cache("users", {"10": {"username": "u10"}})
    local_db._set_cache("matches", {"m1": {"status": "completed"}})
    local_db._set_cache("settings", {"bot_enabled": True})

    removed_cold = local_db.evict_cold_caches()
    assert removed_cold == 2
    assert "audit_logs" not in local_db._cache
    assert "hosts" not in local_db._cache
    assert "users" in local_db._cache
    assert "matches" in local_db._cache

    removed_idle = local_db.evict_idle_caches(max_idle_seconds=0.0)
    assert removed_idle == 2
    assert "matches" not in local_db._cache
    assert "users" not in local_db._cache
    assert "settings" in local_db._cache

    rl = RateLimitMiddleware()
    now = time.time()
    rl.user_last_action[1] = now - 120.0
    rl.user_timestamps[1] = deque([now - 120.0])
    rl.user_last_action[2] = now - 5.0
    rl.user_timestamps[2] = deque([now - 5.0])
    RateLimitMiddleware.prune_all(now)
    assert 1 not in rl.user_last_action
    assert 2 in rl.user_last_action

    SoloTournamentService._last_refresh_ts["t_stale_test"] = time.monotonic() - 4000.0
    pruned_solo = SoloTournamentService.prune_stale(max_age=3600.0)
    assert pruned_solo >= 1
    assert "t_stale_test" not in SoloTournamentService._last_refresh_ts

    cfg = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=8000,
        log_level="warning",
        access_log=False,
        backlog=64,
        limit_concurrency=32,
        timeout_keep_alive=5,
        h11_max_incomplete_event_size=16384,
    )
    assert cfg.backlog == 64
    assert cfg.limit_concurrency == 32


@pytest.mark.asyncio
async def test_fast_concurrent_gameplay_and_cached_media_paths():
    import asyncio
    import time
    import uuid
    from unittest.mock import AsyncMock, MagicMock
    from bot.services.game_service import GameService
    from bot.services.media_service import MediaService

    # 1. Resolved video paths stay cached in _video_path_cache across calls
    MediaService._video_path_cache.pop("six.mp4", None)
    resolved = MediaService._resolve_video_path("six.mp4")
    assert resolved is not None and "six.mp4" in MediaService._video_path_cache

    # 2. prompt_bowler dispatches DM, stale prompt delete & group clip concurrently
    async def slow_call(*args, **kwargs):
        await asyncio.sleep(0.04)
        return MagicMock(message_id=901, animation=MagicMock(file_id="fid_test"))

    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock(side_effect=slow_call)
    mock_bot.send_animation = AsyncMock(side_effect=slow_call)
    mock_bot.delete_message = AsyncMock(side_effect=slow_call)
    mock_bot._me = MagicMock(username="TestCricketBot")

    m = GameEngine.create_match(f"m_fast_{uuid.uuid4().hex[:5]}", 701, "FastBat", 702, "FastBowl", group_chat_id=-100555666)
    GameService.active_matches[m.match_id] = m
    GameService._last_prompt_msg_id[m.match_id] = 888
    try:
        t0 = time.perf_counter()
        await GameService.prompt_bowler(m, mock_bot)
        elapsed = time.perf_counter() - t0
        # 3 sequential 40ms calls would take >=0.12s; concurrent dispatch settles in ~0.04s
        assert elapsed < 0.095
        mock_bot.send_message.assert_awaited_once()
        mock_bot.delete_message.assert_awaited_once()

        # 3. handle_bowler_delivery concurrently sends DM reaction/reply & group prompt
        dm_msg = MagicMock()
        dm_msg.reply = AsyncMock(side_effect=slow_call)
        dm_msg.react = AsyncMock(side_effect=slow_call)
        GameService._transient_msgs[m.match_id] = [(-100555666, 777)]

        t1 = time.perf_counter()
        ok, _ = await GameService.handle_bowler_delivery(m.match_id, 702, 4, mock_bot, source_message=dm_msg)
        elapsed_bowl = time.perf_counter() - t1
        assert ok is True
        assert elapsed_bowl < 0.095
        dm_msg.react.assert_awaited_once()
        dm_msg.reply.assert_awaited_once()
    finally:
        GameService.cleanup_match_cache(m.match_id)
        from database.json_manager import db
        await db.delete("active_matches", m.match_id)


@pytest.mark.asyncio
async def test_tie_timer_super_over_paused_recovery_and_html_escaping():
    import uuid
    from unittest.mock import AsyncMock, MagicMock, patch
    from bot.handlers.player_handlers import cmd_history, _build_stats_text
    from bot.handlers.player_handlers import on_leaderboard_image
    from bot.services.game_service import GameService
    from bot.services.stats_service import StatsService
    from database.json_manager import db
    from game_engine.commentary import CommentaryEngine
    from game_engine.models import InningsState, MatchState, MatchStatus
    from game_engine.scoreboard import ScoreboardFormatter

    mid_paused = f"m_paused_{uuid.uuid4().hex[:6]}"
    mid_tied = f"m_tied_{uuid.uuid4().hex[:6]}"
    mid_solo = f"m_solo_{uuid.uuid4().hex[:6]}"

    try:
        # 1. HTML escaping protects usernames with <, >, & in scoreboard and commentary
        evil_match = MatchState(
            match_id="m_html_esc",
            player1_id=101,
            player1_username="<Bat&1>",
            player2_id=102,
            player2_username="<Bowl&2>",
            current_batsman_id=101,
            current_batsman_username="<Bat&1>",
            current_bowler_id=102,
            current_bowler_username="<Bowl&2>",
            first_innings=InningsState(
                innings_id="i1", innings_num=1,
                batsman_id=101, batsman_username="<Bat&1>",
                bowler_id=102, bowler_username="<Bowl&2>",
                runs=12, balls=3,
            ),
            status=MatchStatus.IN_PROGRESS,
        )
        sb_html = ScoreboardFormatter.format_live_scoreboard(evil_match)
        assert "&lt;Bat&amp;1&gt;" in sb_html
        assert "<Bat&1>" not in sb_html
        comm = CommentaryEngine.generate_ball_commentary("<Bat&1>", "<Bowl&2>", 6, False, 0, 6, 1)["commentary"]
        assert "&lt;Bat&amp;1&gt;" in comm or "&lt;Bowl&amp;2&gt;" in comm
        assert "<Bat&1>" not in comm and "<Bowl&2>" not in comm

        # 2. recover_active_matches restores PAUSED matches & save_match pops COMPLETED matches
        paused_match = MatchState(
            match_id=mid_paused,
            player1_id=201,
            player1_username="PauseP1",
            player2_id=202,
            player2_username="PauseP2",
            current_batsman_id=201,
            current_batsman_username="PauseP1",
            current_bowler_id=202,
            current_bowler_username="PauseP2",
            status=MatchStatus.PAUSED,
        )
        await GameService.save_match(paused_match)
        assert mid_paused in GameService.active_matches
        GameService.active_matches.pop(mid_paused, None)
        await GameService.recover_active_matches()
        assert mid_paused in GameService.active_matches

        paused_match.status = MatchStatus.COMPLETED
        await GameService.save_match(paused_match)
        assert mid_paused not in GameService.active_matches

        # 3. _turn_timer_worker starts Super Over on 2nd-innings tie
        tied_match = GameService.active_matches[mid_tied] = MatchState(
            match_id=mid_tied,
            player1_id=301,
            player1_username="TieP1",
            player2_id=302,
            player2_username="TieP2",
            current_innings=2,
            current_batsman_id=302,
            current_batsman_username="TieP2",
            current_bowler_id=301,
            current_bowler_username="TieP1",
            pending_bowler_number=4,
            group_chat_id=-100444555,
            status=MatchStatus.IN_PROGRESS,
            first_innings=InningsState(
                innings_id="ti1", innings_num=1,
                batsman_id=301, batsman_username="TieP1",
                bowler_id=302, bowler_username="TieP2",
                runs=0, balls=6, is_completed=True,
            ),
            second_innings=InningsState(
                innings_id="ti2", innings_num=2,
                batsman_id=302, batsman_username="TieP2",
                bowler_id=301, bowler_username="TieP1",
                runs=4, balls=5, target=1,
            ),
            target=1,
        )
        tied_match.player_warnings["302"] = 2  # Next timeout (-6 clamped to 0) causes dismissal -> tie at 0 vs 0
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock(return_value=MagicMock(message_id=501))
        mock_bot.send_animation = AsyncMock(return_value=MagicMock(message_id=502))
        mock_bot.delete_message = AsyncMock()
        mock_bot._me = MagicMock(username="TestBot")

        async def fast_sleep(_sec):
            return None

        with patch("bot.services.game_service.asyncio.sleep", side_effect=fast_sleep), \
             patch.object(GameService, "prompt_bowler", AsyncMock()) as p_bowl:
            await GameService._turn_timer_worker(mid_tied, "batsman", mock_bot, timeout_seconds=1)
            assert tied_match.is_super_over is True
            assert tied_match.status == MatchStatus.IN_PROGRESS
            p_bowl.assert_awaited()

        # 4. Career stats strip legacy recent_matches cleanly and cmd_history falls back to career stats
        clean_stat = StatsService._ensure_stats_fields({"total_runs": 18, "recent_matches": [{"match_id": mid_solo}]})
        assert "recent_matches" not in clean_stat
        hist_msg = MagicMock()
        hist_msg.from_user = MagicMock(id=499)
        hist_msg.chat = MagicMock(id=499, type="private")
        hist_msg.answer = AsyncMock()
        hist_msg.reply = AsyncMock()
        await cmd_history(hist_msg)
        replied_txt = hist_msg.reply.call_args[0][0] if hist_msg.reply.await_args else hist_msg.answer.call_args[0][0]
        assert "career stats" in replied_txt.lower()

        # 5. StatsService.refresh_leaderboards tolerates malformed dict entries & on_leaderboard_image supports high/winpct/streak
        stats_db = await db.load("statistics")
        stats_db["bad_metadata_key"] = "not_a_dict"
        await db.save("statistics", stats_db)
        try:
            lb = await StatsService.refresh_leaderboards(max_age=0.0)
            assert "highest_score" in lb
        finally:
            stats_db = await db.load("statistics")
            stats_db.pop("bad_metadata_key", None)
            await db.save("statistics", stats_db)

        for cat_key, exp_title in (("high", "HIGHEST SCORE"), ("winpct", "BEST WIN %"), ("streak", "LONGEST STREAK")):
            cb = MagicMock()
            cb.data = f"lb_img:{cat_key}"
            cb.message = MagicMock(chat=MagicMock(id=-100444555))
            cb.answer = AsyncMock()
            with patch("bot.services.media_service.MediaService.send_generated_image", AsyncMock()) as send_img:
                await on_leaderboard_image(cb, mock_bot)
                assert exp_title in send_img.call_args[0][4]
    finally:
        for mid in (mid_paused, mid_tied, mid_solo):
            GameService.cleanup_match_cache(mid)
        active_all = await db.load("active_matches")
        active_dirty = False
        for mid in (mid_paused, mid_tied, mid_solo):
            if active_all.pop(mid, None) is not None:
                active_dirty = True
        if active_dirty:
            await db.save("active_matches", active_all)


@pytest.mark.asyncio
async def test_performance_negative_avatar_cache_and_render_cache_clearing():
    from unittest.mock import AsyncMock, MagicMock
    from bot.services.media_service import MediaService
    from game_engine.scoreboard_image import (
        ScoreboardImageGenerator,
        _ball_sprite_patch,
        _card_chrome_patch,
        clear_render_caches,
    )

    uid = 99887766
    MediaService._avatar_cache.pop(uid, None)
    try:
        mock_bot = AsyncMock()
        mock_bot.get_user_profile_photos = AsyncMock(return_value=MagicMock(photos=[]))
        assert await MediaService.get_user_avatar_bytes(mock_bot, uid) is None
        assert await MediaService.get_user_avatar_bytes(mock_bot, uid) is None
        # Second call hits negative cache instead of repeating Telegram HTTP lookup
        mock_bot.get_user_profile_photos.assert_awaited_once()
    finally:
        MediaService._avatar_cache.pop(uid, None)

    m = GameEngine.create_match("m_perf_cache", 1, "PerfBat", 2, "PerfBowl")
    GameEngine.record_bowler_choice(m, 2, 4)
    GameEngine.record_batsman_choice(m, 1, 6)
    img_bytes = ScoreboardImageGenerator.render_over_card(m, m.first_innings)
    assert img_bytes.startswith(b"\xff\xd8\xff")
    assert _card_chrome_patch.cache_info().currsize >= 1
    assert _ball_sprite_patch.cache_info().currsize >= 1
    clear_render_caches()
    assert _card_chrome_patch.cache_info().currsize == 0
    assert _ball_sprite_patch.cache_info().currsize == 0


@pytest.mark.asyncio
async def test_o1_match_indexes_slab_cache_and_tournament_pruning(tmp_path):
    from unittest.mock import patch
    from bot.services.game_service import GameService
    from database.json_manager import JSONDatabaseManager
    from game_engine.scoreboard_image import ScoreboardImageGenerator, _card_slab_patch, clear_render_caches

    # 1. O(1) active match indexes tolerate direct active_matches mutations and cache cleanly
    m = GameEngine.create_match("m_idx_1", 111, "IdxBat", 222, "IdxBowl", group_chat_id=-1005151)
    GameService.active_matches[m.match_id] = m
    try:
        assert GameService.get_active_match_for_group(-1005151) is m
        assert GameService.get_active_bowler_match(222) is m
        m.pending_bowler_number = 5
        assert GameService.get_active_bowler_match(222) is None

        m_dm = GameEngine.create_match("m_idx_dm", 333, "DmBat", -999999, "Bot", group_chat_id=333)
        m_dm.pending_bowler_number = 2
        GameService.active_matches[m_dm.match_id] = m_dm
        try:
            assert GameService.get_active_dm_batsman_match(333) is m_dm
        finally:
            GameService.cleanup_match_cache(m_dm.match_id)
    finally:
        GameService.cleanup_match_cache(m.match_id)
        from database.json_manager import db
        await db.delete("active_matches", m.match_id)

    # 2. _card_slab_patch populates during render and clears cleanly
    clear_render_caches()
    ScoreboardImageGenerator.render_over_card(m, m.first_innings)
    assert _card_slab_patch.cache_info().currsize >= 1
    clear_render_caches()
    assert _card_slab_patch.cache_info().currsize == 0

    # 3. cleanup_match_db prunes excess completed tournaments along with orphan teams/participants
    iso_db = JSONDatabaseManager(data_dir=tmp_path / "prune_t")
    await iso_db.save("tournaments", {
        "old_1": {"tournament_id": "old_1", "status": "completed", "completed_at": 10.0},
        "old_2": {"tournament_id": "old_2", "status": "cancelled", "created_at": 20.0},
        "keep_3": {"tournament_id": "keep_3", "status": "completed", "completed_at": 30.0},
        "active_4": {"tournament_id": "active_4", "status": "active", "created_at": 40.0},
    })
    await iso_db.save("teams", {"old_1": {"Team A": []}, "keep_3": {"Team A": []}})
    await iso_db.save("participants", [
        {"tournament_id": "old_1", "user_id": 1},
        {"tournament_id": "active_4", "user_id": 2},
    ])
    with patch("bot.services.game_service.db", iso_db):
        await GameService.cleanup_match_db("none_match", max_completed_matches=20, max_completed_tournaments=1)
    t_after = await iso_db.load("tournaments")
    assert set(t_after.keys()) == {"keep_3", "active_4"}
    assert "old_1" not in await iso_db.load("teams")
    assert all(p["tournament_id"] != "old_1" for p in await iso_db.load("participants"))


@pytest.mark.asyncio
async def test_layout_base_caches_active_match_split_recent_history_and_dm_cache(tmp_path):
    from unittest.mock import AsyncMock, MagicMock, patch
    from database.json_manager import JSONDatabaseManager
    from bot.services.game_service import GameService
    from bot.services.stats_service import StatsService
    from bot.services.media_service import MediaService
    from game_engine.scoreboard_image import (
        ScoreboardImageGenerator,
        _over_layout_base,
        _player_layout_base,
        clear_render_caches,
    )

    # 1. Pre-baked over & player layout caches populate on render and clear cleanly
    clear_render_caches()
    m = GameEngine.create_match("m_layout_1", 111, "P1", 222, "P2", group_chat_id=-100991)
    ScoreboardImageGenerator.render_over_card(m, m.first_innings)
    ScoreboardImageGenerator.render_over_card(m, m.first_innings)
    assert _over_layout_base.cache_info().currsize >= 1
    assert _over_layout_base.cache_info().hits >= 1

    sample_stats = {"total_runs": 620, "matches_won": 25, "elo": 1620, "matches_played": 30}
    ScoreboardImageGenerator.render_player_card(111, "P1", sample_stats)
    ScoreboardImageGenerator.render_player_card(111, "P1", sample_stats)
    assert _player_layout_base.cache_info().currsize >= 1
    assert _player_layout_base.cache_info().hits >= 1
    clear_render_caches()
    assert _over_layout_base.cache_info().currsize == 0
    assert _player_layout_base.cache_info().currsize == 0

    # 2. Active matches persist only to "active_matches"; finished matches update career stats without saving archives
    iso_db = JSONDatabaseManager(data_dir=tmp_path / "split_history")
    with patch("bot.services.game_service.db", iso_db), \
         patch("bot.services.stats_service.db", iso_db), \
         patch("bot.handlers.player_handlers.db", iso_db), \
         patch.object(StatsService, "schedule_leaderboard_refresh", lambda: None):
        await GameService.save_match(m, flush_disk=True)
        assert "m_layout_1" in await iso_db.load("active_matches")
        assert "m_layout_1" not in await iso_db.load("matches")

        m.status = MatchStatus.COMPLETED
        m.winner_id = 111
        m.winner_username = "P1"
        m.result_text = "P1 won by 10 runs!"
        await GameService.save_match(m, flush_disk=True)
        await StatsService.update_match_stats(m)

        assert "m_layout_1" not in await iso_db.load("active_matches")
        assert await iso_db.load("matches") == {}
        assert await iso_db.load("ball_history") == []
        p1_stats = (await iso_db.load("statistics")).get("111", {})
        assert p1_stats.get("matches_played") == 1
        assert p1_stats.get("matches_won") == 1
        assert "recent_matches" not in p1_stats

    # 3. DM verification cache skips redundant send_chat_action for same bot, isolates different bots
    open_bot = MagicMock()
    open_bot.send_chat_action = AsyncMock(return_value=True)
    blocked_bot = MagicMock()
    blocked_bot.send_chat_action = AsyncMock(side_effect=RuntimeError("Forbidden"))
    MediaService.invalidate_dm_verified(open_bot, 555666)
    try:
        assert await MediaService.ensure_dm_open(open_bot, 555666) is True
        assert await MediaService.ensure_dm_open(open_bot, 555666) is True
        assert open_bot.send_chat_action.await_count == 1
        assert await MediaService.ensure_dm_open(blocked_bot, 555666) is False
        MediaService.invalidate_dm_verified(open_bot, 555666)
        assert await MediaService.ensure_dm_open(open_bot, 555666) is True
        assert open_bot.send_chat_action.await_count == 2
    finally:
        MediaService.invalidate_dm_verified(open_bot, 555666)
        MediaService.invalidate_dm_verified(blocked_bot, 555666)


def test_inter_fonts_smooth_avatars_medallion_podium_and_2col_keyboards():
    import io
    from pathlib import Path
    from PIL import Image
    from bot.keyboards.game_keyboards import (
        get_group_start_keyboard,
        get_profile_keyboard,
        get_leaderboard_keyboard,
        get_match_end_keyboard,
    )
    from game_engine.scoreboard_image import (
        ScoreboardImageGenerator,
        _FONTS_DIR,
        _load_base_font,
        _avatar_circle_mask,
        _center_medallion_patch,
        clear_render_caches,
    )

    assert (_FONTS_DIR / "regular.ttf").exists()
    assert (_FONTS_DIR / "bold.ttf").exists()
    _load_base_font.cache_clear()
    assert _load_base_font(False).getname()[0] == "Inter"
    assert _load_base_font(True).getname()[0] == "Inter"

    av = Image.new("RGB", (80, 80), (20, 110, 220))
    buf = io.BytesIO()
    av.save(buf, format="JPEG")
    av_bytes = buf.getvalue()
    buf.close()
    av.close()

    clear_render_caches()
    m = GameEngine.create_match("m_ui_2", 10, "RoyalCaptain", 20, "CyberBowler", team1_name="Royal Strikers", team2_name="Cyber Titans")
    GameEngine.record_bowler_choice(m, 20, 2)
    GameEngine.record_batsman_choice(m, 10, 6)
    vs_bytes = ScoreboardImageGenerator.render_versus_card(m, {10: av_bytes, 20: av_bytes})
    assert vs_bytes.startswith(b"\xff\xd8\xff")
    assert _avatar_circle_mask.cache_info().currsize >= 1
    assert _center_medallion_patch.cache_info().currsize >= 1

    pod_bytes = ScoreboardImageGenerator.render_leaderboard_podium(
        "TOP WINS",
        [{"user_id": 10, "username": "RoyalCaptain", "wins": 12}, {"user_id": 20, "username": "CyberBowler", "wins": 9}],
        lambda p: f"{p['wins']} Wins",
        avatars={10: av_bytes},
    )
    assert pod_bytes.startswith(b"\xff\xd8\xff")
    clear_render_caches()
    assert _avatar_circle_mask.cache_info().currsize == 0
    assert _center_medallion_patch.cache_info().currsize == 0

    for kb in (
        get_group_start_keyboard(),
        get_profile_keyboard("stats"),
        get_leaderboard_keyboard("wins"),
        get_match_end_keyboard(),
    ):
        assert max(len(row) for row in kb.inline_keyboard) <= 2


def test_hard_fair_bot_ai_patterns_and_idle_render_cache_clear():
    from game_engine.bot_ai import BotPsychologyEngine
    from game_engine.scoreboard_image import (
        ScoreboardImageGenerator,
        _cached_bg_surface,
        clear_idle_render_caches,
        clear_render_caches,
    )

    # 1. Anti-macro repeat punishment: 4+ consecutive identical shots get heavily countered
    repeat_bowls = [
        BotPsychologyEngine.choose_bowling_number(human_bat_history=[6, 6, 6, 6], balls_played=4)
        for _ in range(40)
    ]
    assert repeat_bowls.count(6) >= 26

    # 2. Cycle & ladder detection stay varied yet accurately track transitions
    cyc_bowls = [
        BotPsychologyEngine.choose_bowling_number(human_bat_history=[2, 6, 2, 6, 2, 6], balls_played=6)
        for _ in range(40)
    ]
    assert cyc_bowls.count(2) >= 10

    # 3. Batting AI avoids obvious repeated bowler trap (4 consecutive 5s) while staying randomized
    smart_bats = [
        BotPsychologyEngine.choose_batting_number(human_bowl_history=[5, 5, 5, 5], balls_played=4)
        for _ in range(40)
    ]
    assert smart_bats.count(5) <= 4
    assert len(set(smart_bats)) > 1

    # 4. clear_idle_render_caches clears heavy PIL bitmaps cleanly after idle window
    clear_render_caches()
    m = GameEngine.create_match("m_idle_pil", 1, "P1", 2, "P2")
    ScoreboardImageGenerator.render_solo_lobby_card("Test")
    assert _cached_bg_surface.cache_info().currsize >= 1
    assert clear_idle_render_caches(idle_seconds=9999.0) is False
    assert clear_idle_render_caches(idle_seconds=0.0) is True
    assert _cached_bg_surface.cache_info().currsize == 0


@pytest.mark.asyncio
async def test_fast_ram_cleanup_pipeline_and_post_match_reclaim(tmp_path):
    import asyncio
    import io
    from unittest.mock import patch
    from PIL import Image
    from database.json_manager import JSONDatabaseManager
    from bot.services.game_service import GameService
    from bot.services.media_service import MediaService
    from bot.services.system_metrics import perform_ram_cleanup
    from game_engine.scoreboard_image import ScoreboardImageGenerator, _cached_bg_surface, clear_render_caches

    iso_db = JSONDatabaseManager(data_dir=tmp_path / "fast_ram")
    iso_db._set_cache("active_matches", {"m_live": {"status": "in_progress"}})
    iso_db._set_cache("matches", {"m_done": {"status": "completed"}})
    iso_db._set_cache("statistics", {"1": {"total_runs": 10}})
    iso_db._set_cache("settings", {"bot_enabled": True})

    # 1. evict_table frees single table; evict_idle_caches preserves active_matches & settings
    assert iso_db.evict_table("statistics") is True
    assert "statistics" not in iso_db._cache
    iso_db.evict_idle_caches(max_idle_seconds=0.0)
    assert "matches" not in iso_db._cache
    assert "active_matches" in iso_db._cache
    assert "settings" in iso_db._cache

    # 2. Async offloaded avatar thumbnail encoder produces valid 80x80 JPEG bytes
    src_img = Image.new("RGB", (160, 160), (20, 120, 220))
    buf = io.BytesIO()
    src_img.save(buf, format="JPEG")
    thumb = await asyncio.to_thread(MediaService._encode_avatar_thumb, buf.getvalue())
    assert thumb.startswith(b"\xff\xd8\xff")
    with Image.open(io.BytesIO(thumb)) as decoded:
        assert decoded.size == (80, 80)

    # 3. Soft-watermark perform_ram_cleanup & MediaService.prune_caches reclaim idle PIL surfaces immediately
    clear_render_caches()
    ScoreboardImageGenerator.render_solo_lobby_card("RamSweep")
    assert _cached_bg_surface.cache_info().currsize >= 1
    with patch("database.json_manager.db", iso_db):
        res = perform_ram_cleanup(soft_watermark_mb=1.0)
    assert res["over_watermark"] is True
    assert _cached_bg_surface.cache_info().currsize == 0

    # 4. Post-match delayed cleanup fires quickly and leaves caches clear
    ScoreboardImageGenerator.render_solo_lobby_card("PostMatch")
    assert _cached_bg_surface.cache_info().currsize >= 1
    GameService.schedule_post_match_cleanup(delay_seconds=0.02)
    task = GameService._post_cleanup_task
    assert task is not None
    await task
    assert _cached_bg_surface.cache_info().currsize == 0


@pytest.mark.asyncio
async def test_turn_resilience_against_reply_and_media_errors_prevents_match_stall(tmp_path):
    from unittest.mock import AsyncMock, MagicMock, patch
    from bot.services.game_service import GameService
    from database.json_manager import JSONDatabaseManager
    from game_engine.bot_ai import BotPsychologyEngine

    iso_db = JSONDatabaseManager(data_dir=tmp_path / "turn_resilience")
    human_id = 776655
    bot = MagicMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=201))
    bot.delete_message = AsyncMock()

    # 1. Human bowling to Bot AI when source_message.reply raises -> Bot STILL bats & prompts next turn
    m_bowl = GameEngine.create_match(
        "m_res_bowl", BotPsychologyEngine.BOT_USER_ID, BotPsychologyEngine.BOT_USERNAME,
        human_id, "HumanBowl", group_chat_id=human_id, max_balls=12, wickets_per_innings=1,
    )
    m_bowl.current_batsman_id = BotPsychologyEngine.BOT_USER_ID
    m_bowl.current_batsman_username = BotPsychologyEngine.BOT_USERNAME
    m_bowl.current_bowler_id = human_id
    m_bowl.current_bowler_username = "HumanBowl"
    GameService.active_matches[m_bowl.match_id] = m_bowl
    GameService._refresh_match_indexes(m_bowl)

    bad_src = MagicMock()
    bad_src.reply = AsyncMock(side_effect=RuntimeError("Message deleted"))
    bad_src.react = AsyncMock(side_effect=RuntimeError("Reaction forbidden"))

    try:
        with patch("bot.services.game_service.db", iso_db), \
             patch("bot.services.media_service.MediaService.send_video_or_animation", AsyncMock(side_effect=RuntimeError("Net blip"))), \
             patch("bot.services.stats_service.StatsService.schedule_leaderboard_refresh", lambda: None):
            ok, _ = await GameService.handle_bowler_delivery(m_bowl.match_id, human_id, 3, bot, source_message=bad_src)
        assert ok is True
        # Ball resolved cleanly & next turn progressed (either match ended OR timer active)
        if m_bowl.status == MatchStatus.IN_PROGRESS:
            assert m_bowl.match_id in GameService._turn_timers
            assert not GameService._turn_timers[m_bowl.match_id].done()
    finally:
        GameService.cleanup_match_cache(m_bowl.match_id)

    # 2. Human batting against Bot AI when cleanup_transients / video / persistence raise -> turn STILL advances to next prompt & timer
    m_bat = GameEngine.create_match(
        "m_res_bat", human_id, "HumanBat",
        BotPsychologyEngine.BOT_USER_ID, BotPsychologyEngine.BOT_USERNAME,
        group_chat_id=human_id, max_balls=12, wickets_per_innings=1,
    )
    GameEngine.record_bowler_choice(m_bat, BotPsychologyEngine.BOT_USER_ID, 4)
    GameService.active_matches[m_bat.match_id] = m_bat
    GameService._refresh_match_indexes(m_bat)

    try:
        with patch("bot.services.game_service.db", iso_db), \
             patch.object(GameService, "cleanup_transients", AsyncMock(side_effect=RuntimeError("Transient err"))), \
             patch.object(GameService, "_send_ball_outcome", AsyncMock(side_effect=RuntimeError("Video err"))), \
             patch("bot.services.stats_service.StatsService.schedule_leaderboard_refresh", lambda: None):
            ok, _ = await GameService.handle_batsman_shot(m_bat.match_id, human_id, 6, bot, source_message=bad_src)
        assert ok is True
        if m_bat.status == MatchStatus.IN_PROGRESS:
            assert m_bat.match_id in GameService._turn_timers
            assert not GameService._turn_timers[m_bat.match_id].done()
    finally:
        GameService.cleanup_match_cache(m_bat.match_id)
