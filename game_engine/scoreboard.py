from typing import Optional, List
from game_engine.models import MatchState, InningsState, BallEvent, MatchStatus
from game_engine.commentary import CommentaryEngine

class ScoreboardFormatter:
    """
    Generates beautiful, compliant Telegram live scoreboards, over summaries,
    chase meters, match summary cards, and ball outcome messages.
    """

    @staticmethod
    def _format_overs(balls: int) -> str:
        return f"{balls // 6}.{balls % 6}"

    @staticmethod
    def _format_crr(runs: int, balls: int) -> str:
        if balls <= 0:
            return "0.00"
        return f"{(runs / balls) * 6:.2f}"

    @staticmethod
    def _format_over_summary(inn: InningsState) -> str:
        if not inn or not inn.recent_balls:
            return ""
        # Show the current/just-completed over (up to 6 balls)
        rem = len(inn.recent_balls) % 6
        slice_len = 6 if rem == 0 else rem
        over_balls = inn.recent_balls[-slice_len:]
        over_runs = sum(int(b) for b in over_balls if b.isdigit())
        label = "Last Over" if rem == 0 else "This Over"
        return f"{label}: {' • '.join(over_balls)} ({over_runs} runs)"

    @staticmethod
    def _format_chase_meter(match: MatchState, second_inn: InningsState) -> str:
        if match.target is None or match.status in [MatchStatus.COMPLETED, MatchStatus.TIED]:
            return ""
        needed = max(0, match.target - second_inn.runs)
        pct = min(1.0, second_inn.runs / max(1, match.target))
        filled = int(round(pct * 10))
        bar = "█" * filled + "░" * (10 - filled)

        if match.max_balls > 0:
            balls_left = max(0, match.max_balls - second_inn.balls)
            rrr = f"{(needed / balls_left) * 6:.2f}" if balls_left > 0 else "∞"
            return (
                f"📊 <b>Chase Meter:</b> [{bar}] {int(pct * 100)}%\n"
                f"🎯 Need <b>{needed}</b> run(s) from <b>{balls_left}</b> ball(s) | RRR: <b>{rrr}</b>\n"
            )
        return (
            f"📊 <b>Chase Meter:</b> [{bar}] {int(pct * 100)}%\n"
            f"🎯 Need <b>{needed}</b> run(s) to win\n"
        )

    @staticmethod
    def format_live_scoreboard(match: MatchState) -> str:
        if match.is_solo_rotation:
            return ScoreboardFormatter._format_solo_rotation_scoreboard(match)

        p1 = (match.player1_username or f"Player {match.player1_id}").lstrip("@")
        p2 = (match.player2_username or f"Player {match.player2_id}").lstrip("@")
        t1_label = f"{match.team1_name} ({p1})" if match.team1_name else p1
        t2_label = f"{match.team2_name} ({p2})" if match.team2_name else p2

        first_inn = match.first_innings
        second_inn = match.second_innings

        # 1st Innings string
        if first_inn:
            f_batsman = first_inn.batsman_username.lstrip("@")
            f_bowler = first_inn.bowler_username.lstrip("@")
            f_overs = ScoreboardFormatter._format_overs(first_inn.balls)
            f_crr = ScoreboardFormatter._format_crr(first_inn.runs, first_inn.balls)
            f_text = (
                f"Batsman: <b>{f_batsman}</b> | Bowler: <b>{f_bowler}</b>\n"
                f"Score: <b>{first_inn.runs}/{first_inn.wickets}</b> "
                f"({f_overs} Ov | CRR: {f_crr})"
            )
            f_over_line = ScoreboardFormatter._format_over_summary(first_inn)
            if f_over_line and match.current_innings == 1:
                f_text += f"\n{f_over_line}"
            if first_inn.is_completed:
                f_text += f"\nStatus: Completed ({first_inn.dismissal_reason or 'End'})"
        else:
            f_text = "Pending"

        # 2nd Innings string
        if second_inn:
            s_batsman = second_inn.batsman_username.lstrip("@")
            s_bowler = second_inn.bowler_username.lstrip("@")
            s_overs = ScoreboardFormatter._format_overs(second_inn.balls)
            s_crr = ScoreboardFormatter._format_crr(second_inn.runs, second_inn.balls)
            s_text = (
                f"Batsman: <b>{s_batsman}</b> | Bowler: <b>{s_bowler}</b>\n"
                f"Score: <b>{second_inn.runs}/{second_inn.wickets}</b> "
                f"({s_overs} Ov | CRR: {s_crr})"
            )
            s_over_line = ScoreboardFormatter._format_over_summary(second_inn)
            if s_over_line and match.current_innings == 2:
                s_text += f"\n{s_over_line}"
            if second_inn.is_completed:
                s_text += f"\nStatus: Completed ({second_inn.dismissal_reason or 'End'})"
        else:
            s_text = "Pending"

        target_str = str(match.target) if match.target is not None else "Pending"
        status_display = match.status.value.replace("_", " ").upper()
        title = "🔥 <b>JPL CRICKET BOT • SUPER OVER</b>" if match.is_super_over else "🏏 <b>JPL CRICKET BOT • SCORECARD</b>"

        text = (
            f"{title}\n\n"
            f"⚔️ <b>{t1_label} VS {t2_label}</b> ({match.round_name})\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🥇 <b>{match.team1_name.upper() + ' • ' if match.team1_name else ''}FIRST INNINGS</b>\n"
            f"{f_text}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🥈 <b>{match.team2_name.upper() + ' • ' if match.team2_name else ''}SECOND INNINGS</b>\n"
            f"{s_text}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 <b>TARGET:</b> {target_str}\n"
        )

        if second_inn and match.current_innings == 2:
            text += ScoreboardFormatter._format_chase_meter(match, second_inn)

        text += f"⚡ <b>STATUS:</b> {status_display}\n"

        if match.status == MatchStatus.COMPLETED and match.result_text:
            clean_res = match.result_text.replace("@", "")
            text += f"\n🏆 <b>RESULT:</b> {clean_res}"

        return text

    @staticmethod
    def _format_solo_rotation_scoreboard(match: MatchState) -> str:
        inn = match.first_innings
        bat_name = match.current_batsman_username.lstrip("@")
        bowl_name = match.current_bowler_username.lstrip("@")
        overs_str = f"{match.solo_completed_overs}.{match.solo_over_balls}"
        bat_runs = inn.runs if inn else 0
        bat_balls = inn.balls if inn else 0
        crr = ScoreboardFormatter._format_crr(bat_runs, bat_balls)

        over_tokens = match.solo_over_recent_balls[-6:]
        over_runs = sum(int(b) for b in over_tokens if str(b).isdigit())
        over_label = "Last Over" if match.solo_over_balls == 0 and match.solo_completed_overs > 0 else "This Over"
        over_line = f"{over_label}: {' • '.join(over_tokens)} ({over_runs} runs)\n" if over_tokens else ""

        lines = []
        for idx, p in enumerate(match.solo_roster):
            uid = str(p["user_id"])
            st = match.solo_player_stats.get(uid, {})
            uname = p["username"].lstrip("@")
            if match.status == MatchStatus.IN_PROGRESS and idx == match.solo_batsman_idx:
                tag = "🏏"
            elif st.get("is_out"):
                tag = "❌"
            else:
                tag = "⏳"
            bowl_ov = ScoreboardFormatter._format_overs(st.get("balls_bowled", 0))
            lines.append(
                f"{idx + 1}. {tag} <b>{uname}</b>: <b>{st.get('runs', 0)}</b> ({st.get('balls', 0)}b)"
                f" | Bowl: {st.get('wickets_taken', 0)}/{st.get('runs_conceded', 0)} ({bowl_ov})"
            )

        roster_block = "\n".join(lines)
        text = (
            f"🏏 <b>JPL CRICKET BOT • SOLO TOURNAMENT</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🏏 Batter: <b>{bat_name}</b> — <b>{bat_runs}*</b> ({bat_balls}b | CRR {crr})\n"
            f"🎯 Bowler: <b>{bowl_name}</b> | Over: <b>{overs_str}</b>\n"
            f"{over_line}"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>PLAYER STANDINGS:</b>\n"
            f"{roster_block}"
        )
        if match.status == MatchStatus.COMPLETED and match.result_text:
            text += f"\n\n🏆 <b>RESULT:</b> {match.result_text.replace('@', '')}"
        return text

    @staticmethod
    def format_match_summary(match: MatchState) -> str:
        """
        Generates a clean post-match summary card with 4s, 6s, Strike Rate, and Man of the Match (no @ tags).
        """
        if match.is_solo_rotation:
            ranked = sorted(
                match.solo_player_stats.values(),
                key=lambda p: (-p["runs"], p["balls"], p["order"])
            )
            medals = ["🥇", "🥈", "🥉"]
            standings_lines = []
            for i, p in enumerate(ranked):
                prefix = medals[i] if i < 3 else f"{i + 1}."
                sr = f"{(p['runs'] / p['balls']) * 100:.1f}" if p["balls"] > 0 else "0.0"
                standings_lines.append(
                    f"{prefix} <b>{p['username'].lstrip('@')}</b>: <b>{p['runs']}</b> ({p['balls']}b) • SR {sr} • "
                    f"Bowl {p['wickets_taken']}/{p['runs_conceded']}"
                )
            winner_clean = (match.winner_username or "Champion").lstrip("@")
            res_clean = (match.result_text or "").replace("@", "")
            motm_line = (
                f"\n🏅 <b>Man of the Match:</b> <b>{match.motm_username.lstrip('@')}</b>"
                if match.motm_username
                else ""
            )
            return (
                f"📋 <b>JPL CRICKET BOT • SOLO SUMMARY</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                + "\n".join(standings_lines)
                + f"\n━━━━━━━━━━━━━━━━━━━━\n"
                f"🏆 <b>Champion:</b> <b>{winner_clean}</b>\n"
                f"📝 {res_clean}"
                f"{motm_line}"
            )
        def _inn_line(inn: Optional[InningsState], label: str) -> str:
            if not inn:
                return f"{label}: Did not bat"
            sr = f"{(inn.runs / inn.balls) * 100:.1f}" if inn.balls > 0 else "0.0"
            b_name = inn.batsman_username.lstrip("@")
            return (
                f"👤 <b>{b_name}</b>: <b>{inn.runs}/{inn.wickets}</b> ({inn.balls}b)\n"
                f"   ⚡ SR: <b>{sr}</b> | 4s: <b>{inn.fours}</b> | 6s: <b>{inn.sixes}</b>"
            )

        p1_score = 0.0
        p2_score = 0.0
        if match.first_innings:
            f = match.first_innings
            p1_score += f.runs + (f.fours * 1.5) + (f.sixes * 2.5)
            p2_score += f.wickets * 15
        if match.second_innings:
            s = match.second_innings
            p2_score += s.runs + (s.fours * 1.5) + (s.sixes * 2.5)
            p1_score += s.wickets * 15

        if match.winner_id == match.player1_id:
            p1_score += 20
        elif match.winner_id == match.player2_id:
            p2_score += 20

        if match.motm_username:
            motm = match.motm_username.lstrip("@")
        else:
            motm = (match.player1_username if p1_score >= p2_score else match.player2_username).lstrip("@")
        p1_clean = match.player1_username.lstrip("@")
        p2_clean = match.player2_username.lstrip("@")
        t1_head = f"{match.team1_name} ({p1_clean})" if match.team1_name else p1_clean
        t2_head = f"{match.team2_name} ({p2_clean})" if match.team2_name else p2_clean
        winner_clean = (match.winner_username or "Tie").lstrip("@")
        res_clean = (match.result_text or "").replace("@", "")

        return (
            f"📋 <b>JPL CRICKET BOT • MATCH SUMMARY</b>\n\n"
            f"⚔️ <b>{t1_head}</b> VS <b>{t2_head}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{_inn_line(match.first_innings, '1st Innings')}\n\n"
            f"{_inn_line(match.second_innings, '2nd Innings')}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🏆 <b>Winner:</b> <b>{winner_clean}</b>\n"
            f"📝 {res_clean}\n"
            f"🏅 <b>Man of the Match:</b> <b>{motm}</b>"
        )

    @staticmethod
    def format_ball_result(
        ball: BallEvent,
        match: MatchState,
        recent_runs: Optional[List[int]] = None
    ) -> str:
        batsman = ball.batsman_username.lstrip("@")
        bowler = ball.bowler_username.lstrip("@")
        current_inn = match.second_innings if ball.innings_num == 2 else match.first_innings
        if match.is_solo_rotation:
            bat_stat = match.solo_player_stats.get(str(ball.batsman_id), {})
            new_runs = bat_stat.get("runs", ball.current_score)
        else:
            new_runs = current_inn.runs if current_inn else ball.current_score
        prev_runs = max(0, new_runs - ball.runs_scored)

        comm = CommentaryEngine.generate_ball_commentary(
            batsman_username=batsman,
            bowler_username=bowler,
            runs_scored=ball.runs_scored,
            is_wicket=ball.is_wicket,
            prev_runs=prev_runs,
            new_runs=new_runs,
            ball_number=ball.ball_number,
            recent_runs=recent_runs
        )

        # Keep bowler's bowled number secret and omit running scoreboard from ball commentary
        if ball.is_wicket:
            header = f"💥 <b>OUT!</b> <b>{batsman}</b> played <b>{ball.batsman_number}</b> — Clean bowled by <b>{bowler}</b>!"
        elif ball.runs_scored == 0:
            header = f"⚪ <b>{batsman}</b> played <b>0</b> • <b>DOT BALL!</b>"
        else:
            run_word = "run" if ball.runs_scored == 1 else "runs"
            header = f"🏏 <b>{batsman}</b> played <b>{ball.batsman_number}</b> ➡️ <b>+{ball.runs_scored} {run_word}</b>!"

        text = f"{header}\n🎙️ <i>{comm['commentary']}</i>"
        if comm.get("achievement"):
            text += f"\n🏅 <b>{comm['achievement']}</b>"

        return text
