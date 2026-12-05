import html
from typing import Optional, List
from game_engine.models import MatchState, InningsState, BallEvent, MatchStatus
from game_engine.commentary import CommentaryEngine

_SEP = "──────────"


def _esc(val: Optional[str]) -> str:
    return html.escape(str(val or ""), quote=False)


class ScoreboardFormatter:
    """
    Generates crisp, mobile-friendly Telegram scoreboards, compact photo captions,
    chase meters, match summaries, and clean ball commentary messages.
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
                f"🎯 Need <b>{needed}</b> run(s) from <b>{balls_left}</b> ball(s) • RRR: <b>{rrr}</b>\n"
            )
        return (
            f"📊 <b>Chase Meter:</b> [{bar}] {int(pct * 100)}%\n"
            f"🎯 Need <b>{needed}</b> run(s) to win\n"
        )

    @staticmethod
    def format_over_caption(match: MatchState, inn: InningsState, solo_note: Optional[str] = None) -> str:
        """Compact 2-3 line caption for over_summary.jpg & /score photos (image holds full visuals)."""
        bat = _esc(inn.batsman_username.lstrip("@"))
        crr = ScoreboardFormatter._format_crr(inn.runs, inn.balls)
        if match.is_solo_rotation:
            ov = f"{match.solo_completed_overs}.{match.solo_over_balls}"
            lines = [f"🏏 <b>{bat}</b>: <b>{inn.runs}</b> ({inn.balls}b) • Ov <b>{ov}</b> • CRR {crr}"]
        else:
            ov = ScoreboardFormatter._format_overs(inn.balls)
            team = match.team1_name if inn.innings_num == 1 else match.team2_name
            label = f"{_esc(team)} ({bat})" if team else bat
            lines = [f"📊 <b>{label}</b> — <b>{inn.runs}/{inn.wickets}</b> ({ov} Ov • CRR {crr})"]

        if not match.is_solo_rotation and match.current_innings == 2 and match.target is not None:
            needed = max(0, match.target - inn.runs)
            if match.max_balls > 0:
                left = max(0, match.max_balls - inn.balls)
                rrr = f"{(needed / left) * 6:.2f}" if left > 0 else "∞"
                lines.append(f"🎯 Target <b>{match.target}</b> • Need <b>{needed}</b> off <b>{left}b</b> (RRR {rrr})")
            else:
                lines.append(f"🎯 Target <b>{match.target}</b> • Need <b>{needed}</b> to win")

        if solo_note:
            lines.append(solo_note)
        return "\n".join(lines)

    @staticmethod
    def format_match_caption(match: MatchState) -> str:
        """Concise 3-line highlight caption under match_scorecard.jpg."""
        winner_clean = _esc((match.winner_username or "Tie").lstrip("@"))
        res_clean = _esc((match.result_text or "").replace("@", ""))
        motm = _esc((match.motm_username or "").lstrip("@"))
        lines = [f"🏆 <b>Winner:</b> <b>{winner_clean}</b>"]
        if res_clean:
            lines.append(f"📝 {res_clean}")
        if motm:
            lines.append(f"🏅 <b>Man of the Match:</b> <b>{motm}</b>")
        return "\n".join(lines)

    @staticmethod
    def format_live_scoreboard(match: MatchState) -> str:
        if match.is_solo_rotation:
            return ScoreboardFormatter._format_solo_rotation_scoreboard(match)

        p1 = _esc((match.player1_username or f"Player {match.player1_id}").lstrip("@"))
        p2 = _esc((match.player2_username or f"Player {match.player2_id}").lstrip("@"))
        t1_label = f"{_esc(match.team1_name)} ({p1})" if match.team1_name else p1
        t2_label = f"{_esc(match.team2_name)} ({p2})" if match.team2_name else p2

        def _fmt_inn(inn: Optional[InningsState], inn_num: int) -> str:
            if not inn:
                return "Pending"
            bat = _esc(inn.batsman_username.lstrip("@"))
            bowl = _esc(inn.bowler_username.lstrip("@"))
            ov = ScoreboardFormatter._format_overs(inn.balls)
            crr = ScoreboardFormatter._format_crr(inn.runs, inn.balls)
            block = (
                f"<b>{bat}</b> (vs {bowl}): <b>{inn.runs}/{inn.wickets}</b> "
                f"({ov} Ov • CRR: {crr})"
            )
            ov_line = ScoreboardFormatter._format_over_summary(inn)
            if ov_line and match.current_innings == inn_num:
                block += f"\n{ov_line}"
            if inn.is_completed:
                block += f"\nStatus: {_esc(inn.dismissal_reason or 'Completed')}"
            return block

        first_inn = match.first_innings
        second_inn = match.second_innings
        target_str = str(match.target) if match.target is not None else "Pending"
        status_display = match.status.value.replace("_", " ").upper()
        title = "🔥 <b>SUPER OVER SCORECARD</b>" if match.is_super_over else "🏏 <b>LIVE SCORECARD</b>"

        text = (
            f"{title}\n"
            f"⚔️ <b>{t1_label}</b> vs <b>{t2_label}</b> ({_esc(match.round_name)})\n"
            f"{_SEP}\n"
            f"1st Inn: {_fmt_inn(first_inn, 1)}\n\n"
            f"2nd Inn: {_fmt_inn(second_inn, 2)}\n"
            f"{_SEP}\n"
            f"🎯 <b>Target:</b> {target_str}\n"
        )

        if second_inn and match.current_innings == 2:
            text += ScoreboardFormatter._format_chase_meter(match, second_inn)

        text += f"⚡ <b>Status:</b> {status_display}"

        if match.status == MatchStatus.COMPLETED and match.result_text:
            clean_res = _esc(match.result_text.replace("@", ""))
            text += f"\n🏆 <b>Result:</b> {clean_res}"

        return text

    @staticmethod
    def _format_solo_rotation_scoreboard(match: MatchState) -> str:
        inn = match.first_innings
        bat_name = _esc(match.current_batsman_username.lstrip("@"))
        bowl_name = _esc(match.current_bowler_username.lstrip("@"))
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
            uname = _esc(p["username"].lstrip("@"))
            if match.status == MatchStatus.IN_PROGRESS and idx == match.solo_batsman_idx:
                tag = "🏏"
            elif st.get("is_out"):
                tag = "❌"
            else:
                tag = "⏳"
            bowl_ov = ScoreboardFormatter._format_overs(st.get("balls_bowled", 0))
            lines.append(
                f"{idx + 1}. {tag} <b>{uname}</b>: <b>{st.get('runs', 0)}</b> ({st.get('balls', 0)}b) "
                f"• Bowl {st.get('wickets_taken', 0)}/{st.get('runs_conceded', 0)} ({bowl_ov})"
            )

        text = (
            f"🏏 <b>SOLO ARENA SCORECARD</b>\n"
            f"{_SEP}\n"
            f"Batter: <b>{bat_name}</b> — <b>{bat_runs}*</b> ({bat_balls}b • CRR {crr})\n"
            f"Bowler: <b>{bowl_name}</b> • Over: <b>{overs_str}</b>\n"
            f"{over_line}"
            f"{_SEP}\n"
            + "\n".join(lines)
        )
        if match.status == MatchStatus.COMPLETED and match.result_text:
            text += f"\n\n🏆 <b>Result:</b> {_esc(match.result_text.replace('@', ''))}"
        return text

    @staticmethod
    def format_match_summary(match: MatchState) -> str:
        """Clean text match summary card with 4s, 6s, Strike Rate, and MOTM (no @ tags)."""
        if match.is_solo_rotation:
            ranked = sorted(
                match.solo_player_stats.values(),
                key=lambda p: (-p["runs"], p["balls"], p["order"]),
            )
            medals = ["🥇", "🥈", "🥉"]
            standings_lines = []
            for i, p in enumerate(ranked):
                prefix = medals[i] if i < 3 else f"{i + 1}."
                sr = f"{(p['runs'] / p['balls']) * 100:.1f}" if p["balls"] > 0 else "0.0"
                standings_lines.append(
                    f"{prefix} <b>{_esc(p['username'].lstrip('@'))}</b>: <b>{p['runs']}</b> ({p['balls']}b) • SR {sr} • "
                    f"Bowl {p['wickets_taken']}/{p['runs_conceded']}"
                )
            winner_clean = _esc((match.winner_username or "Champion").lstrip("@"))
            res_clean = _esc((match.result_text or "").replace("@", ""))
            motm_line = (
                f"\n🏅 <b>Man of the Match:</b> <b>{_esc(match.motm_username.lstrip('@'))}</b>"
                if match.motm_username
                else ""
            )
            return (
                f"📋 <b>SOLO MATCH SUMMARY</b>\n"
                f"{_SEP}\n"
                + "\n".join(standings_lines)
                + f"\n{_SEP}\n"
                f"🏆 <b>Champion:</b> <b>{winner_clean}</b>\n"
                f"📝 {res_clean}"
                f"{motm_line}"
            )

        def _inn_line(inn: Optional[InningsState], label: str) -> str:
            if not inn:
                return f"{label}: Did not bat"
            sr = f"{(inn.runs / inn.balls) * 100:.1f}" if inn.balls > 0 else "0.0"
            b_name = _esc(inn.batsman_username.lstrip("@"))
            return (
                f"<b>{b_name}</b>: <b>{inn.runs}/{inn.wickets}</b> ({inn.balls}b) • "
                f"SR {sr} • 4s: <b>{inn.fours}</b> • 6s: <b>{inn.sixes}</b>"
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
            motm = _esc(match.motm_username.lstrip("@"))
        else:
            motm = _esc((match.player1_username if p1_score >= p2_score else match.player2_username).lstrip("@"))

        p1_clean = _esc(match.player1_username.lstrip("@"))
        p2_clean = _esc(match.player2_username.lstrip("@"))
        t1_head = f"{_esc(match.team1_name)} ({p1_clean})" if match.team1_name else p1_clean
        t2_head = f"{_esc(match.team2_name)} ({p2_clean})" if match.team2_name else p2_clean
        winner_clean = _esc((match.winner_username or "Tie").lstrip("@"))
        res_clean = _esc((match.result_text or "").replace("@", ""))

        return (
            f"📋 <b>MATCH SUMMARY</b>\n"
            f"⚔️ <b>{t1_head}</b> vs <b>{t2_head}</b>\n"
            f"{_SEP}\n"
            f"1st Inn: {_inn_line(match.first_innings, '1st Innings')}\n"
            f"2nd Inn: {_inn_line(match.second_innings, '2nd Innings')}\n"
            f"{_SEP}\n"
            f"🏆 <b>Winner:</b> <b>{winner_clean}</b>\n"
            f"📝 {res_clean}\n"
            f"🏅 <b>Man of the Match:</b> <b>{motm}</b>"
        )

    @staticmethod
    def format_ball_result(
        ball: BallEvent,
        match: MatchState,
        recent_runs: Optional[List[int]] = None,
    ) -> str:
        batsman_raw = ball.batsman_username.lstrip("@")
        bowler_raw = ball.bowler_username.lstrip("@")
        batsman = _esc(batsman_raw)
        bowler = _esc(bowler_raw)
        current_inn = match.second_innings if ball.innings_num == 2 else match.first_innings
        if match.is_solo_rotation:
            bat_stat = match.solo_player_stats.get(str(ball.batsman_id), {})
            new_runs = bat_stat.get("runs", ball.current_score)
        else:
            new_runs = current_inn.runs if current_inn else ball.current_score
        prev_runs = max(0, new_runs - ball.runs_scored)

        comm = CommentaryEngine.generate_ball_commentary(
            batsman_username=batsman_raw,
            bowler_username=bowler_raw,
            runs_scored=ball.runs_scored,
            is_wicket=ball.is_wicket,
            prev_runs=prev_runs,
            new_runs=new_runs,
            ball_number=ball.ball_number,
            recent_runs=recent_runs,
        )

        # Keep bowler's bowled number secret and omit running totals from ball commentary
        if ball.is_wicket:
            header = f"💥 <b>OUT!</b> <b>{batsman}</b> [{ball.batsman_number}] — dismissed by <b>{bowler}</b>"
        elif ball.runs_scored == 0:
            header = f"⚪ <b>{batsman}</b> [0] — <b>Dot ball</b>"
        elif ball.runs_scored == 6:
            header = f"🚀 <b>SIX!</b> <b>{batsman}</b> [6]"
        elif ball.runs_scored == 4:
            header = f"🔥 <b>FOUR!</b> <b>{batsman}</b> [4]"
        else:
            run_word = "run" if ball.runs_scored == 1 else "runs"
            header = f"🏏 <b>{batsman}</b> [{ball.batsman_number}] — <b>+{ball.runs_scored} {run_word}</b>"

        text = f"{header}\n<i>{comm['commentary']}</i>"
        if comm.get("achievement"):
            text += f"\n🏅 <b>{comm['achievement']}</b>"

        return text
