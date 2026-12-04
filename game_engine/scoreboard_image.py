import io
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont

from game_engine.models import InningsState, MatchState


@lru_cache(maxsize=12)
def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    """Load a crisp TrueType font if available, falling back safely to Pillow default."""
    candidates = (
        ["arialbd.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold
        else ["arial.ttf", "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _draw_text(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[int, int],
    text: str,
    font: ImageFont.ImageFont,
    fill: Tuple[int, int, int],
    anchor: Optional[str] = None
):
    """Draw text with safe alignment that works on both TrueType and bitmap fonts."""
    x, y = xy
    if anchor in ("ra", "mm"):
        try:
            bbox = draw.textbbox((0, 0), text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        except Exception:
            tw, th = len(text) * 6, 12
        if anchor == "ra":
            x = x - tw
        elif anchor == "mm":
            x = x - tw // 2
            y = y - th // 2
    draw.text((x, y), text, font=font, fill=fill)


def _format_overs(balls: int) -> str:
    return f"{balls // 6}.{balls % 6}"


def _clean_name(name: str, limit: int = 16) -> str:
    clean = (name or "Player").lstrip("@")
    return clean[:limit] + ("…" if len(clean) > limit else "")


def _to_jpeg_bytes(img: Image.Image, quality: int = 80) -> bytes:
    """Encode image to compact JPEG bytes purely in memory and close buffers immediately."""
    rgb = img.convert("RGB")
    try:
        with io.BytesIO() as buf:
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()
    finally:
        rgb.close()
        img.close()


def _draw_avatar_circle(
    base_img: Image.Image,
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    radius: int,
    name: str,
    avatar_bytes: Optional[bytes] = None,
    ring_color: Tuple[int, int, int] = (235, 168, 28),
):
    """Draws a circular avatar (Telegram photo if available, else crisp monogram circle)."""
    draw.ellipse(
        [cx - radius - 3, cy - radius - 3, cx + radius + 3, cy + radius + 3],
        fill=ring_color,
    )
    if avatar_bytes:
        try:
            d = radius * 2
            with Image.open(io.BytesIO(avatar_bytes)) as src:
                av = src.convert("RGB").resize((d, d), Image.Resampling.LANCZOS)
                mask = Image.new("L", (d, d), 0)
                try:
                    ImageDraw.Draw(mask).ellipse([0, 0, d - 1, d - 1], fill=255)
                    base_img.paste(av, (cx - radius, cy - radius), mask)
                    return
                finally:
                    mask.close()
                    av.close()
        except Exception:
            pass

    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=(28, 46, 86))
    initial = (_clean_name(name, 2)[:1] or "P").upper()
    font = _load_font(max(16, int(radius * 0.95)), bold=True)
    _draw_text(draw, (cx, cy), initial, font=font, fill=(255, 225, 120), anchor="mm")


def _innings_over_points(inn: Optional[InningsState]) -> Tuple[List[int], List[int]]:
    """Returns (cumulative_runs_per_over, over_indices_with_wicket) from recent_balls."""
    if not inn or not inn.recent_balls:
        return [], []
    cum = [0]
    wkts: List[int] = []
    running = 0
    for idx, tok in enumerate(inn.recent_balls):
        s = str(tok).upper()
        if s == "W":
            wkts.append((idx // 6) + 1)
        elif s.isdigit():
            running += int(s)
        if (idx + 1) % 6 == 0 or idx == len(inn.recent_balls) - 1:
            cum.append(running)
    return cum, wkts


def _draw_worm_chart(
    draw: ImageDraw.ImageDraw,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    inn1: Optional[InningsState],
    inn2: Optional[InningsState],
    label1: str = "INN 1",
    label2: str = "INN 2",
):
    """Draws a crisp mini over-by-over cumulative run worm chart with wicket dots."""
    draw.rounded_rectangle([x1, y1, x2, y2], radius=10, fill=(14, 22, 44), outline=(44, 66, 108), width=1)
    f_sm = _load_font(13, bold=True)
    draw.text((x1 + 12, y1 + 6), f"WORM CHART • {label1[:10]} (Gold) vs {label2[:10]} (Green)", font=f_sm, fill=(185, 202, 230))

    p1, w1 = _innings_over_points(inn1)
    p2, w2 = _innings_over_points(inn2)
    max_overs = max(len(p1) - 1, len(p2) - 1, 1)
    max_runs = max(max(p1 or [0]), max(p2 or [0]), 10)

    gx1, gy1, gx2, gy2 = x1 + 24, y1 + 28, x2 - 20, y2 - 14
    gw = max(1, gx2 - gx1)
    gh = max(1, gy2 - gy1)
    draw.line([(gx1, gy2), (gx2, gy2)], fill=(65, 85, 125), width=1)

    for pts, wk_overs, col in ((p1, w1, (235, 175, 40)), (p2, w2, (52, 205, 130))):
        if len(pts) < 2:
            continue
        coords = [
            (gx1 + int((i / max_overs) * gw), gy2 - int((val / max_runs) * gh))
            for i, val in enumerate(pts)
        ]
        draw.line(coords, fill=col, width=3)
        for cx, cy in coords[1:]:
            draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=col)
        for wo in wk_overs:
            if wo < len(coords):
                wx, wy = coords[wo]
                draw.ellipse([wx - 5, wy - 5, wx + 5, wy + 5], fill=(220, 50, 65), outline=(255, 255, 255), width=1)


@lru_cache(maxsize=1)
def _base_gradient_strip() -> Image.Image:
    strip = Image.new("RGB", (1, 64), (11, 16, 32))
    for y in range(64):
        t = y / 63.0
        strip.putpixel((0, y), (int(10 + 12 * t), int(16 + 18 * t), int(34 + 30 * t)))
    return strip


def _draw_gradient_bg(width: int, height: int) -> Image.Image:
    return _base_gradient_strip().resize((width, height), Image.Resampling.BILINEAR)


def _pill_color(token: str) -> Tuple[Tuple[int, int, int], Tuple[int, int, int]]:
    t = str(token).upper()
    if t == "W":
        return (200, 42, 58), (255, 255, 255)
    if t == "6":
        return (235, 168, 28), (15, 20, 35)
    if t == "4":
        return (34, 175, 96), (255, 255, 255)
    if t == "0":
        return (62, 74, 98), (220, 228, 240)
    return (44, 110, 210), (255, 255, 255)


def _over_highlight(innings: InningsState, match: Optional[MatchState] = None) -> Tuple[str, str]:
    if match and match.is_solo_rotation:
        last_over = match.solo_over_recent_balls[-6:]
    else:
        last_over = innings.recent_balls[-6:]
    over_runs = 0
    over_wickets = 0
    sixes = 0
    fours = 0
    for b in last_over:
        t = str(b).upper()
        if t == "W":
            over_wickets += 1
        elif t.isdigit():
            val = int(t)
            over_runs += val
            if val == 6:
                sixes += 1
            elif val == 4:
                fours += 1

    bat = _clean_name(innings.batsman_username)
    bowl = _clean_name(innings.bowler_username)
    if over_wickets > 0 or over_runs <= 6:
        title = "🎯 TIGHT OVER" if over_wickets == 0 else "💥 WICKET OVER"
        detail = f"{bowl} conceded {over_runs} run(s)" + (f" & took {over_wickets}W!" if over_wickets else "!")
    elif over_runs >= 18:
        title = "🔥 EXPLOSIVE OVER"
        detail = f"{bat} smashed {over_runs} runs ({sixes}x6, {fours}x4)!"
    else:
        title = "⚡ OVER HIGHLIGHT"
        detail = f"{bat} scored {over_runs} runs in the over"
    return title, detail


def _compute_best_performance(match: MatchState) -> Tuple[str, str]:
    """Pick top performer across innings/solo roster using runs, boundaries, and bowling impact."""
    candidates: List[Tuple[float, str, str]] = []
    if match.is_solo_rotation and match.solo_player_stats:
        for st in match.solo_player_stats.values():
            name = _clean_name(st.get("username", "Player"), 18)
            runs = st.get("runs", 0)
            balls = st.get("balls", 0)
            fours = st.get("fours", 0)
            sixes = st.get("sixes", 0)
            sr = (runs / balls * 100.0) if balls > 0 else 0.0
            bat_score = runs * 1.5 + sixes * 4 + fours * 2 + (sr / 25.0 if balls >= 3 else 0.0)
            if match.winner_id and st.get("user_id") == match.winner_id:
                bat_score += 8.0
            candidates.append((bat_score, "🏏 BATTING MVP", f"{name} — {runs} ({balls}b) • {fours}x4, {sixes}x6 • SR {sr:.1f}"))

            bb = st.get("balls_bowled", 0)
            if bb > 0:
                rc = st.get("runs_conceded", 0)
                wk = st.get("wickets_taken", 0)
                econ = rc / (bb / 6.0)
                bowl_score = wk * 24.0 + max(0.0, 12.0 - econ) * 1.5
                candidates.append((bowl_score, "🎯 BOWLING MVP", f"{name} — {wk}/{rc} ({_format_overs(bb)} ov) • Econ {econ:.1f}"))
    else:
        for inn in (match.first_innings, match.second_innings):
            if not inn:
                continue
            bat_name = _clean_name(inn.batsman_username, 18)
            bowl_name = _clean_name(inn.bowler_username, 18)
            sr = (inn.runs / inn.balls * 100.0) if inn.balls > 0 else 0.0
            bat_score = inn.runs * 1.5 + inn.sixes * 4 + inn.fours * 2 + (sr / 25.0 if inn.balls >= 3 else 0.0)
            if match.winner_id and inn.batsman_id == match.winner_id:
                bat_score += 8.0
            bat_line = f"{bat_name} — {inn.runs} ({inn.balls}b) • {inn.fours}x4, {inn.sixes}x6 • SR {sr:.1f}"
            candidates.append((bat_score, "🏏 BATTING MVP", bat_line))

            econ = (inn.runs / (inn.balls / 6.0)) if inn.balls > 0 else 0.0
            bowl_score = inn.wickets * 24.0 + max(0.0, 12.0 - econ) * 1.5
            if match.winner_id and inn.bowler_id == match.winner_id:
                bowl_score += 8.0
            bowl_line = f"{bowl_name} — {inn.wickets}/{inn.runs} ({_format_overs(inn.balls)} ov) • Econ {econ:.1f}"
            candidates.append((bowl_score, "🎯 BOWLING MVP", bowl_line))

    if not candidates:
        return "⭐ BEST PERFORMANCE", "Great contest!"
    candidates.sort(key=lambda x: x[0], reverse=True)
    _, badge, line = candidates[0]
    return f"⭐ BEST PERFORMANCE ({badge.split(' ', 1)[1]})", line


class ScoreboardImageGenerator:
    """Renders lightweight in-memory JPEG scoreboards for Over End and Match End."""

    @staticmethod
    def render_over_card(
        match: MatchState,
        innings: InningsState,
        title_override: Optional[str] = None,
        avatars: Optional[Dict[int, Optional[bytes]]] = None,
    ) -> bytes:
        avatars = avatars or {}
        W, H = 800, 410
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)

        f_brand = _load_font(18, bold=True)
        f_title = _load_font(25, bold=True)
        f_score = _load_font(44, bold=True)
        f_sub = _load_font(19, bold=False)
        f_bold = _load_font(19, bold=True)
        f_small = _load_font(15, bold=False)

        over_num = max(1, match.solo_completed_overs if match.is_solo_rotation else (innings.balls // 6))
        # Header bar
        draw.rectangle([0, 0, W, 56], fill=(20, 32, 62))
        draw.rectangle([0, 54, W, 57], fill=(235, 168, 28))
        draw.text((28, 17), "JPL CRICKET BOT", font=f_brand, fill=(235, 168, 28))
        inn_team = match.team1_name if innings.innings_num == 1 else match.team2_name
        inn_label = f"{inn_team.upper()} • INN {innings.innings_num}" if inn_team else f"INN {innings.innings_num}"
        default_hdr = f"END OF OVER {over_num} • SOLO" if match.is_solo_rotation else f"END OF OVER {over_num} • {inn_label}"
        header_right = title_override or default_hdr
        _draw_text(draw, (W - 28, 17), header_right, font=f_brand, fill=(220, 230, 245), anchor="ra")

        # Main score card with batter mini-avatar
        draw.rounded_rectangle([24, 72, W - 24, 206], radius=14, fill=(22, 34, 64), outline=(54, 78, 128), width=2)
        bat_name = _clean_name(innings.batsman_username, 17)
        bowl_name = _clean_name(innings.bowler_username, 17)
        _draw_avatar_circle(img, draw, 62, 114, 24, bat_name, avatars.get(innings.batsman_id))
        draw.text((98, 86), f"BAT: {bat_name}", font=f_title, fill=(255, 255, 255))
        draw.text((98, 120), f"BOWL: {bowl_name}", font=f_sub, fill=(170, 188, 218))

        score_str = f"{innings.runs} ({innings.balls}b)" if match.is_solo_rotation else f"{innings.runs}/{innings.wickets}"
        overs_str = f"({match.solo_completed_overs}.{match.solo_over_balls} Ov)" if match.is_solo_rotation else f"({_format_overs(innings.balls)} Ov)"
        crr = (innings.runs / (innings.balls / 6.0)) if innings.balls > 0 else 0.0
        _draw_text(draw, (W - 44, 82), score_str, font=f_score, fill=(255, 215, 70), anchor="ra")
        _draw_text(draw, (W - 44, 136), f"{overs_str}  •  CRR {crr:.2f}", font=f_sub, fill=(195, 212, 238), anchor="ra")

        # Color-coded Chase Progress Bar (2nd innings) or Boundary/Proj Ticker
        if innings.innings_num == 2 and innings.target:
            need = max(0, innings.target - innings.runs)
            rem = max(0, match.max_balls - innings.balls) if match.max_balls > 0 else 0
            rrr = (need / (rem / 6.0)) if rem > 0 else 0.0
            bar_col = (48, 198, 120) if rrr <= max(crr, 6.0) else ((235, 168, 28) if rrr <= 14.0 else (220, 56, 72))
            pct = min(1.0, innings.runs / max(1, innings.target))
            draw.rounded_rectangle([42, 162, 340, 174], radius=6, fill=(12, 20, 38))
            fill_w = max(8, int(298 * pct))
            draw.rounded_rectangle([42, 162, 42 + fill_w, 174], radius=6, fill=bar_col)
            chase_txt = f"Need {need} off {rem}b (RRR {rrr:.2f})" if match.max_balls > 0 else f"Target {innings.target} • Need {need}"
            draw.text((356, 159), chase_txt, font=f_small, fill=bar_col)
        else:
            proj = int(round(crr * (match.max_balls / 6.0))) if match.max_balls > 0 else 0
            proj_txt = f"  •  PROJ {proj}" if proj > 0 else ""
            draw.text((44, 162), f"Boundaries: {innings.fours}x4  •  {innings.sixes}x6{proj_txt}", font=f_small, fill=(160, 185, 220))

        # This over balls strip
        draw.text((28, 222), "THIS OVER:", font=f_bold, fill=(200, 215, 240))
        last_balls = (match.solo_over_recent_balls if match.is_solo_rotation else innings.recent_balls)[-6:]
        start_x = 165
        for idx, token in enumerate(last_balls):
            cx = start_x + idx * 54
            cy = 232
            bg, fg = _pill_color(token)
            draw.ellipse([cx - 20, cy - 20, cx + 20, cy + 20], fill=bg)
            _draw_text(draw, (cx, cy), str(token).upper(), font=f_bold, fill=fg, anchor="mm")

        # Best performance / Over highlight box
        hl_title, hl_detail = _over_highlight(innings, match)
        draw.rounded_rectangle([24, 278, W - 24, 370], radius=12, fill=(18, 46, 56), outline=(52, 168, 128), width=2)
        draw.text((44, 294), hl_title, font=f_bold, fill=(110, 240, 180))
        draw.text((44, 326), hl_detail, font=f_sub, fill=(240, 248, 255))

        # Bottom ticker
        draw.text((28, 382), f"LIVE BROADCAST  •  4s: {innings.fours}  •  6s: {innings.sixes}  •  CRR: {crr:.2f}", font=f_small, fill=(140, 162, 198))
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_match_card(match: MatchState, avatars: Optional[Dict[int, Optional[bytes]]] = None) -> bytes:
        avatars = avatars or {}
        is_multi_solo = bool(match.is_solo_rotation and len(match.solo_player_stats) > 2)
        has_worm = bool(not match.is_solo_rotation and match.first_innings and len(match.first_innings.recent_balls) > 0)
        W = 800
        H = 540 if (is_multi_solo or has_worm) else 460
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)

        f_brand = _load_font(18, bold=True)
        f_title = _load_font(22, bold=True)
        f_score = _load_font(36, bold=True)
        f_sub = _load_font(17, bold=False)
        f_bold = _load_font(18, bold=True)
        f_small = _load_font(15, bold=False)

        # Header
        draw.rectangle([0, 0, W, 56], fill=(20, 32, 62))
        draw.rectangle([0, 54, W, 57], fill=(235, 168, 28))
        draw.text((28, 17), "JPL CRICKET BOT", font=f_brand, fill=(235, 168, 28))
        label = "SUPER OVER SCORECARD" if match.is_super_over else f"FINAL SCORECARD • {match.round_name.upper()}"
        _draw_text(draw, (W - 28, 17), label[:36], font=f_brand, fill=(220, 230, 245), anchor="ra")

        y_cursor = 76
        if is_multi_solo:
            ranked = sorted(
                match.solo_player_stats.values(),
                key=lambda p: (-p["runs"], p["balls"], p["order"])
            )[:4]
            row_h = 44
            box_h = 40 + len(ranked) * row_h
            draw.rounded_rectangle([24, y_cursor, W - 24, y_cursor + box_h], radius=14, fill=(22, 34, 64), outline=(54, 78, 128), width=2)
            draw.text((42, y_cursor + 12), "SOLO ARENA • TOP STANDINGS", font=f_small, fill=(235, 168, 28))
            _draw_text(draw, (W - 42, y_cursor + 12), "RUNS (BALLS)  •  SR  •  BOWL", font=f_small, fill=(165, 185, 215), anchor="ra")
            medals = ["#1", "#2", "#3", "#4"]
            for i, st in enumerate(ranked):
                ry = y_cursor + 38 + i * row_h
                uid = int(st.get("user_id", 0))
                uname = _clean_name(st.get("username", "Player"), 18)
                _draw_avatar_circle(img, draw, 56, ry + 18, 14, uname, avatars.get(uid))
                draw.text((82, ry + 8), f"{medals[i]}  {uname}", font=f_bold, fill=(255, 255, 255) if i == 0 else (220, 230, 245))
                runs, balls = st.get("runs", 0), st.get("balls", 0)
                sr = (runs / balls * 100.0) if balls > 0 else 0.0
                wk = st.get("wickets_taken", 0)
                rc = st.get("runs_conceded", 0)
                _draw_text(draw, (W - 42, ry + 8), f"{runs} ({balls}b)  •  {sr:.0f}  •  {wk}/{rc}", font=f_sub, fill=(255, 215, 70) if i == 0 else (195, 212, 238), anchor="ra")
            y_cursor += box_h + 16
        elif match.is_solo_rotation and match.solo_player_stats:
            ranked = sorted(
                match.solo_player_stats.values(),
                key=lambda p: (-p["runs"], p["balls"], p["order"])
            )
            solo_boxes = [
                (24, y_cursor, 388, y_cursor + 162, "🥇 TOP SCORER", ranked[0] if len(ranked) > 0 else None),
                (412, y_cursor, W - 24, y_cursor + 162, "🥈 RUNNER-UP", ranked[1] if len(ranked) > 1 else None),
            ]
            for x1, y1, x2, y2, tag, st in solo_boxes:
                draw.rounded_rectangle([x1, y1, x2, y2], radius=14, fill=(22, 34, 64), outline=(54, 78, 128), width=2)
                draw.text((x1 + 18, y1 + 14), tag, font=f_small, fill=(235, 168, 28))
                if st:
                    bat = _clean_name(st.get("username", "Player"), 15)
                    uid = int(st.get("user_id", 0))
                    _draw_avatar_circle(img, draw, x2 - 42, y1 + 42, 22, bat, avatars.get(uid))
                    runs, balls = st.get("runs", 0), st.get("balls", 0)
                    sr = (runs / balls * 100.0) if balls > 0 else 0.0
                    draw.text((x1 + 18, y1 + 38), bat, font=f_title, fill=(255, 255, 255))
                    draw.text((x1 + 18, y1 + 74), f"{runs}", font=f_score, fill=(255, 215, 70))
                    draw.text((x1 + 108, y1 + 88), f"({balls} balls)", font=f_sub, fill=(195, 212, 238))
                    draw.text((x1 + 18, y1 + 126), f"4s: {st.get('fours', 0)}  •  6s: {st.get('sixes', 0)}  •  SR: {sr:.1f}", font=f_small, fill=(165, 185, 215))
                else:
                    draw.text((x1 + 18, y1 + 65), "N/A", font=f_sub, fill=(150, 165, 190))
            y_cursor += 178
        else:
            t1_tag = f"{match.team1_name.upper()} • 1ST INN" if match.team1_name else "1ST INNINGS"
            t2_tag = f"{match.team2_name.upper()} • 2ND INN" if match.team2_name else "2ND INNINGS"
            boxes = [
                (24, y_cursor, 388, y_cursor + 162, t1_tag[:26], match.first_innings),
                (412, y_cursor, W - 24, y_cursor + 162, t2_tag[:26], match.second_innings),
            ]
            for x1, y1, x2, y2, tag, inn in boxes:
                is_win_side = bool(inn and match.winner_id and inn.batsman_id == match.winner_id)
                box_outline = (245, 195, 55) if is_win_side else (54, 78, 128)
                draw.rounded_rectangle([x1, y1, x2, y2], radius=14, fill=(22, 34, 64), outline=box_outline, width=3 if is_win_side else 2)
                draw.text((x1 + 18, y1 + 14), f"🏆 {tag}" if is_win_side else tag, font=f_small, fill=(245, 210, 80) if is_win_side else (235, 168, 28))
                if inn:
                    bat = _clean_name(inn.batsman_username, 15)
                    _draw_avatar_circle(img, draw, x2 - 42, y1 + 42, 22, bat, avatars.get(inn.batsman_id))
                    sr = (inn.runs / inn.balls * 100.0) if inn.balls > 0 else 0.0
                    draw.text((x1 + 18, y1 + 38), bat, font=f_title, fill=(255, 255, 255))
                    draw.text((x1 + 18, y1 + 74), f"{inn.runs}/{inn.wickets}", font=f_score, fill=(255, 215, 70))
                    draw.text((x1 + 140, y1 + 88), f"({_format_overs(inn.balls)} Ov)", font=f_sub, fill=(195, 212, 238))
                    draw.text((x1 + 18, y1 + 126), f"4s: {inn.fours}  •  6s: {inn.sixes}  •  SR: {sr:.1f}", font=f_small, fill=(165, 185, 215))
                else:
                    draw.text((x1 + 18, y1 + 65), "Did not bat", font=f_sub, fill=(150, 165, 190))
            y_cursor += 178

        if has_worm:
            _draw_worm_chart(
                draw, 24, y_cursor, W - 24, y_cursor + 90,
                match.first_innings, match.second_innings,
                match.team1_name or (match.first_innings.batsman_username if match.first_innings else "INN 1"),
                match.team2_name or (match.second_innings.batsman_username if match.second_innings else "INN 2"),
            )
            y_cursor += 104

        # Result banner
        draw.rounded_rectangle([24, y_cursor, W - 24, y_cursor + 64], radius=12, fill=(24, 68, 48), outline=(54, 196, 120), width=2)
        result_line = match.result_text or (f"🏆 {_clean_name(match.winner_username)} won!" if match.winner_username else "🤝 Match Tied!")
        _draw_text(draw, (W // 2, y_cursor + 32), result_line[:56], font=f_title, fill=(255, 255, 255), anchor="mm")
        y_cursor += 78

        # Best Performance / MVP box with MOTM circular avatar
        mvp_title, mvp_line = _compute_best_performance(match)
        draw.rounded_rectangle([24, y_cursor, W - 24, y_cursor + 84], radius=12, fill=(38, 30, 62), outline=(235, 168, 28), width=2)
        motm_id = match.motm_id or match.winner_id or 0
        motm_name = match.motm_username or match.winner_username or "MVP"
        _draw_avatar_circle(img, draw, 62, y_cursor + 42, 22, motm_name, avatars.get(motm_id))
        draw.text((98, y_cursor + 12), mvp_title, font=f_bold, fill=(255, 215, 70))
        draw.text((98, y_cursor + 44), mvp_line[:56], font=f_sub, fill=(242, 246, 255))

        return _to_jpeg_bytes(img)

    @staticmethod
    def render_versus_card(match: MatchState, avatars: Optional[Dict[int, Optional[bytes]]] = None) -> bytes:
        """Generates a clean pre-match VS broadcast poster."""
        avatars = avatars or {}
        W, H = 800, 380
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(18, bold=True)
        f_title = _load_font(24, bold=True)
        f_sub = _load_font(17, bold=False)
        f_vs = _load_font(34, bold=True)

        draw.rectangle([0, 0, W, 56], fill=(20, 32, 62))
        draw.rectangle([0, 54, W, 57], fill=(235, 168, 28))
        draw.text((28, 17), "JPL CRICKET BOT", font=f_brand, fill=(235, 168, 28))
        _draw_text(draw, (W - 28, 17), f"MATCHDAY • {match.round_name.upper()}"[:34], font=f_brand, fill=(220, 230, 245), anchor="ra")

        p1 = _clean_name(match.team1_name or match.player1_username, 18)
        p2 = _clean_name(match.team2_name or match.player2_username, 18)
        draw.rounded_rectangle([24, 80, 344, 286], radius=14, fill=(22, 34, 64), outline=(54, 78, 128), width=2)
        draw.rounded_rectangle([456, 80, W - 24, 286], radius=14, fill=(22, 34, 64), outline=(54, 78, 128), width=2)

        _draw_avatar_circle(img, draw, 184, 146, 42, p1, avatars.get(match.player1_id))
        _draw_text(draw, (184, 214), p1, font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (184, 246), f"BAT 1ST: {_clean_name(match.current_batsman_username, 14)}", font=f_sub, fill=(110, 235, 165), anchor="mm")

        _draw_text(draw, (W // 2, 180), "VS", font=f_vs, fill=(235, 168, 28), anchor="mm")

        _draw_avatar_circle(img, draw, 616, 146, 42, p2, avatars.get(match.player2_id))
        _draw_text(draw, (616, 214), p2, font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (616, 246), f"BOWL 1ST: {_clean_name(match.current_bowler_username, 14)}", font=f_sub, fill=(170, 200, 240), anchor="mm")

        overs_lbl = f"{match.max_balls // 6} OVERS" if match.max_balls > 0 else "UNLIMITED"
        draw.rounded_rectangle([24, 304, W - 24, 356], radius=10, fill=(24, 52, 74), outline=(235, 168, 28), width=1)
        _draw_text(draw, (W // 2, 330), f"{overs_lbl}  •  NUMBERS {match.min_number}–{match.max_number}  •  60S TURN TIMER", font=f_brand, fill=(255, 220, 120), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_squads_card(
        tournament_name: str,
        team_a_name: str,
        team_b_name: str,
        team_a: List[dict],
        team_b: List[dict],
        captains: Dict[str, dict],
        overs: int,
        toss: Optional[dict] = None,
    ) -> bytes:
        """Generates a clean 2-column Playing Squads card for Team A vs Team B."""
        max_rows = max(len(team_a), len(team_b), 1)
        W = 800
        H = min(760, 210 + max_rows * 34)
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(18, bold=True)
        f_title = _load_font(20, bold=True)
        f_sub = _load_font(16, bold=False)
        f_sm = _load_font(14, bold=True)

        draw.rectangle([0, 0, W, 56], fill=(20, 32, 62))
        draw.rectangle([0, 54, W, 57], fill=(235, 168, 28))
        draw.text((28, 17), "JPL CRICKET BOT • PLAYING SQUADS", font=f_brand, fill=(235, 168, 28))
        _draw_text(draw, (W - 28, 17), f"{_clean_name(tournament_name, 22)} • {overs} OV", font=f_brand, fill=(220, 230, 245), anchor="ra")

        cap_a_id = (captains.get("Team A") or {}).get("user_id")
        cap_b_id = (captains.get("Team B") or {}).get("user_id")

        for x1, x2, tname, roster, cap_id, col in (
            (24, 388, team_a_name, team_a, cap_a_id, (230, 90, 95)),
            (412, W - 24, team_b_name, team_b, cap_b_id, (75, 155, 245)),
        ):
            draw.rounded_rectangle([x1, 74, x2, H - 64], radius=14, fill=(22, 34, 64), outline=col, width=2)
            draw.text((x1 + 18, 88), f"{_clean_name(tname, 18).upper()} ({len(roster)}/11)", font=f_title, fill=col)
            if not roster:
                draw.text((x1 + 18, 128), "No players yet", font=f_sub, fill=(150, 165, 190))
            for idx, p in enumerate(roster[:11]):
                ry = 124 + idx * 34
                nm = _clean_name(p.get("username", "Player"), 20)
                suffix = " [C]" if p.get("user_id") == cap_id else ""
                draw.text((x1 + 18, ry), f"{idx + 1}. {nm}{suffix}", font=f_sub, fill=(255, 225, 120) if suffix else (235, 242, 252))

        footer = "READY FOR MATCH START"
        if isinstance(toss, dict) and toss.get("batting_first"):
            footer = f"TOSS: {toss.get('winner_team_name', toss.get('winner_team'))} WON & CHOSE {str(toss.get('choice', 'bat')).upper()}"
        draw.rounded_rectangle([24, H - 52, W - 24, H - 12], radius=8, fill=(24, 52, 74), outline=(235, 168, 28), width=1)
        _draw_text(draw, (W // 2, H - 32), footer[:60], font=f_sm, fill=(255, 220, 120), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_player_card(user_id: int, username: str, stats: dict, avatar_bytes: Optional[bytes] = None) -> bytes:
        """Generates a vertical IPL/FIFA-style Career Trading Card JPEG."""
        W, H = 600, 740
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(17, bold=True)
        f_name = _load_font(28, bold=True)
        f_val = _load_font(24, bold=True)
        f_lbl = _load_font(14, bold=True)
        f_sub = _load_font(16, bold=False)

        runs = stats.get("total_runs", 0)
        wins = stats.get("matches_won", 0)
        if runs >= 500 or wins >= 20:
            tier, frame_col = "LEGEND", (245, 195, 55)
        elif runs >= 150 or wins >= 8:
            tier, frame_col = "ELITE", (168, 98, 245)
        elif runs >= 40 or wins >= 2:
            tier, frame_col = "PRO", (48, 198, 132)
        else:
            tier, frame_col = "ROOKIE", (115, 132, 165)

        draw.rounded_rectangle([14, 14, W - 14, H - 14], radius=20, outline=frame_col, width=4)
        draw.rectangle([16, 16, W - 16, 68], fill=(20, 32, 62))
        draw.text((32, 32), "JPL CRICKET • CAREER CARD", font=f_brand, fill=frame_col)

        draw.rounded_rectangle([W - 135, 26, W - 28, 56], radius=8, fill=frame_col)
        _draw_text(draw, (W - 81, 41), f"★ {tier} ★" if tier == "LEGEND" else tier, font=f_lbl, fill=(15, 20, 35), anchor="mm")

        clean = _clean_name(username, 20)
        _draw_avatar_circle(img, draw, W // 2, 152, 56, clean, avatar_bytes, ring_color=frame_col)
        _draw_text(draw, (W // 2, 232), clean.upper(), font=f_name, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (W // 2, 262), f"MATCHES: {stats.get('matches_played', 0)}  •  WIN RATE: {stats.get('win_percentage', 0.0)}%", font=f_sub, fill=(180, 200, 235), anchor="mm")

        grid = [
            ("RUNS", str(runs), "HIGH SCORE", str(stats.get("highest_score", 0))),
            ("BATTING AVG", str(stats.get("batting_average", 0.0)), "STRIKE RATE", str(stats.get("strike_rate", 0.0))),
            ("4s / 6s", f"{stats.get('fours', 0)} / {stats.get('sixes', 0)}", "50s / 100s", f"{stats.get('fifties', 0)} / {stats.get('hundreds', 0)}"),
            ("WICKETS", str(stats.get("wickets_taken", 0)), "ECONOMY", str(stats.get("economy_rate", 0.0))),
            ("MOTM AWARDS", str(stats.get("motm_awards", 0)), "CUPS WON", str(stats.get("tournament_victories", 0))),
        ]
        for row_idx, (l1, v1, l2, v2) in enumerate(grid):
            ry = 290 + row_idx * 68
            for x1, x2, lbl, val in ((30, 290, l1, v1), (310, W - 30, l2, v2)):
                draw.rounded_rectangle([x1, ry, x2, ry + 58], radius=10, fill=(22, 34, 64), outline=(54, 78, 128), width=1)
                draw.text((x1 + 14, ry + 8), lbl, font=f_lbl, fill=(160, 182, 218))
                draw.text((x1 + 14, ry + 26), val, font=f_val, fill=(255, 215, 70))

        badges = stats.get("badges", []) or []
        badge_txt = ", ".join(b.replace("_", " ").title() for b in badges[:4]) or "Play matches to unlock badges!"
        draw.rounded_rectangle([30, 642, W - 30, 706], radius=10, fill=(32, 28, 58), outline=(235, 168, 28), width=1)
        draw.text((46, 650), "ACHIEVEMENT BADGES", font=f_lbl, fill=(235, 168, 28))
        draw.text((46, 672), badge_txt[:54], font=f_sub, fill=(240, 245, 255))
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_champion_card(
        tournament_name: str,
        champion_name: str,
        detail_line: str,
        avatar_bytes: Optional[bytes] = None,
    ) -> bytes:
        """Generates a dynamic gold-accented Champion Trophy Poster."""
        W, H = 800, 380
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(18, bold=True)
        f_big = _load_font(34, bold=True)
        f_sub = _load_font(19, bold=False)

        draw.rounded_rectangle([16, 16, W - 16, H - 16], radius=18, outline=(235, 168, 28), width=3)
        draw.rectangle([18, 18, W - 18, 66], fill=(28, 36, 66))
        _draw_text(draw, (W // 2, 42), f"🏆  {_clean_name(tournament_name, 30).upper()} • CHAMPION  🏆", font=f_brand, fill=(255, 215, 70), anchor="mm")

        clean_champ = _clean_name(champion_name, 22)
        _draw_avatar_circle(img, draw, W // 2, 150, 52, clean_champ, avatar_bytes)
        _draw_text(draw, (W // 2, 234), clean_champ.upper(), font=f_big, fill=(255, 255, 255), anchor="mm")
        draw.rounded_rectangle([60, 276, W - 60, 336], radius=12, fill=(24, 68, 48), outline=(54, 196, 120), width=2)
        _draw_text(draw, (W // 2, 306), detail_line[:58], font=f_sub, fill=(240, 252, 245), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_milestone_card(
        player_name: str,
        milestone_title: str,
        detail_line: str,
        avatar_bytes: Optional[bytes] = None,
    ) -> bytes:
        """Generates a crisp 50* / 100* / Hat-Trick milestone banner."""
        W, H = 800, 260
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(16, bold=True)
        f_title = _load_font(32, bold=True)
        f_sub = _load_font(20, bold=False)

        draw.rounded_rectangle([14, 14, W - 14, H - 14], radius=16, outline=(235, 168, 28), width=3)
        clean = _clean_name(player_name, 20)
        _draw_avatar_circle(img, draw, 106, 130, 50, clean, avatar_bytes)
        draw.text((186, 46), "JPL CRICKET • MILESTONE UNLOCKED", font=f_brand, fill=(235, 168, 28))
        draw.text((186, 84), milestone_title[:32], font=f_title, fill=(255, 255, 255))
        draw.text((186, 138), f"{clean} — {detail_line}"[:52], font=f_sub, fill=(110, 240, 180))
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_leaderboard_podium(
        title: str,
        entries: List[dict],
        value_fn: Callable[[dict], str],
    ) -> bytes:
        """Generates a Top-5 Leaderboard Podium JPEG."""
        top = entries[:5]
        W = 800
        H = max(320, 120 + len(top) * 56)
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(18, bold=True)
        f_row = _load_font(20, bold=True)
        f_val = _load_font(19, bold=True)

        draw.rectangle([0, 0, W, 56], fill=(20, 32, 62))
        draw.rectangle([0, 54, W, 57], fill=(235, 168, 28))
        draw.text((28, 17), "JPL CRICKET BOT • PODIUM", font=f_brand, fill=(235, 168, 28))
        _draw_text(draw, (W - 28, 17), title[:34].upper(), font=f_brand, fill=(220, 230, 245), anchor="ra")

        rank_colors = [(255, 215, 70), (205, 215, 228), (215, 145, 85), (140, 165, 210), (140, 165, 210)]
        if not top:
            _draw_text(draw, (W // 2, H // 2), "No leaderboard records yet!", font=f_row, fill=(180, 195, 220), anchor="mm")
        for idx, item in enumerate(top):
            ry = 78 + idx * 54
            col = rank_colors[idx]
            draw.rounded_rectangle([24, ry, W - 24, ry + 44], radius=10, fill=(22, 34, 64), outline=col if idx < 3 else (54, 78, 128), width=2 if idx < 3 else 1)
            uname = _clean_name(item.get("username", f"Player {item.get('user_id', '')}"), 24)
            draw.text((44, ry + 11), f"#{idx + 1}   {uname}", font=f_row, fill=col if idx < 3 else (235, 242, 252))
            _draw_text(draw, (W - 44, ry + 11), value_fn(item), font=f_val, fill=(110, 240, 180), anchor="ra")

        return _to_jpeg_bytes(img)

    @staticmethod
    def render_toss_card(
        winner_name: str,
        loser_name: str,
        outcome: str,
        choice: str,
        winner_avatar: Optional[bytes] = None,
        loser_avatar: Optional[bytes] = None,
    ) -> bytes:
        """Generates a clean 800x280 Coin Toss Decision graphic."""
        W, H = 800, 280
        img = _draw_gradient_bg(W, H)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(17, bold=True)
        f_sub = _load_font(17, bold=False)

        draw.rounded_rectangle([14, 14, W - 14, H - 14], radius=16, outline=(235, 168, 28), width=3)
        draw.rectangle([16, 16, W - 16, 58], fill=(20, 32, 62))
        _draw_text(draw, (W // 2, 37), f"🪙  COIN TOSS • LANDED ON {outcome.upper()}  🪙", font=f_brand, fill=(255, 215, 70), anchor="mm")

        w_clean = _clean_name(winner_name, 16)
        l_clean = _clean_name(loser_name or "Opponent", 16)
        _draw_avatar_circle(img, draw, 148, 142, 40, w_clean, winner_avatar, ring_color=(245, 195, 55))
        _draw_text(draw, (148, 204), f"🏆 {w_clean}", font=f_sub, fill=(255, 225, 120), anchor="mm")

        draw.ellipse([W // 2 - 42, 98, W // 2 + 42, 182], fill=(235, 168, 28), outline=(255, 230, 120), width=3)
        _draw_text(draw, (W // 2, 140), outcome.upper()[:5], font=f_brand, fill=(15, 20, 35), anchor="mm")

        _draw_avatar_circle(img, draw, W - 148, 142, 40, l_clean, loser_avatar, ring_color=(90, 115, 160))
        _draw_text(draw, (W - 148, 204), l_clean, font=f_sub, fill=(190, 205, 235), anchor="mm")

        action = "BAT FIRST" if choice == "bat" else "BOWL FIRST"
        draw.rounded_rectangle([180, 224, W - 180, 260], radius=8, fill=(24, 68, 48), outline=(54, 196, 120), width=1)
        _draw_text(draw, (W // 2, 242), f"{w_clean.upper()} ELECTED TO {action}", font=f_brand, fill=(255, 255, 255), anchor="mm")
        return _to_jpeg_bytes(img)
