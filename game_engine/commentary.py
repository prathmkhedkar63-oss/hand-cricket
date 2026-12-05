import html
import random
from typing import Dict, List, Optional


class CommentaryEngine:
    """
    Dynamic Cricket Commentary Engine producing crisp, natural 2-line broadcast
    commentary for deliveries (0-6, wickets) plus milestone shoutouts.
    """

    # Note: Keep shot descriptions free of unrelated digits (0-6) and capitalized "Ov"
    # so random selections never accidentally reveal hidden bowler numbers or look like overs.
    WORD_SETS: Dict[str, Dict[str, List[str]]] = {
        "0": {
            "openers": [
                "Tight channel outside off from {bowler} — {batsman} shoulders arms cleanly.",
                "{bowler} nails the yorker length and {batsman} digs it out in time.",
                "{batsman} beaten on the outside edge by sharp seam movement from {bowler}.",
                "Crisp forward defense from {batsman}, tapped straight back to {bowler}.",
                "{bowler} cramps {batsman} for room with a heavy back-of-a-length ball.",
            ],
            "closers": [
                "Clean dot ball — quiet pressure builds.",
                "No gap found at all.",
                "Sharp control from {bowler}.",
                "Nothing given away there.",
            ],
        },
        "1": {
            "openers": [
                "{batsman} glides {bowler} softly behind square with deft wrists.",
                "Worked neatly off the hips by {batsman} into the leg-side pocket.",
                "Alert push past mid-on from {batsman} and they glide through immediately.",
                "{batsman} drops it softly in front of cover to beat {bowler}'s ring.",
                "{batsman} steers {bowler} calmly down toward third man for a single.",
            ],
            "closers": [
                "Smart rotation keeps things moving.",
                "Easy single picked up.",
                "Crisp calling between the wickets.",
                "Strike rotated effortlessly.",
            ],
        },
        "2": {
            "openers": [
                "Punched cleanly through extra cover by {batsman} — plenty of open grass.",
                "{batsman} flicks {bowler} past square leg and turns hard for the second.",
                "Steered finely past backward point as {batsman} sprints back smoothly.",
                "{batsman} whips {bowler} through wide mid-wicket, stopping just inside the rope.",
                "{batsman} threads the gap between cover and point with sweet timing.",
            ],
            "closers": [
                "Two well-judged runs on the board.",
                "Rapid legs turn one into two.",
                "Clean placement and sharp running.",
                "Collected a tidy pair.",
            ],
        },
        "3": {
            "openers": [
                "{batsman} drives {bowler} airily past mid-off — deep cover gives full chase!",
                "Sliced high over backward point by {batsman}, dying before the cushion.",
                "{batsman} times it sweetly down toward long-on, forcing a lung-busting relay.",
                "Lofted smoothly into the deep pocket — {batsman} pushes for the third immediately.",
                "{batsman} clips {bowler} past mid-wicket as fielders scramble from the boundary.",
            ],
            "closers": [
                "Three hard-earned runs thanks to a diving save on the rope.",
                "Outstanding hustle brings three!",
                "Exhausting sprint rewarded with three.",
                "Fielder slides just in time to cut off four.",
            ],
        },
        "4": {
            "openers": [
                "{batsman} leans into a textbook cover drive off {bowler} — pure velvet!",
                "Short from {bowler} and hammered fiercely in front of square by {batsman}!",
                "{batsman} frees his arms and slashes {bowler} square past point.",
                "{batsman} flicks {bowler} effortlessly off the toes into open grass.",
                "{batsman} punches cleanly past mid-off before anyone can even twitch.",
            ],
            "closers": [
                "Races across the turf for four!",
                "One bounce into the fence — four runs!",
                "Bullets to the rope without lifting a finger.",
                "Pierced the ring cleanly for four.",
            ],
        },
        "5": {
            "openers": [
                "{batsman} dashes through on a misfield as a wild relay misses the stumps!",
                "Chaos off {bowler} — three run, plus an overthrow off {batsman}'s push!",
                "{batsman} sprints across while the throw sails past the keeper to the cushion.",
                "{batsman} sneaks extra bonus runs after a fumble off {bowler}'s delivery.",
            ],
            "closers": [
                "Five precious bonus runs!",
                "Costly overthrow gifts five.",
                "Huge pressure swings onto {bowler}!",
            ],
        },
        "6": {
            "openers": [
                "{batsman} launches {bowler} cleanly over long-on — miles into the night sky!",
                "In the arc and dispatched! {batsman} smokes {bowler} straight down the ground.",
                "{batsman} steps out, meets {bowler} on the full, and deposits it into the top tier!",
                "Whipped off the front pad by {batsman} — effortless six over deep square!",
                "{batsman} clears his front leg and clobbers {bowler} out of the arena!",
            ],
            "closers": [
                "Fetch that from row ten — huge six!",
                "Clean off the screws for a maximum!",
                "Flat, fierce, and sailing way past the ropes!",
                "Absolute fireworks off the sweet spot!",
            ],
        },
        "wicket": {
            "openers": [
                "TIMBER! {bowler} sneaks through the gate and rattles {batsman}'s stumps!",
                "Cleaned up! {bowler} changes pace brilliantly and {batsman} swings right past it.",
                "Dragged on! {batsman} goes for the big heave and {bowler} wins the battle.",
                "Corker from {bowler} — crashes straight into the base of {batsman}'s off stump!",
                "{batsman} walks straight into {bowler}'s trap with a sharp breakthrough!",
            ],
            "closers": [
                "Massive strike — {batsman} has to walk back!",
                "Stumps shattered! Huge moment from {bowler}.",
                "Deadly accuracy turns the contest around!",
                "Breakthrough right when {bowler} needed it!",
            ],
        },
    }

    MILESTONE_SETS: Dict[str, Dict[str, List[str]]] = {
        "50": {
            "openers": ["HALF-CENTURY! {batsman} raises the bat after a stellar knock."],
            "closers": ["50 runs in commanding style!"],
        },
        "fastest_50": {
            "openers": ["LIGHTNING HALF-CENTURY! {batsman} storms to 50 in just {balls} balls."],
            "closers": ["Unstoppable striking — bowlers have nowhere to hide!"],
        },
        "100": {
            "openers": ["CENTURY! Take a bow, {batsman} — a magnificent 100 runs."],
            "closers": ["Absolute masterclass innings!"],
        },
        "fastest_100": {
            "openers": ["SUPERSONIC CENTURY! {batsman} blasts 100 in just {balls} balls."],
            "closers": ["Record-pace destruction!"],
        },
        "golden_duck": {
            "openers": ["GOLDEN DUCK! {batsman} departs first ball for 0."],
            "closers": ["{bowler} strikes immediately!"],
        },
        "duck": {
            "openers": ["OUT FOR A DUCK! {batsman} heads back without scoring."],
            "closers": ["{bowler} wins the battle early."],
        },
        "hat_trick_sixes": {
            "openers": ["HAT-TRICK OF SIXES! THREE IN A ROW! {batsman} blasts 6, 6, 6!"],
            "closers": ["Pure carnage off the bat!"],
        },
        "quickfire_30": {
            "openers": ["QUICKFIRE 30! {batsman} storms past 30 in {balls} balls."],
            "closers": ["Momentum flips completely!"],
        },
    }

    @classmethod
    def _build_sentence(cls, word_set: Dict[str, List[str]], **kwargs) -> str:
        opener = random.choice(word_set["openers"]).format(**kwargs)
        closer = random.choice(word_set["closers"]).format(**kwargs)
        return f"{opener}\n{closer}"

    @classmethod
    def generate_ball_commentary(
        cls,
        batsman_username: str,
        bowler_username: str,
        runs_scored: int,
        is_wicket: bool,
        prev_runs: int,
        new_runs: int,
        ball_number: int,
        recent_runs: Optional[List[int]] = None,
    ) -> Dict[str, Optional[str]]:
        """Generates crisp 2-line randomized ball commentary (zero @ pings) plus milestone callouts."""
        batsman = f"<b>{html.escape(batsman_username.lstrip('@'), quote=False)}</b>"
        bowler = f"<b>{html.escape(bowler_username.lstrip('@'), quote=False)}</b>"
        ctx = {"batsman": batsman, "bowler": bowler, "balls": ball_number}

        key = "wicket" if is_wicket else str(runs_scored)
        word_set = cls.WORD_SETS.get(key, cls.WORD_SETS["0"])
        commentary = cls._build_sentence(word_set, **ctx)

        achievements: List[str] = []
        if is_wicket:
            if new_runs == 0 and ball_number == 1:
                achievements.append(cls._build_sentence(cls.MILESTONE_SETS["golden_duck"], **ctx))
            elif new_runs == 0:
                achievements.append(cls._build_sentence(cls.MILESTONE_SETS["duck"], **ctx))
        else:
            if prev_runs < 100 <= new_runs:
                m_key = "fastest_100" if ball_number <= 25 else "100"
                achievements.append(cls._build_sentence(cls.MILESTONE_SETS[m_key], **ctx))
            elif prev_runs < 50 <= new_runs:
                m_key = "fastest_50" if ball_number <= 15 else "50"
                achievements.append(cls._build_sentence(cls.MILESTONE_SETS[m_key], **ctx))
            elif prev_runs < 30 <= new_runs and ball_number <= 8:
                achievements.append(cls._build_sentence(cls.MILESTONE_SETS["quickfire_30"], **ctx))

            if recent_runs and len(recent_runs) >= 3 and recent_runs[-3:] == [6, 6, 6]:
                achievements.append(cls._build_sentence(cls.MILESTONE_SETS["hat_trick_sixes"], **ctx))

        return {
            "commentary": commentary,
            "achievement": "\n".join(achievements) if achievements else None,
        }
