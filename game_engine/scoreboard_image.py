import io
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont

from game_engine.models import InningsState, MatchState

_EMOJI_STRIP_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f\u200d]+")
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "assets" / "images" / "templates"


def _clean_pillow_text(text: str) -> str:
    """Removes emoji glyphs missing in Linux DejaVuSans so cards never show empty boxes."""
    cleaned = _EMOJI_STRIP_RE.sub("", str(text or ""))
    return re.sub(r"\s{2,}", " ", cleaned).strip()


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


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> Tuple[int, int, int, int]:
    """Returns (width, height, left_offset, top_offset) via textbbox."""
    try:
        l, t, r, b = draw.textbbox((0, 0), text, font=font)
        return max(1, r - l), max(1, b - t), l, t
    except Exception:
        return len(text) * 7, 14, 0, 0


def _draw_text(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[int, int],
    text: str,
    font: ImageFont.ImageFont,
    fill: Tuple[int, int, int],
    anchor: Optional[str] = None,
):
    """Draws clean DejaVu-safe text with pixel-accurate la/ra/mm anchoring."""
    safe = _clean_pillow_text(text)
    if not safe:
        return
    x, y = xy
    if anchor in ("ra", "mm"):
        tw, th, loff, toff = _text_size(draw, safe, font)
        if anchor == "ra":
            x = x - tw - loff
        elif anchor == "mm":
            x = x - (tw // 2) - loff
            y = y - (th // 2) - toff
    draw.text((x, y), safe, font=font, fill=fill)


def _format_overs(balls: int) -> str:
    return f"{balls // 6}.{balls % 6}"


def _clean_name(name: str, limit: int = 16) -> str:
    clean = _clean_pillow_text((name or "Player").lstrip("@")) or "Player"
    return clean[:limit] + ("..." if len(clean) > limit else "")


def _to_jpeg_bytes(img: Image.Image, quality: int = 80) -> bytes:
    """Encode image to compact JPEG (<62 KB) purely in memory and close buffers immediately."""
    rgb = img.convert("RGB")
    try:
        with io.BytesIO() as buf:
            rgb.save(buf, format="JPEG", quality=quality, optimize=False)
            data = buf.getvalue()
        if len(data) > 62 * 1024 and quality > 68:
            with io.BytesIO() as buf2:
                rgb.save(buf2, format="JPEG", quality=68, optimize=False)
                data = buf2.getvalue()
        return data
    finally:
        rgb.close()
        img.close()


@lru_cache(maxsize=1)
def _base_stadium_bg() -> Image.Image:
    """Fallback tiny midnight-navy radial spotlight template (<70 KB RAM)."""
    w, h = 200, 110
    img = Image.new("RGB", (w, h), (10, 16, 34))
    px = img.load()
    cx, cy = w * 0.5, h * 0.16
    for y in range(h):
        ty = y / max(1, h - 1)
        for x in range(w):
            dist = math.hypot((x - cx) / w, (y - cy) / (h * 1.15))
            glow = max(0.0, 1.0 - dist * 1.45) ** 1.6
            vignette = min(1.0, max(0.76, 1.08 - 0.36 * math.hypot((x - cx) / w, (y - h * 0.55) / h)))
            r = int(min(255, (10 + 11 * ty + 20 * glow) * vignette))
            g = int(min(255, (16 + 17 * ty + 28 * glow) * vignette))
            b = int(min(255, (34 + 28 * ty + 48 * glow) * vignette))
            px[x, y] = (r, g, b)
    return img


@lru_cache(maxsize=8)
def _load_template_bytes(theme: str) -> Optional[bytes]:
    """Caches tiny pre-baked ~20 KB JPEG template bytes (under 180 KB total across all 8 themes)."""
    path = _TEMPLATES_DIR / f"{theme}.jpg"
    if path.exists():
        try:
            return path.read_bytes()
        except Exception:
            return None
    return None


def _draw_gradient_bg(width: int, height: int, theme: str = "cyber_cyan") -> Image.Image:
    """Opens the themed pre-baked stadium backdrop in RGBA for smoked-glass compositing."""
    raw = _load_template_bytes(theme)
    if raw:
        try:
            with Image.open(io.BytesIO(raw)) as tpl:
                return tpl.convert("RGBA").resize((width, height), Image.Resampling.BILINEAR)
        except Exception:
            pass
    bg = _base_stadium_bg().resize((width, height), Image.Resampling.BILINEAR).convert("RGBA")
    draw = ImageDraw.Draw(bg)
    draw.line([(0, 120), (140, 0)], fill=(26, 42, 80, 255), width=2)
    draw.line([(width - 140, 0), (width, 120)], fill=(26, 42, 80, 255), width=2)
    return bg


def _draw_card_box(
    base_img: Image.Image,
    bounds: List[int],
    radius: int = 14,
    fill: Tuple[int, int, int] = (12, 16, 30),
    outline: Tuple[int, int, int] = (72, 118, 178),
    width: int = 2,
    shadow: bool = True,
    alpha: int = 208,
):
    """Composites a local smoked-glass panel with subtle shadow & inner bevel specular rim."""
    x1, y1, x2, y2 = bounds
    bw = max(4, x2 - x1)
    bh = max(4, y2 - y1)
    pad_r = 5 if shadow else 1
    pad_b = 6 if shadow else 1
    patch = Image.new("RGBA", (bw + pad_r + 2, bh + pad_b + 2), (0, 0, 0, 0))
    try:
        pd = ImageDraw.Draw(patch)
        if shadow:
            pd.rounded_rectangle([4, 5, bw + 4, bh + 5], radius=radius, fill=(4, 6, 14, 150))
        pd.rounded_rectangle([1, 1, bw, bh], radius=radius, fill=(*fill, alpha), outline=(*outline, 232), width=width)
        if bw > 18 and bh > 18:
            pd.rounded_rectangle([3, 3, bw - 2, bh - 2], radius=max(3, radius - 2), outline=(255, 255, 255, 28), width=1)
        dest_x = max(0, x1 - 1)
        dest_y = max(0, y1 - 1)
        base_img.alpha_composite(patch, dest=(dest_x, dest_y))
    finally:
        patch.close()


def _draw_corner_brackets(draw: ImageDraw.ImageDraw, width: int, height: int, color: Tuple[int, int, int], pad: int = 6, arm: int = 14):
    """Draws sleek esports L-brackets cleanly outside outer card corners."""
    for pts in (
        [(pad, pad + arm), (pad, pad), (pad + arm, pad)],
        [(width - pad - arm, pad), (width - pad, pad), (width - pad, pad + arm)],
        [(pad, height - pad - arm), (pad, height - pad), (pad + arm, height - pad)],
        [(width - pad - arm, height - pad), (width - pad, height - pad), (width - pad, height - pad - arm)],
    ):
        draw.line(pts, fill=color, width=2)


def _draw_badge_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    fill: Tuple[int, int, int],
    text_fill: Tuple[int, int, int],
    font_size: int = 12,
    anchor: str = "la",
) -> int:
    """Draws a crisp rounded pill with dynamically measured text width; returns pill width."""
    safe = _clean_pillow_text(text)
    font = _load_font(font_size, bold=True)
    tw, th, _, _ = _text_size(draw, safe, font)
    pw = tw + 18
    ph = th + 10
    if anchor == "ra":
        px1 = x - pw
    elif anchor == "mm":
        px1 = x - pw // 2
    else:
        px1 = x
    py1 = y - (ph // 2 if anchor in ("mm", "ra") else 0)
    draw.rounded_rectangle([px1, py1, px1 + pw, py1 + ph], radius=ph // 2, fill=fill)
    _draw_text(draw, (px1 + pw // 2, py1 + ph // 2), safe, font=font, fill=text_fill, anchor="mm")
    return pw


def _draw_star(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int, fill: Tuple[int, int, int]):
    pts = []
    for i in range(10):
        angle = -math.pi / 2 + i * math.pi / 5
        rad = r if i % 2 == 0 else r * 0.44
        pts.append((cx + rad * math.cos(angle), cy + rad * math.sin(angle)))
    draw.polygon(pts, fill=fill)


def _draw_trophy_icon(base_img: Image.Image, cx: int, cy: int, scale_px: int = 28, color: Tuple[int, int, int] = (250, 204, 21)):
    """Draws a 2x supersampled clean metallic vector championship trophy emblem."""
    s = 2
    box = scale_px * 2 * s
    patch = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    try:
        d = ImageDraw.Draw(patch)
        m = box // 2
        r = int(scale_px * 0.52) * s
        # Handles
        d.arc([m - r - 9 * s, m - r + 2 * s, m - r + 7 * s, m + r // 2], 90, 270, fill=(*color, 225), width=3 * s)
        d.arc([m + r - 7 * s, m - r + 2 * s, m + r + 9 * s, m + r // 2], 270, 90, fill=(*color, 225), width=3 * s)
        # Cup bowl & warm champagne highlight
        d.pieslice([m - r, m - r, m + r, m + r], 0, 180, fill=(*color, 245))
        d.rectangle([m - r, m - r, m + r, m], fill=(*color, 245))
        d.rectangle([m - r + 4 * s, m - r + 3 * s, m - r + 8 * s, m - 2 * s], fill=(255, 250, 220, 95))
        d.line([(m - r, m - r), (m + r, m - r)], fill=(255, 244, 185, 220), width=2 * s)
        # Stem & pedestal
        d.rectangle([m - 3 * s, m + r - 2 * s, m + 3 * s, m + r + 10 * s], fill=(*color, 245))
        d.rounded_rectangle([m - 12 * s, m + r + 9 * s, m + 12 * s, m + r + 15 * s], radius=3 * s, fill=(*color, 245))
        down = patch.resize((scale_px * 2, scale_px * 2), Image.Resampling.LANCZOS)
        try:
            base_img.alpha_composite(down, dest=(cx - scale_px, cy - scale_px))
        finally:
            down.close()
    finally:
        patch.close()


def _draw_header(
    base_img: Image.Image,
    draw: ImageDraw.ImageDraw,
    width: int,
    left_title: str,
    right_badge: str,
    accent: Tuple[int, int, int] = (245, 190, 55),
    live_dot: bool = False,
):
    """Sleek smoked-glass header capsule with optional live indicator & centered themed badge pill."""
    _draw_card_box(base_img, [18, 10, width - 18, 56], radius=12, fill=(10, 14, 28), outline=accent, width=2, shadow=True, alpha=216)
    f_brand = _load_font(17, bold=True)
    text_x = 34
    if live_dot:
        draw.ellipse([32, 28, 42, 38], fill=(239, 68, 68))
        draw.ellipse([34, 30, 40, 36], fill=(254, 202, 202))
        text_x = 50
    else:
        draw.rounded_rectangle([32, 23, 37, 43], radius=2, fill=accent)
        text_x = 46
    _draw_text(draw, (text_x, 24), left_title, font=f_brand, fill=accent)
    if right_badge:
        _draw_badge_pill(draw, width - 32, 33, right_badge, fill=(28, 38, 68), text_fill=(235, 242, 255), font_size=12, anchor="ra")


def _draw_avatar_circle(
    base_img: Image.Image,
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    radius: int,
    name: str,
    avatar_bytes: Optional[bytes] = None,
    ring_color: Tuple[int, int, int] = (245, 190, 55),
):
    """Draws a 2x supersampled anti-aliased circular avatar with outer accent halo."""
    pad = 6
    patch_r = radius + pad
    scale = 2
    size = patch_r * 2 * scale
    patch = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    try:
        pdraw = ImageDraw.Draw(patch)
        mid = size // 2
        glow_r = (radius + 5) * scale
        outer_r = (radius + 3) * scale
        inner_r = radius * scale
        pdraw.ellipse([mid - glow_r, mid - glow_r, mid + glow_r, mid + glow_r], fill=(*ring_color, 72))
        pdraw.ellipse([mid - outer_r, mid - outer_r, mid + outer_r, mid + outer_r], fill=(*ring_color, 255))

        pasted = False
        if avatar_bytes:
            try:
                d = inner_r * 2
                with Image.open(io.BytesIO(avatar_bytes)) as src:
                    av = src.convert("RGBA").resize((d, d), Image.Resampling.LANCZOS)
                    mask = Image.new("L", (d, d), 0)
                    try:
                        ImageDraw.Draw(mask).ellipse([0, 0, d - 1, d - 1], fill=255)
                        patch.paste(av, (mid - inner_r, mid - inner_r), mask)
                        pasted = True
                    finally:
                        mask.close()
                        av.close()
            except Exception:
                pass

        if not pasted:
            pdraw.ellipse([mid - inner_r, mid - inner_r, mid + inner_r, mid + inner_r], fill=(22, 34, 66, 255))
            initial = (_clean_name(name, 2)[:1] or "P").upper()
            f_init = _load_font(max(24, int(inner_r * 0.92)), bold=True)
            _draw_text(pdraw, (mid, mid), initial, font=f_init, fill=(255, 225, 120), anchor="mm")

        down = patch.resize((patch_r * 2, patch_r * 2), Image.Resampling.LANCZOS)
        try:
            base_img.alpha_composite(down, dest=(cx - patch_r, cy - patch_r))
        finally:
            down.close()
    finally:
        patch.close()


def _pill_color(token: str) -> Tuple[Tuple[int, int, int], Tuple[int, int, int]]:
    t = str(token).upper()
    if t == "W":
        return (220, 46, 66), (255, 255, 255)
    if t == "6":
        return (245, 180, 32), (15, 20, 35)
    if t == "4":
        return (22, 185, 112), (255, 255, 255)
    if t == "0":
        return (56, 68, 94), (218, 226, 240)
    return (44, 120, 225), (255, 255, 255)


def _draw_ball_strip(base_img: Image.Image, start_x: int, cy: int, tokens: List[str]):
    """Renders 6 glossy 2x supersampled circular ball pills with top specular sheen."""
    if not tokens:
        return
    tokens = tokens[-6:]
    step = 54
    strip_w = max(60, len(tokens) * step + 14)
    strip_h = 54
    hi = Image.new("RGBA", (strip_w * 2, strip_h * 2), (0, 0, 0, 0))
    try:
        hdraw = ImageDraw.Draw(hi)
        f_ball = _load_font(34, bold=True)
        for idx, tok in enumerate(tokens):
            cx = (27 + idx * step) * 2
            cy2 = (strip_h // 2) * 2
            r2 = 20 * 2
            bg, fg = _pill_color(tok)
            hdraw.ellipse([cx - r2 - 4, cy2 - r2 - 2, cx + r2 + 4, cy2 + r2 + 6], fill=(5, 8, 18, 175))
            hdraw.ellipse([cx - r2, cy2 - r2, cx + r2, cy2 + r2], fill=(*bg, 255), outline=(255, 255, 255, 55), width=2)
            # Subtle upper-half broadcast gloss crescent
            hdraw.pieslice([cx - r2 + 4, cy2 - r2 + 3, cx + r2 - 4, cy2 + 2], 180, 360, fill=(255, 255, 255, 36))
            _draw_text(hdraw, (cx, cy2), str(tok).upper(), font=f_ball, fill=fg, anchor="mm")
        down = hi.resize((strip_w, strip_h), Image.Resampling.LANCZOS)
        try:
            base_img.alpha_composite(down, dest=(start_x - 27, cy - strip_h // 2))
        finally:
            down.close()
    finally:
        hi.close()


def _innings_over_points(inn: Optional[InningsState]) -> Tuple[List[int], List[int]]:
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
    base_img: Image.Image,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    inn1: Optional[InningsState],
    inn2: Optional[InningsState],
    label1: str = "INN 1",
    label2: str = "INN 2",
):
    """Draws a crisp 2x supersampled worm chart with translucent area fill & grid lines."""
    w = x2 - x1
    h = y2 - y1
    hi = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    try:
        hd = ImageDraw.Draw(hi)
        hd.rounded_rectangle([0, 0, w * 2 - 2, h * 2 - 2], radius=24, fill=(10, 14, 28, 212), outline=(88, 118, 178, 225), width=3)
        f_sm = _load_font(23, bold=True)
        l1 = _clean_name(label1, 12)
        l2 = _clean_name(label2, 12)
        _draw_text(hd, (28, 12), f"WORM PROGRESSION  •  {l1} (Gold) vs {l2} (Cyan)", font=f_sm, fill=(210, 224, 245))

        p1, w1 = _innings_over_points(inn1)
        p2, w2 = _innings_over_points(inn2)
        max_overs = max(len(p1) - 1, len(p2) - 1, 1)
        max_runs = max(max(p1 or [0]), max(p2 or [0]), 10)

        gx1, gy1, gx2, gy2 = 46, 56, w * 2 - 42, h * 2 - 24
        gw = max(1, gx2 - gx1)
        gh = max(1, gy2 - gy1)
        # Subtle broadcast gridlines
        for frac in (0.33, 0.66):
            gy = gy1 + int(gh * frac)
            hd.line([(gx1, gy), (gx2, gy)], fill=(55, 74, 112, 95), width=2)
        hd.line([(gx1, gy2), (gx2, gy2)], fill=(86, 108, 152, 220), width=2)
        hd.line([(gx1, gy1), (gx1, gy2)], fill=(70, 90, 132, 200), width=2)

        for pts, wk_overs, col in ((p1, w1, (250, 204, 21)), (p2, w2, (34, 211, 238))):
            if len(pts) < 2:
                continue
            coords = [
                (gx1 + int((i / max_overs) * gw), gy2 - int((val / max_runs) * gh))
                for i, val in enumerate(pts)
            ]
            # Soft translucent polygon tint underneath line
            area_poly = [(coords[0][0], gy2)] + coords + [(coords[-1][0], gy2)]
            hd.polygon(area_poly, fill=(*col, 36))
            hd.line(coords, fill=(*col, 255), width=6)
            for cx, cy in coords[1:]:
                hd.ellipse([cx - 6, cy - 6, cx + 6, cy + 6], fill=(*col, 255))
            for wo in wk_overs:
                if wo < len(coords):
                    wx, wy = coords[wo]
                    hd.ellipse([wx - 9, wy - 9, wx + 9, wy + 9], fill=(239, 68, 68, 255), outline=(255, 255, 255, 255), width=3)

        down = hi.resize((w, h), Image.Resampling.LANCZOS)
        try:
            base_img.alpha_composite(down, dest=(x1, y1))
        finally:
            down.close()
    finally:
        hi.close()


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
        title = "TIGHT OVER" if over_wickets == 0 else "WICKET OVER"
        detail = f"{bowl} conceded {over_runs} run(s)" + (f" & took {over_wickets}W" if over_wickets else "")
    elif over_runs >= 18:
        title = "EXPLOSIVE OVER"
        detail = f"{bat} smashed {over_runs} runs ({sixes}x6, {fours}x4)"
    else:
        title = "OVER HIGHLIGHT"
        detail = f"{bat} scored {over_runs} runs in this over"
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
            candidates.append((bat_score, "MAN OF THE MATCH (BAT)", f"{name} - {runs} ({balls}b) | {fours}x4, {sixes}x6 | SR {sr:.1f}"))

            bb = st.get("balls_bowled", 0)
            if bb > 0:
                rc = st.get("runs_conceded", 0)
                wk = st.get("wickets_taken", 0)
                econ = rc / (bb / 6.0)
                bowl_score = wk * 24.0 + max(0.0, 12.0 - econ) * 1.5
                candidates.append((bowl_score, "MAN OF THE MATCH (BOWL)", f"{name} - {wk}/{rc} ({_format_overs(bb)} ov) | Econ {econ:.1f}"))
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
            bat_line = f"{bat_name} - {inn.runs} ({inn.balls}b) | {inn.fours}x4, {inn.sixes}x6 | SR {sr:.1f}"
            candidates.append((bat_score, "MAN OF THE MATCH (BAT)", bat_line))

            econ = (inn.runs / (inn.balls / 6.0)) if inn.balls > 0 else 0.0
            bowl_score = inn.wickets * 24.0 + max(0.0, 12.0 - econ) * 1.5
            if match.winner_id and inn.bowler_id == match.winner_id:
                bowl_score += 8.0
            bowl_line = f"{bowl_name} - {inn.wickets}/{inn.runs} ({_format_overs(inn.balls)} ov) | Econ {econ:.1f}"
            candidates.append((bowl_score, "MAN OF THE MATCH (BOWL)", bowl_line))

    if not candidates:
        return "MAN OF THE MATCH", "Great contest!"
    candidates.sort(key=lambda x: x[0], reverse=True)
    _, title, line = candidates[0]
    return title, line


class ScoreboardImageGenerator:
    """Renders crisp, zero-tofu, low-RAM broadcast JPEGs over multi-theme templates."""

    @staticmethod
    def render_over_card(
        match: MatchState,
        innings: InningsState,
        title_override: Optional[str] = None,
        avatars: Optional[Dict[int, Optional[bytes]]] = None,
    ) -> bytes:
        avatars = avatars or {}
        W, H = 800, 416
        last_balls = (match.solo_over_recent_balls if match.is_solo_rotation else innings.recent_balls)[-6:]
        over_runs = sum(int(str(b)) for b in last_balls if str(b).isdigit())
        has_wicket = any(str(b).upper() == "W" for b in last_balls)

        crr = (innings.runs / (innings.balls / 6.0)) if innings.balls > 0 else 0.0
        high_chase = False
        if innings.innings_num == 2 and innings.target:
            need = max(0, innings.target - innings.runs)
            rem = max(0, match.max_balls - innings.balls) if match.max_balls > 0 else 0
            rrr_chk = (need / (rem / 6.0)) if rem > 0 else 0.0
            high_chase = rrr_chk >= 12.0

        if has_wicket or high_chase:
            theme, accent, card_outline = "crimson_clash", (248, 113, 113), (239, 68, 68)
        elif over_runs >= 18:
            theme, accent, card_outline = "ember_surge", (251, 191, 36), (249, 115, 22)
        else:
            theme, accent, card_outline = "cyber_cyan", (52, 211, 153), (34, 211, 238)

        img = _draw_gradient_bg(W, H, theme=theme)
        draw = ImageDraw.Draw(img)

        f_title = _load_font(24, bold=True)
        f_score = _load_font(42, bold=True)
        f_sub = _load_font(18, bold=False)
        f_bold = _load_font(18, bold=True)
        f_small = _load_font(14, bold=False)

        over_num = max(1, match.solo_completed_overs if match.is_solo_rotation else (innings.balls // 6))
        inn_team = match.team1_name if innings.innings_num == 1 else match.team2_name
        inn_label = f"{inn_team.upper()} | INN {innings.innings_num}" if inn_team else f"INN {innings.innings_num}"
        default_hdr = f"OVER {over_num} | SOLO" if match.is_solo_rotation else f"OVER {over_num} | {inn_label}"
        _draw_header(img, draw, W, "JPL CRICKET", title_override or default_hdr, accent=accent, live_dot=True)

        _draw_card_box(img, [24, 70, W - 24, 206], radius=16, fill=(12, 16, 28), outline=card_outline, width=2)
        bat_name = _clean_name(innings.batsman_username, 16)
        bowl_name = _clean_name(innings.bowler_username, 16)
        _draw_avatar_circle(img, draw, 66, 114, 24, bat_name, avatars.get(innings.batsman_id), ring_color=accent)
        _draw_text(draw, (104, 86), f"BAT: {bat_name}", font=f_title, fill=(255, 255, 255))
        _draw_text(draw, (104, 118), f"BOWL: {bowl_name}", font=f_sub, fill=(185, 204, 232))

        score_str = f"{innings.runs} ({innings.balls}b)" if match.is_solo_rotation else f"{innings.runs}/{innings.wickets}"
        overs_str = f"({match.solo_completed_overs}.{match.solo_over_balls} Ov)" if match.is_solo_rotation else f"({_format_overs(innings.balls)} Ov)"
        _draw_text(draw, (W - 44, 80), score_str, font=f_score, fill=(255, 222, 85), anchor="ra")
        _draw_text(draw, (W - 44, 134), f"{overs_str}  •  CRR {crr:.2f}", font=f_sub, fill=(205, 220, 242), anchor="ra")

        if innings.innings_num == 2 and innings.target:
            need = max(0, innings.target - innings.runs)
            rem = max(0, match.max_balls - innings.balls) if match.max_balls > 0 else 0
            rrr = (need / (rem / 6.0)) if rem > 0 else 0.0
            bar_col = (52, 211, 153) if rrr <= max(crr, 6.0) else ((250, 204, 21) if rrr <= 14.0 else (248, 113, 113))
            pct = min(1.0, innings.runs / max(1, innings.target))
            draw.rounded_rectangle([42, 164, 340, 176], radius=6, fill=(10, 15, 30))
            draw.rounded_rectangle([42, 164, 42 + max(8, int(298 * pct)), 176], radius=6, fill=bar_col)
            chase_txt = f"Need {need} off {rem}b (RRR {rrr:.2f})" if match.max_balls > 0 else f"Target {innings.target} • Need {need}"
            _draw_text(draw, (356, 161), chase_txt, font=f_small, fill=bar_col)
        else:
            proj = int(round(crr * (match.max_balls / 6.0))) if match.max_balls > 0 else 0
            proj_txt = f"  •  PROJ {proj}" if proj > 0 else ""
            _draw_text(draw, (44, 162), f"4s: {innings.fours}  •  6s: {innings.sixes}{proj_txt}", font=f_small, fill=(180, 204, 236))

        _draw_card_box(img, [24, 214, W - 24, 272], radius=12, fill=(10, 14, 26), outline=(76, 98, 142), width=1, shadow=False, alpha=198)
        _draw_text(draw, (40, 233), "THIS OVER:", font=f_bold, fill=(210, 224, 245))
        _draw_ball_strip(img, 175, 243, last_balls)

        hl_title, hl_detail = _over_highlight(innings, match)
        hl_col = (248, 113, 113) if has_wicket else ((250, 204, 21) if over_runs >= 18 else (52, 211, 153))
        _draw_card_box(img, [24, 282, W - 24, 374], radius=14, fill=(14, 26, 36), outline=hl_col, width=2)
        _draw_badge_pill(draw, 42, 296, hl_title, fill=hl_col, text_fill=(12, 18, 28), font_size=12)
        _draw_text(draw, (42, 332), hl_detail, font=f_sub, fill=(242, 248, 255))

        _draw_text(draw, (28, 388), f"LIVE BROADCAST  •  4s: {innings.fours}  •  6s: {innings.sixes}  •  CRR: {crr:.2f}", font=f_small, fill=(175, 194, 224))
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_match_card(match: MatchState, avatars: Optional[Dict[int, Optional[bytes]]] = None) -> bytes:
        avatars = avatars or {}
        is_multi_solo = bool(match.is_solo_rotation and len(match.solo_player_stats) > 2)
        has_worm = bool(not match.is_solo_rotation and match.first_innings and len(match.first_innings.recent_balls) > 0)
        W = 800
        H = 548 if (is_multi_solo or has_worm) else 468
        theme = "royal_gold" if is_multi_solo else "crimson_clash"
        hdr_accent = (250, 204, 21) if is_multi_solo else (248, 113, 113)
        img = _draw_gradient_bg(W, H, theme=theme)
        draw = ImageDraw.Draw(img)

        f_title = _load_font(21, bold=True)
        f_score = _load_font(34, bold=True)
        f_sub = _load_font(16, bold=False)
        f_bold = _load_font(18, bold=True)
        f_small = _load_font(14, bold=False)

        right_lbl = "SUPER OVER" if match.is_super_over else f"FINAL | {match.round_name.upper()}"
        _draw_header(img, draw, W, "JPL CRICKET", right_lbl[:32], accent=hdr_accent)

        y_cursor = 72
        if is_multi_solo:
            ranked = sorted(match.solo_player_stats.values(), key=lambda p: (-p["runs"], p["balls"], p["order"]))[:4]
            row_h = 44
            box_h = 42 + len(ranked) * row_h
            _draw_card_box(img, [24, y_cursor, W - 24, y_cursor + box_h], radius=14, outline=(250, 204, 21), width=2)
            _draw_text(draw, (42, y_cursor + 12), "SOLO ARENA • TOP STANDINGS", font=f_small, fill=(250, 204, 21))
            _draw_text(draw, (W - 42, y_cursor + 12), "RUNS (BALLS)  •  SR  •  BOWL", font=f_small, fill=(180, 198, 228), anchor="ra")
            for i, st in enumerate(ranked):
                ry = y_cursor + 38 + i * row_h
                uid = int(st.get("user_id", 0))
                uname = _clean_name(st.get("username", "Player"), 18)
                _draw_avatar_circle(img, draw, 58, ry + 18, 14, uname, avatars.get(uid), ring_color=(250, 204, 21) if i == 0 else (75, 105, 155))
                _draw_text(draw, (84, ry + 8), f"#{i + 1}  {uname}", font=f_bold, fill=(255, 255, 255) if i == 0 else (225, 234, 248))
                runs, balls = st.get("runs", 0), st.get("balls", 0)
                sr = (runs / balls * 100.0) if balls > 0 else 0.0
                wk, rc = st.get("wickets_taken", 0), st.get("runs_conceded", 0)
                _draw_text(draw, (W - 42, ry + 8), f"{runs} ({balls}b)  •  {sr:.0f}  •  {wk}/{rc}", font=f_sub, fill=(255, 220, 80) if i == 0 else (200, 216, 240), anchor="ra")
            y_cursor += box_h + 16
        elif match.is_solo_rotation and match.solo_player_stats:
            ranked = sorted(match.solo_player_stats.values(), key=lambda p: (-p["runs"], p["balls"], p["order"]))
            solo_boxes = [
                (24, y_cursor, 388, y_cursor + 164, "TOP SCORER", ranked[0] if len(ranked) > 0 else None, True),
                (412, y_cursor, W - 24, y_cursor + 164, "RUNNER-UP", ranked[1] if len(ranked) > 1 else None, False),
            ]
            for x1, y1, x2, y2, tag, st, is_top in solo_boxes:
                _draw_card_box(img, [x1, y1, x2, y2], radius=16, fill=(14, 15, 28), outline=(250, 204, 21) if is_top else (76, 108, 165), width=3 if is_top else 2)
                _draw_badge_pill(draw, x1 + 16, y1 + 12, tag, fill=(250, 204, 21) if is_top else (46, 66, 110), text_fill=(15, 20, 35) if is_top else (225, 235, 248), font_size=11)
                if st:
                    bat = _clean_name(st.get("username", "Player"), 15)
                    uid = int(st.get("user_id", 0))
                    _draw_avatar_circle(img, draw, x2 - 42, y1 + 42, 22, bat, avatars.get(uid), ring_color=(250, 204, 21) if is_top else (88, 120, 170))
                    runs, balls = st.get("runs", 0), st.get("balls", 0)
                    sr = (runs / balls * 100.0) if balls > 0 else 0.0
                    _draw_text(draw, (x1 + 16, y1 + 44), bat, font=f_title, fill=(255, 255, 255))
                    score_txt = f"{runs}"
                    sw, _, _, _ = _text_size(draw, score_txt, f_score)
                    _draw_text(draw, (x1 + 16, y1 + 78), score_txt, font=f_score, fill=(255, 220, 85))
                    _draw_text(draw, (x1 + 16 + sw + 10, y1 + 92), f"({balls} balls)", font=f_sub, fill=(200, 218, 242))
                    _draw_text(draw, (x1 + 16, y1 + 128), f"4s: {st.get('fours', 0)}  •  6s: {st.get('sixes', 0)}  •  SR: {sr:.1f}", font=f_small, fill=(175, 194, 224))
                else:
                    _draw_text(draw, (x1 + 16, y1 + 70), "N/A", font=f_sub, fill=(155, 170, 195))
            y_cursor += 180
        else:
            t1_tag = f"{match.team1_name.upper()} | 1ST INN" if match.team1_name else "1ST INNINGS"
            t2_tag = f"{match.team2_name.upper()} | 2ND INN" if match.team2_name else "2ND INNINGS"
            boxes = [
                (24, y_cursor, 388, y_cursor + 164, t1_tag[:22], match.first_innings, (248, 113, 113)),
                (412, y_cursor, W - 24, y_cursor + 164, t2_tag[:22], match.second_innings, (251, 191, 36)),
            ]
            for x1, y1, x2, y2, tag, inn, team_stripe in boxes:
                is_win = bool(inn and match.winner_id and inn.batsman_id == match.winner_id)
                _draw_card_box(img, [x1, y1, x2, y2], radius=16, fill=(14, 12, 24), outline=(250, 204, 21) if is_win else team_stripe, width=3 if is_win else 2)
                draw.rounded_rectangle([x1 + 4, y1 + 16, x1 + 9, y2 - 16], radius=3, fill=team_stripe)
                _draw_badge_pill(
                    draw, x1 + 20, y1 + 12,
                    f"WINNER | {tag}" if is_win else tag,
                    fill=(250, 204, 21) if is_win else (44, 52, 82),
                    text_fill=(15, 20, 35) if is_win else (230, 238, 250),
                    font_size=11,
                )
                if inn:
                    bat = _clean_name(inn.batsman_username, 15)
                    _draw_avatar_circle(img, draw, x2 - 42, y1 + 42, 22, bat, avatars.get(inn.batsman_id), ring_color=(250, 204, 21) if is_win else team_stripe)
                    sr = (inn.runs / inn.balls * 100.0) if inn.balls > 0 else 0.0
                    _draw_text(draw, (x1 + 20, y1 + 44), bat, font=f_title, fill=(255, 255, 255))
                    score_txt = f"{inn.runs}/{inn.wickets}"
                    sw, _, _, _ = _text_size(draw, score_txt, f_score)
                    _draw_text(draw, (x1 + 20, y1 + 78), score_txt, font=f_score, fill=(255, 220, 85))
                    _draw_text(draw, (x1 + 20 + sw + 10, y1 + 92), f"({_format_overs(inn.balls)} Ov)", font=f_sub, fill=(205, 220, 242))
                    _draw_text(draw, (x1 + 20, y1 + 128), f"4s: {inn.fours}  •  6s: {inn.sixes}  •  SR: {sr:.1f}", font=f_small, fill=(180, 198, 226))
                else:
                    _draw_text(draw, (x1 + 20, y1 + 70), "Did not bat", font=f_sub, fill=(155, 170, 195))
            y_cursor += 180

        if has_worm:
            _draw_worm_chart(
                img, 24, y_cursor, W - 24, y_cursor + 92,
                match.first_innings, match.second_innings,
                match.team1_name or (match.first_innings.batsman_username if match.first_innings else "INN 1"),
                match.team2_name or (match.second_innings.batsman_username if match.second_innings else "INN 2"),
            )
            y_cursor += 106

        _draw_card_box(img, [24, y_cursor, W - 24, y_cursor + 60], radius=14, fill=(14, 48, 36), outline=(52, 211, 153), width=2)
        result_line = _clean_pillow_text(match.result_text or (f"{_clean_name(match.winner_username)} won!" if match.winner_username else "Match Tied!"))
        _draw_text(draw, (W // 2, y_cursor + 30), result_line[:56], font=f_title, fill=(255, 255, 255), anchor="mm")
        y_cursor += 74

        mvp_title, mvp_line = _compute_best_performance(match)
        _draw_card_box(img, [24, y_cursor, W - 24, y_cursor + 82], radius=14, fill=(22, 16, 36), outline=(250, 204, 21), width=2)
        motm_id = match.motm_id or match.winner_id or 0
        motm_name = match.motm_username or match.winner_username or "MVP"
        _draw_avatar_circle(img, draw, 64, y_cursor + 41, 22, motm_name, avatars.get(motm_id), ring_color=(250, 204, 21))
        _draw_badge_pill(draw, 100, y_cursor + 12, mvp_title, fill=(250, 204, 21), text_fill=(15, 20, 35), font_size=11)
        _draw_text(draw, (100, y_cursor + 44), mvp_line[:54], font=f_sub, fill=(245, 248, 255))

        return _to_jpeg_bytes(img)

    @staticmethod
    def render_versus_card(match: MatchState, avatars: Optional[Dict[int, Optional[bytes]]] = None) -> bytes:
        """Generates a split crimson-vs-sapphire pre-match VS clash poster."""
        avatars = avatars or {}
        W, H = 800, 386
        img = _draw_gradient_bg(W, H, theme="vs_clash")
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(17, bold=True)
        f_title = _load_font(22, bold=True)
        f_sub = _load_font(16, bold=False)
        f_vs = _load_font(32, bold=True)

        _draw_header(img, draw, W, "JPL CRICKET", f"MATCHDAY | {match.round_name.upper()}"[:30], accent=(250, 204, 21))

        p1 = _clean_name(match.team1_name or match.player1_username, 18)
        p2 = _clean_name(match.team2_name or match.player2_username, 18)
        _draw_card_box(img, [24, 74, 344, 290], radius=16, fill=(18, 10, 20), outline=(248, 113, 113), width=2)
        _draw_card_box(img, [456, 74, W - 24, 290], radius=16, fill=(10, 16, 32), outline=(56, 189, 248), width=2)

        _draw_avatar_circle(img, draw, 184, 144, 42, p1, avatars.get(match.player1_id), ring_color=(248, 113, 113))
        _draw_text(draw, (184, 212), p1, font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (184, 248), f"BAT 1ST: {_clean_name(match.current_batsman_username, 14)}", font=f_sub, fill=(134, 239, 172), anchor="mm")

        # Glowing central VS emblem & vertical energy divider
        draw.line([(W // 2, 82), (W // 2, 140)], fill=(250, 204, 21), width=2)
        draw.line([(W // 2, 224), (W // 2, 282)], fill=(250, 204, 21), width=2)
        draw.ellipse([W // 2 - 42, 140, W // 2 + 42, 224], fill=(16, 18, 36), outline=(250, 204, 21), width=3)
        _draw_text(draw, (W // 2, 182), "VS", font=f_vs, fill=(250, 204, 21), anchor="mm")

        _draw_avatar_circle(img, draw, 616, 144, 42, p2, avatars.get(match.player2_id), ring_color=(56, 189, 248))
        _draw_text(draw, (616, 212), p2, font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (616, 248), f"BOWL 1ST: {_clean_name(match.current_bowler_username, 14)}", font=f_sub, fill=(186, 220, 255), anchor="mm")

        overs_lbl = f"{match.max_balls // 6} OVERS" if match.max_balls > 0 else "UNLIMITED"
        _draw_card_box(img, [24, 306, W - 24, 360], radius=12, fill=(12, 18, 34), outline=(250, 204, 21), width=2)
        _draw_text(draw, (W // 2, 333), f"{overs_lbl}  •  NUMBERS {match.min_number}-{match.max_number}  •  60S TURN TIMER", font=f_brand, fill=(255, 226, 130), anchor="mm")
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
        """Generates a crisp 2-column Playing Squads card over split clash lighting."""
        max_rows = max(len(team_a), len(team_b), 1)
        W = 800
        H = min(760, 216 + max_rows * 34)
        img = _draw_gradient_bg(W, H, theme="vs_clash")
        draw = ImageDraw.Draw(img)
        f_title = _load_font(20, bold=True)
        f_sub = _load_font(16, bold=False)
        f_sm = _load_font(14, bold=True)

        _draw_header(img, draw, W, "PLAYING SQUADS", f"{_clean_name(tournament_name, 20)} | {overs} OV", accent=(250, 204, 21))

        cap_a_id = (captains.get("Team A") or {}).get("user_id")
        cap_b_id = (captains.get("Team B") or {}).get("user_id")

        for x1, x2, tname, roster, cap_id, col in (
            (24, 388, team_a_name, team_a, cap_a_id, (248, 113, 113)),
            (412, W - 24, team_b_name, team_b, cap_b_id, (56, 189, 248)),
        ):
            _draw_card_box(img, [x1, 72, x2, H - 64], radius=16, fill=(12, 16, 28), outline=col, width=2)
            draw.rounded_rectangle([x1 + 4, 88, x1 + 9, H - 80], radius=3, fill=col)
            _draw_text(draw, (x1 + 20, 88), f"{_clean_name(tname, 16).upper()} ({len(roster)}/11)", font=f_title, fill=col)
            if not roster:
                _draw_text(draw, (x1 + 20, 128), "No players yet", font=f_sub, fill=(160, 175, 200))
            for idx, p in enumerate(roster[:11]):
                ry = 124 + idx * 34
                nm = _clean_name(p.get("username", "Player"), 20)
                is_cap = p.get("user_id") == cap_id
                _draw_text(draw, (x1 + 20, ry), f"{idx + 1}. {nm}{' [C]' if is_cap else ''}", font=f_sub, fill=(253, 224, 71) if is_cap else (238, 244, 255))

        footer = "READY FOR MATCH START"
        if isinstance(toss, dict) and toss.get("batting_first"):
            footer = f"TOSS: {_clean_name(str(toss.get('winner_team_name', toss.get('winner_team'))), 16)} WON & CHOSE {str(toss.get('choice', 'bat')).upper()}"
        _draw_card_box(img, [24, H - 52, W - 24, H - 12], radius=10, fill=(14, 24, 42), outline=(250, 204, 21), width=1)
        _draw_text(draw, (W // 2, H - 32), footer[:60], font=f_sm, fill=(253, 224, 71), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_player_card(user_id: int, username: str, stats: dict, avatar_bytes: Optional[bytes] = None) -> bytes:
        """Generates a tier-themed IPL/FIFA Career Trading Card with neon gradients & ratio bars."""
        W, H = 600, 780
        runs = stats.get("total_runs", 0)
        wins = stats.get("matches_won", 0)
        if runs >= 500 or wins >= 20:
            tier, frame_col, portrait_theme = "LEGEND", (250, 204, 21), "card_legend_gold"
        elif runs >= 150 or wins >= 8:
            tier, frame_col, portrait_theme = "ELITE", (192, 132, 252), "card_elite_violet"
        elif runs >= 40 or wins >= 2:
            tier, frame_col, portrait_theme = "PRO", (52, 211, 153), "card_neon_portrait"
        else:
            tier, frame_col, portrait_theme = "ROOKIE", (56, 189, 248), "card_neon_portrait"

        img = _draw_gradient_bg(W, H, theme=portrait_theme)
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(16, bold=True)
        f_name = _load_font(26, bold=True)
        f_val = _load_font(22, bold=True)
        f_lbl = _load_font(13, bold=True)
        f_sub = _load_font(15, bold=False)

        _draw_card_box(img, [16, 16, W - 16, H - 16], radius=22, fill=(9, 13, 24), outline=frame_col, width=3, shadow=False, alpha=176)
        _draw_card_box(img, [30, 28, W - 30, 72], radius=12, fill=(12, 18, 34), outline=frame_col, width=1, shadow=False, alpha=216)
        _draw_corner_brackets(draw, W, H, frame_col, pad=6, arm=14)

        _draw_text(draw, (46, 42), "JPL CRICKET • CAREER CARD", font=f_brand, fill=frame_col)
        _draw_badge_pill(draw, W - 44, 50, tier, fill=frame_col, text_fill=(15, 20, 35), font_size=13, anchor="ra")
        if tier == "LEGEND":
            _draw_star(draw, 54, 114, 11, frame_col)
            _draw_star(draw, W - 54, 114, 11, frame_col)

        clean = _clean_name(username, 20)
        elo = int(stats.get("elo", 1000))
        if elo >= 1600:
            elo_rank = "GRANDMASTER"
        elif elo >= 1400:
            elo_rank = "DIAMOND"
        elif elo >= 1200:
            elo_rank = "GOLD"
        elif elo >= 1050:
            elo_rank = "SILVER"
        else:
            elo_rank = "BRONZE"
        _draw_avatar_circle(img, draw, W // 2, 150, 54, clean, avatar_bytes, ring_color=frame_col)
        _draw_text(draw, (W // 2, 226), clean.upper(), font=f_name, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (W // 2, 254), f"ELO {elo} ({elo_rank})  •  MATCHES: {stats.get('matches_played', 0)}  •  STREAK: {stats.get('highest_streak', 0)}", font=f_sub, fill=(195, 214, 242), anchor="mm")

        grid = [
            ("RUNS", str(runs), "HIGH SCORE", str(stats.get("highest_score", 0))),
            ("BATTING AVG", str(stats.get("batting_average", 0.0)), "STRIKE RATE", str(stats.get("strike_rate", 0.0))),
            ("4s / 6s", f"{stats.get('fours', 0)} / {stats.get('sixes', 0)}", "50s / 100s", f"{stats.get('fifties', 0)} / {stats.get('hundreds', 0)}"),
            ("WICKETS", str(stats.get("wickets_taken", 0)), "ECONOMY", str(stats.get("economy_rate", 0.0))),
            ("MOTM AWARDS", str(stats.get("motm_awards", 0)), "CUPS WON", str(stats.get("tournament_victories", 0))),
        ]
        for row_idx, (l1, v1, l2, v2) in enumerate(grid):
            ry = 276 + row_idx * 64
            for col_i, (x1, x2, lbl, val) in enumerate(((30, 290, l1, v1), (310, W - 30, l2, v2))):
                cell_outline = frame_col if (row_idx + col_i) % 2 == 0 else (76, 112, 168)
                _draw_card_box(img, [x1, ry, x2, ry + 54], radius=12, fill=(12, 18, 34), outline=cell_outline, width=1, shadow=False, alpha=214)
                _draw_text(draw, (x1 + 14, ry + 7), lbl, font=f_lbl, fill=(170, 194, 226))
                _draw_text(draw, (x1 + 14, ry + 24), val, font=f_val, fill=(255, 222, 85))

        win_pct = min(100.0, max(0.0, float(stats.get("win_percentage", 0.0))))
        b_runs = stats.get("fours", 0) * 4 + stats.get("sixes", 0) * 6
        b_pct = round((b_runs / runs) * 100.0, 1) if runs > 0 else 0.0
        _draw_card_box(img, [30, 598, W - 30, 672], radius=12, fill=(10, 15, 28), outline=frame_col, width=1, shadow=False, alpha=212)
        for by, lbl, pct_val, bar_col in (
            (610, "WIN RATE", win_pct, (52, 211, 153)),
            (644, "BOUNDARY %", min(100.0, b_pct), (250, 204, 21)),
        ):
            _draw_text(draw, (44, by), lbl, font=f_lbl, fill=(195, 214, 240))
            draw.rounded_rectangle([154, by + 2, 488, by + 14], radius=6, fill=(18, 28, 52))
            fill_w = max(6, int(334 * (pct_val / 100.0)))
            draw.rounded_rectangle([154, by + 2, 154 + fill_w, by + 14], radius=6, fill=bar_col)
            _draw_text(draw, (W - 44, by), f"{pct_val:.1f}%", font=f_lbl, fill=bar_col, anchor="ra")

        badges = stats.get("badges", []) or []
        badge_txt = ", ".join(b.replace("_", " ").title() for b in badges[:4]) or "Play matches to unlock badges!"
        _draw_card_box(img, [30, 684, W - 30, 748], radius=12, fill=(18, 16, 36), outline=frame_col, width=1, shadow=False, alpha=218)
        _draw_text(draw, (46, 694), "ACHIEVEMENT BADGES", font=f_lbl, fill=frame_col)
        _draw_text(draw, (46, 716), badge_txt[:52], font=f_sub, fill=(242, 248, 255))
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_champion_card(
        tournament_name: str,
        champion_name: str,
        detail_line: str,
        avatar_bytes: Optional[bytes] = None,
    ) -> bytes:
        """Generates a royal-gold championship trophy poster with vector cups."""
        W, H = 800, 386
        img = _draw_gradient_bg(W, H, theme="royal_gold")
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(17, bold=True)
        f_big = _load_font(34, bold=True)
        f_sub = _load_font(18, bold=False)

        _draw_card_box(img, [18, 16, W - 18, H - 16], radius=20, fill=(11, 14, 28), outline=(250, 204, 21), width=3, shadow=False, alpha=190)
        _draw_card_box(img, [32, 26, W - 32, 66], radius=12, fill=(16, 18, 36), outline=(245, 185, 55), width=1, shadow=False, alpha=218)
        _draw_corner_brackets(draw, W, H, (253, 224, 71), pad=6, arm=14)

        _draw_star(draw, 58, 46, 11, (253, 224, 71))
        _draw_star(draw, W - 58, 46, 11, (253, 224, 71))
        _draw_text(draw, (W // 2, 46), f"{_clean_name(tournament_name, 30).upper()} • CHAMPION", font=f_brand, fill=(253, 224, 71), anchor="mm")

        _draw_trophy_icon(img, 148, 152, scale_px=30, color=(250, 204, 21))
        _draw_trophy_icon(img, W - 148, 152, scale_px=30, color=(250, 204, 21))
        clean_champ = _clean_name(champion_name, 22)
        _draw_avatar_circle(img, draw, W // 2, 152, 52, clean_champ, avatar_bytes, ring_color=(250, 204, 21))
        _draw_text(draw, (W // 2, 236), clean_champ.upper(), font=f_big, fill=(255, 255, 255), anchor="mm")
        _draw_card_box(img, [64, 280, W - 64, 342], radius=14, fill=(14, 48, 36), outline=(52, 211, 153), width=2)
        _draw_text(draw, (W // 2, 311), detail_line[:58], font=f_sub, fill=(242, 255, 248), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_milestone_card(
        player_name: str,
        milestone_title: str,
        detail_line: str,
        avatar_bytes: Optional[bytes] = None,
    ) -> bytes:
        """Generates a crisp fiery ember-surge 50* / 100* / Hat-Trick milestone banner."""
        W, H = 800, 256
        img = _draw_gradient_bg(W, H, theme="ember_surge")
        draw = ImageDraw.Draw(img)
        f_title = _load_font(32, bold=True)
        f_sub = _load_font(20, bold=False)

        _draw_card_box(img, [18, 16, W - 18, H - 16], radius=18, fill=(14, 12, 24), outline=(251, 146, 60), width=3, shadow=False, alpha=198)
        _draw_corner_brackets(draw, W, H, (253, 224, 71), pad=6, arm=14)

        clean = _clean_name(player_name, 20)
        _draw_avatar_circle(img, draw, 108, 128, 50, clean, avatar_bytes, ring_color=(251, 191, 36))
        _draw_badge_pill(draw, 188, 44, "MILESTONE UNLOCKED", fill=(251, 191, 36), text_fill=(15, 20, 35), font_size=12)
        _draw_star(draw, W - 54, 54, 12, (253, 224, 71))
        _draw_text(draw, (188, 86), milestone_title[:32], font=f_title, fill=(255, 255, 255))
        _draw_text(draw, (188, 140), f"{clean} - {detail_line}"[:52], font=f_sub, fill=(134, 239, 172))
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_leaderboard_podium(
        title: str,
        entries: List[dict],
        value_fn: Callable[[dict], str],
    ) -> bytes:
        """Generates a Royal Gold smoked-glass Top-5 Leaderboard Podium JPEG."""
        top = entries[:5]
        W = 800
        H = max(320, 122 + len(top) * 56)
        img = _draw_gradient_bg(W, H, theme="royal_gold")
        draw = ImageDraw.Draw(img)
        f_row = _load_font(19, bold=True)
        f_val = _load_font(18, bold=True)
        f_rank = _load_font(14, bold=True)

        _draw_header(img, draw, W, "JPL CRICKET • PODIUM", title[:30].upper(), accent=(250, 204, 21))

        rank_colors = [(250, 204, 21), (205, 215, 228), (215, 145, 85), (120, 155, 210), (120, 155, 210)]
        if not top:
            _draw_text(draw, (W // 2, H // 2), "No leaderboard records yet!", font=f_row, fill=(200, 215, 240), anchor="mm")
        for idx, item in enumerate(top):
            ry = 76 + idx * 54
            col = rank_colors[idx]
            row_fill = (24, 20, 14) if idx == 0 else (12, 16, 28)
            _draw_card_box(img, [24, ry, W - 24, ry + 44], radius=12, fill=row_fill, outline=col if idx < 3 else (72, 98, 145), width=2 if idx < 3 else 1)
            draw.ellipse([38, ry + 8, 66, ry + 36], fill=col if idx < 3 else (46, 62, 100))
            _draw_text(draw, (52, ry + 22), f"#{idx + 1}", font=f_rank, fill=(15, 20, 35) if idx < 3 else (225, 235, 248), anchor="mm")
            uname = _clean_name(item.get("username", f"Player {item.get('user_id', '')}"), 24)
            _draw_text(draw, (82, ry + 12), uname, font=f_row, fill=(255, 255, 255))
            _draw_text(draw, (W - 44, ry + 12), value_fn(item), font=f_val, fill=(134, 239, 172), anchor="ra")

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
        """Generates a crisp Royal Gold 800x284 Coin Toss Decision graphic."""
        W, H = 800, 284
        img = _draw_gradient_bg(W, H, theme="royal_gold")
        draw = ImageDraw.Draw(img)
        f_brand = _load_font(17, bold=True)
        f_sub = _load_font(16, bold=False)

        _draw_card_box(img, [18, 16, W - 18, H - 16], radius=18, fill=(11, 14, 28), outline=(250, 204, 21), width=3, shadow=False, alpha=196)
        _draw_card_box(img, [32, 24, W - 32, 60], radius=10, fill=(16, 20, 38), outline=(245, 185, 55), width=1, shadow=False, alpha=220)
        _draw_corner_brackets(draw, W, H, (253, 224, 71), pad=6, arm=14)
        _draw_text(draw, (W // 2, 42), f"COIN TOSS • LANDED ON {outcome.upper()}", font=f_brand, fill=(253, 224, 71), anchor="mm")

        w_clean = _clean_name(winner_name, 16)
        l_clean = _clean_name(loser_name or "Opponent", 16)
        _draw_avatar_circle(img, draw, 152, 138, 40, w_clean, winner_avatar, ring_color=(250, 204, 21))
        _draw_badge_pill(draw, 152, 198, f"WON: {w_clean}", fill=(250, 204, 21), text_fill=(15, 20, 35), font_size=12, anchor="mm")

        # 2x supersampled radiant halo + double-ring metallic gold coin
        coin_patch = Image.new("RGBA", (220, 220), (0, 0, 0, 0))
        try:
            cd = ImageDraw.Draw(coin_patch)
            cd.ellipse([10, 10, 210, 210], fill=(245, 180, 45, 48), outline=(245, 180, 45, 110), width=2)
            cd.ellipse([22, 22, 198, 198], fill=(242, 180, 36, 255), outline=(255, 236, 150, 255), width=6)
            cd.ellipse([38, 38, 182, 182], outline=(165, 110, 15, 255), width=4)
            _draw_text(cd, (110, 110), outcome.upper()[:5], font=_load_font(34, bold=True), fill=(15, 20, 35), anchor="mm")
            coin_down = coin_patch.resize((110, 110), Image.Resampling.LANCZOS)
            try:
                img.alpha_composite(coin_down, dest=(W // 2 - 55, 81))
            finally:
                coin_down.close()
        finally:
            coin_patch.close()

        _draw_avatar_circle(img, draw, W - 152, 138, 40, l_clean, loser_avatar, ring_color=(100, 125, 175))
        _draw_text(draw, (W - 152, 198), l_clean, font=f_sub, fill=(200, 216, 242), anchor="mm")

        action = "BAT FIRST" if choice == "bat" else "BOWL FIRST"
        _draw_card_box(img, [170, 222, W - 170, 260], radius=10, fill=(14, 48, 36), outline=(52, 211, 153), width=1, shadow=False, alpha=216)
        _draw_text(draw, (W // 2, 241), f"{w_clean.upper()} ELECTED TO {action}", font=f_brand, fill=(255, 255, 255), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_solo_lobby_card(
        tournament_name: str,
        numbers_label: str = "1 TO 6",
        timer_secs: int = 60,
        countdown_label: str = "02:00",
    ) -> bytes:
        """Generates a crisp Royal Gold Solo Tournament registration banner."""
        W, H = 800, 280
        img = _draw_gradient_bg(W, H, theme="royal_gold")
        draw = ImageDraw.Draw(img)
        f_title = _load_font(32, bold=True)
        f_sub = _load_font(18, bold=False)

        _draw_header(img, draw, W, "JPL CRICKET • SOLO ARENA", "REGISTRATION OPEN", accent=(250, 204, 21), live_dot=True)
        _draw_card_box(img, [24, 72, W - 24, H - 16], radius=16, fill=(11, 14, 28), outline=(250, 204, 21), width=2)
        _draw_text(draw, (W // 2, 114), _clean_name(tournament_name, 26).upper(), font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (W // 2, 158), f"NUMBERS {numbers_label}  •  TURN TIMER {timer_secs}S  •  LAST BATTER STANDING", font=f_sub, fill=(200, 218, 245), anchor="mm")
        _draw_card_box(img, [190, 194, W - 190, 244], radius=12, fill=(14, 48, 36), outline=(52, 211, 153), width=2)
        _draw_text(draw, (W // 2, 219), f"STARTS IN {countdown_label} • TAP REGISTER BELOW", font=_load_font(16, bold=True), fill=(245, 255, 248), anchor="mm")
        return _to_jpeg_bytes(img)
