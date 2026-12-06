import math
import random
from typing import List, Dict, Optional

class BotPsychologyEngine:
    """
    Pure-Python Human-Psychology Hand Cricket Engine (zero external AI APIs, zero cheating).
    Combines Markov transition frequencies, cycle/step detection, anti-spam pattern locking,
    and expected-value risk optimization over revealed history and match context.
    """

    BOT_USER_ID: int = -999999
    BOT_USERNAME: str = "HandCricketAI"

    @staticmethod
    def profile_player(history: List[int]) -> Dict[str, float]:
        """
        Profiles the human player's live tendencies:
        - repeat_rate: Double-Tapper (>0.25) vs Switcher (<0.15)
        - greed_index: fraction of {4, 5, 6} moves
        - entropy_ratio: unique moves / window size (Level-1 vs Level-2 indicator)
        """
        if not history:
            return {"repeat_rate": 0.15, "greed_index": 0.45, "entropy_ratio": 0.5}

        repeats = sum(1 for i in range(1, len(history)) if history[i] == history[i - 1])
        repeat_rate = repeats / max(1, len(history) - 1) if len(history) > 1 else 0.15
        greed_index = sum(1 for x in history if x >= 4) / len(history)
        entropy_ratio = len(set(history[-6:])) / min(6, len(history))
        return {
            "repeat_rate": repeat_rate,
            "greed_index": greed_index,
            "entropy_ratio": entropy_ratio
        }

    @classmethod
    def _predict_human_distribution(
        cls,
        history: List[int],
        candidates: List[int],
        persona: Dict[str, float],
    ) -> Dict[int, float]:
        """
        Estimates relative likelihood of each legal number the human will play next
        using recency-weighted frequency, 1st-order Markov transitions, repeat streaks,
        and cycle/ladder detection.
        """
        scores: Dict[int, float] = {n: 0.75 for n in candidates}
        if not history:
            return scores

        recent = history[-16:]
        last = recent[-1]
        cand_set = set(candidates)

        # 1. Consecutive tail repeat streak (heavily punishes bot-PM macro/same-digit spam)
        streak = 1
        for val in reversed(recent[:-1]):
            if val == last:
                streak += 1
            else:
                break
        if last in scores:
            if streak >= 4:
                scores[last] += 18.0
            elif streak == 3:
                scores[last] += 7.5
            elif streak == 2:
                scores[last] += 2.6 if persona["repeat_rate"] >= 0.2 else 1.4
            elif persona["repeat_rate"] > 0.25:
                scores[last] += 1.4
            elif len(recent) >= 2:
                scores[last] *= 0.55

        # 2. Alternating A-B-A-B cycle & arithmetic +/-1 ladder detection
        if len(recent) >= 4 and recent[-1] == recent[-3] and recent[-2] == recent[-4] and recent[-1] != recent[-2]:
            nxt = recent[-2]
            if nxt in scores:
                scores[nxt] += 3.2
        if len(recent) >= 3:
            d1 = recent[-1] - recent[-2]
            d2 = recent[-2] - recent[-3]
            if d1 in (-1, 1) and d1 == d2:
                ladder_nxt = recent[-1] + d1
                if ladder_nxt in scores:
                    scores[ladder_nxt] += 2.2

        # 3. Exponentially decayed recency frequency + dominance check (e.g. >=70% 6s)
        tail6 = recent[-6:]
        for age, val in enumerate(reversed(recent)):
            if val in scores:
                scores[val] += 0.9 * (0.82 ** age)
        if len(tail6) >= 4:
            dom = max(set(tail6), key=tail6.count)
            dom_ratio = tail6.count(dom) / len(tail6)
            if dom in scores and dom_ratio >= 0.66:
                scores[dom] += 3.5 * dom_ratio

        # 4. 1st-order Markov transition match on full observed match history
        trans_counts: Dict[int, float] = {}
        for idx in range(len(history) - 1):
            if history[idx] == last:
                nxt = history[idx + 1]
                if nxt in cand_set:
                    age_steps = (len(history) - 2) - idx
                    trans_counts[nxt] = trans_counts.get(nxt, 0.0) + (0.86 ** age_steps)
        for nxt, w in trans_counts.items():
            scores[nxt] += w * 1.6

        # 5. Level-2 reverse psychology when human actively cycles through unique digits
        if len(tail6) >= 4 and persona["entropy_ratio"] >= 0.72:
            last_two = set(recent[-2:])
            for n in candidates:
                if n not in last_two:
                    scores[n] += 1.1

        return scores

    @classmethod
    def choose_bowling_number(
        cls,
        human_bat_history: List[int],
        human_runs: int = 0,
        balls_played: int = 0,
        innings_num: int = 1,
        target: Optional[int] = None,
        max_balls: int = 36,
        min_num: int = 0,
        max_num: int = 6
    ) -> int:
        """
        Chooses a fair, non-cheating bowling delivery by predicting what the human batsman is
        most likely to type next from observed history and match pressure.
        """
        candidates = list(range(min_num, max_num + 1))
        recent = human_bat_history[-16:]
        persona = cls.profile_player(human_bat_history[-10:])
        weights = cls._predict_human_distribution(human_bat_history, candidates, persona)

        # 1. Opening-ball caution: first deliveries lean toward safe 2/3/4 vs risky 0/1/6
        if balls_played == 0:
            for n in (2, 3, 4):
                if n in weights:
                    weights[n] += 1.4
            if 6 in weights:
                weights[6] *= 0.65

        # 2. Boundary rebound after low-scoring dot/single squeeze
        if len(recent) >= 2 and all(x <= 1 for x in recent[-2:]):
            for n in (4, 5, 6):
                if n in weights:
                    weights[n] += 1.55

        # 3. Nervous 40s / 90s milestone pressure -> batters tighten to 1, 2, 3
        if (44 <= human_runs <= 49) or (94 <= human_runs <= 99):
            for n in (1, 2, 3):
                if n in weights:
                    weights[n] += 1.9

        # 4. Chase / Death-over tactical read in 2nd innings
        if innings_num == 2 and target is not None:
            needed = max(0, target - human_runs)
            balls_left = max(1, max_balls - balls_played) if max_balls > 0 else 12
            rrr = (needed / balls_left) * 6
            if 1 <= needed <= max_num and needed in weights and (balls_left <= 3 or needed <= 3):
                weights[needed] += 1.8  # Guard exact winning/tying shot
            if needed <= 3:
                for n in (1, 2, 3):
                    if n in weights:
                        weights[n] += 1.6
            elif rrr > 4.5 or balls_left <= 2:
                for n in (5, 6):
                    if n in weights:
                        weights[n] += 2.2

        # Sharp yet organic sampling (fair variance while decisively punishing repeats)
        avg = sum(weights.values()) / max(1, len(weights))
        sharp = [max(0.08, (w / max(0.5, avg)) ** 1.25) for w in (weights[n] for n in candidates)]
        return random.choices(candidates, weights=sharp, k=1)[0]

    @classmethod
    def choose_batting_number(
        cls,
        human_bowl_history: List[int],
        bot_runs: int = 0,
        balls_played: int = 0,
        innings_num: int = 1,
        target: Optional[int] = None,
        max_balls: int = 36,
        last_bot_shot: Optional[int] = None,
        min_num: int = 0,
        max_num: int = 6
    ) -> int:
        """
        Chooses a fair batting shot using Expected-Value vs trap-risk scoring
        strictly over past revealed human bowls and match situation (never peeking).
        """
        candidates = list(range(min_num, max_num + 1))
        persona = cls.profile_player(human_bowl_history[-10:])
        raw_trap = cls._predict_human_distribution(human_bowl_history, candidates, persona)

        # Tilt adjustment: after getting hit for 4/6, humans often revenge-bowl that same number
        if last_bot_shot in (4, 6) and last_bot_shot in raw_trap:
            raw_trap[last_bot_shot] += 1.6

        total_trap = sum(raw_trap.values()) or 1.0
        trap_prob: Dict[int, float] = {n: raw_trap[n] / total_trap for n in candidates}

        # Determine tactical aggression & risk aversion from match context
        aggression = 1.0
        risk_penalty = 5.2
        win_shot: Optional[int] = None
        if innings_num == 2 and target is not None:
            needed = max(0, target - bot_runs)
            balls_left = max(1, max_balls - balls_played) if max_balls > 0 else 12
            rrr = (needed / balls_left) * 6.0
            if 1 <= needed <= max_num:
                win_shot = needed
            if needed <= 4 and balls_left >= 3:
                aggression = 0.65
                risk_penalty = 6.5
            elif rrr > 5.0 or balls_left <= 2:
                aggression = 1.45
                risk_penalty = 3.6
        elif max_balls > 0 and (max_balls - balls_played) <= 3:
            aggression = 1.35
            risk_penalty = 4.0

        # Score each legal number by expected survival-adjusted runs minus trap risk
        scores: List[float] = []
        for n in candidates:
            p_out = trap_prob[n]
            survival = 1.0 - p_out
            run_ev = (0.35 + n * aggression) * survival
            ev = run_ev - (p_out * risk_penalty)
            if win_shot is not None and n == win_shot and p_out < 0.28:
                ev += 1.4
            scores.append(ev)

        max_ev = max(scores)
        temp = 1.15 if aggression >= 1.3 else 0.95
        probs = [max(0.05, math.exp((ev - max_ev) / temp)) for ev in scores]
        return random.choices(candidates, weights=probs, k=1)[0]
