import io
import math
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from game_engine.models import InningsState, MatchState

_EMOJI_STRIP_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f\u200d]+")
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "assets" / "images" / "templates"
_FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"


def _clean_pillow_text(text: str) -> str:
    """Removes emoji glyphs missing in Linux DejaVuSans so cards never show empty boxes."""
    cleaned = _EMOJI_STRIP_RE.sub("", str(text or ""))
    return re.sub(r"\s{2,}", " ", cleaned).strip()


@lru_cache(maxsize=2)
def _load_base_font(bold: bool = False) -> Optional[ImageFont.ImageFont]:
    """Resolves & opens the TrueType font face once so size variants avoid directory walks."""
    custom = (
        [_FONTS_DIR / "bold.ttf", _FONTS_DIR / "Display-Bold.ttf"]
        if bold
        else [_FONTS_DIR / "regular.ttf", _FONTS_DIR / "Sans-Regular.ttf"]
    )
    candidates = [str(p) for p in custom if p.exists()] + (
        ["arialbd.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold
        else ["arial.ttf", "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, 16)
        except Exception:
            continue
    return None


@lru_cache(maxsize=24)
def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    """Returns a cached TrueType font variant without repeated OS font directory scans."""
    base = _load_base_font(bold)
    if base is not None and hasattr(base, "font_variant"):
        try:
            return base.font_variant(size=size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


class _ScaledDraw:
    """Transparent HiDPI coordinate scaler so all layouts render natively at 720p HD."""

    def __init__(self, img: Image.Image, raw_draw: ImageDraw.ImageDraw, scale: float):
        self._img = img
        self._raw = raw_draw
        self.scale = scale

    def font(self, size: int, bold: bool = False) -> ImageFont.ImageFont:
        return _load_font(max(8, round(size * self.scale)), bold=bold)

    def _p(self, val: float) -> int:
        return round(val * self.scale)

    def _box(self, xy) -> List[int]:
        return [self._p(v) for v in xy]

    def rounded_rectangle(self, xy, radius: float = 0, fill=None, outline=None, width: float = 1):
        self._raw.rounded_rectangle(
            self._box(xy),
            radius=max(1, self._p(radius)) if radius else 0,
            fill=fill,
            outline=outline,
            width=max(1, self._p(width)) if outline is not None else 1,
        )

    def ellipse(self, xy, fill=None, outline=None, width: float = 1):
        self._raw.ellipse(
            self._box(xy),
            fill=fill,
            outline=outline,
            width=max(1, self._p(width)) if outline is not None else 1,
        )

    def line(self, xy, fill=None, width: float = 1):
        pts = [(self._p(px), self._p(py)) for px, py in xy]
        self._raw.line(pts, fill=fill, width=max(1, self._p(width)))

    def polygon(self, xy, fill=None, outline=None, width: float = 1):
        pts = [(self._p(px), self._p(py)) for px, py in xy]
        self._raw.polygon(pts, fill=fill, outline=outline)


def _text_size(draw, text: str, font: ImageFont.ImageFont) -> Tuple[int, int, int, int]:
    """Returns physical (width, height, left_offset, top_offset) via textbbox."""
    raw = getattr(draw, "_raw", draw)
    try:
        l, t, r, b = raw.textbbox((0, 0), text, font=font)
        return max(1, r - l), max(1, b - t), l, t
    except Exception:
        return len(text) * 7, 14, 0, 0


def _draw_text(
    draw,
    xy: Tuple[float, float],
    text: str,
    font: ImageFont.ImageFont,
    fill: Tuple[int, ...],
    anchor: Optional[str] = None,
    shadow: bool = True,
):
    """Draws crisp HiDPI text with subtle 3D depth shadow and pixel-accurate anchoring."""
    safe = _clean_pillow_text(text)
    if not safe:
        return
    raw = getattr(draw, "_raw", draw)
    s = getattr(draw, "scale", 1.0)
    x = round(xy[0] * s)
    y = round(xy[1] * s)
    if anchor in ("ra", "mm"):
        tw, th, loff, toff = _text_size(raw, safe, font)
        if anchor == "ra":
            x = x - tw - loff
        elif anchor == "mm":
            x = x - (tw // 2) - loff
            y = y - (th // 2) - toff
    if shadow and len(fill) >= 3 and max(fill[:3]) > 95:
        off_x = max(1, round(1.2 * s))
        off_y = max(1, round(1.8 * s))
        raw.text((x + off_x, y + off_y), safe, font=font, fill=(3, 6, 16, 170))
    raw.text((x, y), safe, font=font, fill=fill)


def _format_overs(balls: int) -> str:
    return f"{balls // 6}.{balls % 6}"


def _fit_label(text: str, limit: int) -> str:
    """Truncates sanitized labels at clean word boundaries without ugly mid-word slicing."""
    clean = _clean_pillow_text(text)
    if len(clean) <= limit or limit < 4:
        return clean[:max(1, limit)]
    cut = clean[: limit - 3].rstrip(" -|•,:")
    if " " in cut:
        ws = cut.rsplit(" ", 1)[0]
        if len(ws) >= max(4, int(limit * 0.55)):
            cut = ws.rstrip(" -|•,:")
    return (cut or clean[: limit - 3]) + "..."


def _clean_name(name: str, limit: int = 16) -> str:
    clean = _clean_pillow_text((name or "Player").lstrip("@")) or "Player"
    return clean[:limit] + ("..." if len(clean) > limit else "")


_last_render_ts: float = 0.0


def _to_jpeg_bytes(img: Image.Image, quality: int = 88, max_kb: int = 165) -> bytes:
    """Encode 720p image cleanly with 4:4:4 subsampling for sharp text & 3D glass highlights."""
    global _last_render_ts
    _last_render_ts = time.monotonic()
    rgb = img.convert("RGB")
    try:
        with io.BytesIO() as buf:
            rgb.save(buf, format="JPEG", quality=quality, subsampling=0, optimize=False)
            data = buf.getvalue()
        limit = max_kb * 1024
        if len(data) > limit and quality > 80:
            with io.BytesIO() as buf2:
                rgb.save(buf2, format="JPEG", quality=82, subsampling=1, optimize=(max_kb < 80))
                data = buf2.getvalue()
        if len(data) > limit:
            qualities = (78, 66) if max_kb >= 80 else (74, 68, 62)
            for q in qualities:
                with io.BytesIO() as buf3:
                    rgb.save(buf3, format="JPEG", quality=q, subsampling=2, optimize=True)
                    data = buf3.getvalue()
                if len(data) <= limit:
                    break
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


@lru_cache(maxsize=2)
def _cached_bg_surface(width: int, height: int, theme: str) -> Image.Image:
    """Decodes and caches up to 2 sized RGBA backdrops so repeated cards skip JPEG decode."""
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


def _draw_gradient_bg(width: int, height: int, theme: str = "cyber_cyan") -> Image.Image:
    """Returns a fresh copy of the cached RGBA backdrop for smoked-glass compositing."""
    return _cached_bg_surface(width, height, theme).copy()


@lru_cache(maxsize=1)
def _sheen_ramp_strip() -> Image.Image:
    """Precomputed 1x64 exponential Liquid Glass vertical sheen ramp (replaces Python line loops)."""
    strip = Image.new("RGBA", (1, 64), (0, 0, 0, 0))
    px = strip.load()
    for y in range(64):
        t = 1.0 - (y / 64.0)
        a = int(38 * (t ** 2.15))
        px[0, y] = (255, 255, 255, a)
    return strip


@lru_cache(maxsize=12)
def _card_box_mask(bw: int, bh: int, radius: int, inset: int = 0) -> Image.Image:
    """Caches rounded-rectangle alpha masks for frequent card & stat-tile dimensions."""
    mask = Image.new("L", (bw, bh), 0)
    if bw > inset * 2 + 2 and bh > inset * 2 + 2:
        ImageDraw.Draw(mask).rounded_rectangle(
            [inset, inset, bw - 1 - inset, bh - 1 - inset],
            radius=max(3, radius - inset),
            fill=255,
        )
    return mask


@lru_cache(maxsize=8)
def _card_shadow_patch(bw: int, bh: int, squircle_r: int, pad: int, dy: int) -> Image.Image:
    """Caches Gaussian elevation drop shadows for identical card dimensions."""
    sw, sh_h = bw + pad * 2, bh + pad * 2
    tiny_sh = Image.new("RGBA", (max(8, sw // 3), max(8, sh_h // 3)), (0, 0, 0, 0))
    try:
        tsd = ImageDraw.Draw(tiny_sh)
        tsd.rounded_rectangle(
            [pad // 3, (pad + dy) // 3, (sw - pad) // 3, (sh_h - pad + dy + 1) // 3],
            radius=max(3, squircle_r // 3),
            fill=(0, 3, 12, 92),
        )
        blurred = tiny_sh.filter(ImageFilter.GaussianBlur(radius=4))
        try:
            return blurred.resize((sw, sh_h), Image.Resampling.BILINEAR)
        finally:
            blurred.close()
    finally:
        tiny_sh.close()


@lru_cache(maxsize=8)
def _card_chrome_patch(
    bw: int,
    bh: int,
    squircle_r: int,
    outline: Tuple[int, int, int],
    bw_stroke: int,
    s_q: int,
) -> Image.Image:
    """Renders & caches the 3D Liquid Glass dome sheen + Fresnel optical borders."""
    s = s_q / 100.0
    sheen_h = min(max(2, bh - 3), max(8, int(bh * 0.56) - 2))
    sheen_w = max(2, bw - 9)
    clipped_sheen = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    ramp = _sheen_ramp_strip().resize((sheen_w, sheen_h), Image.Resampling.BILINEAR)
    try:
        mask_crop = _card_box_mask(bw, bh, squircle_r, inset=1).crop((4, 2, 4 + sheen_w, 2 + sheen_h))
        try:
            ramp_a = ramp.getchannel("A")
            clipped_a = ImageChops.darker(ramp_a, mask_crop)
            ramp_a.close()
            ramp.putalpha(clipped_a)
            clipped_a.close()
        finally:
            mask_crop.close()
        clipped_sheen.paste(ramp, (4, 2))
    finally:
        ramp.close()

    cd = ImageDraw.Draw(clipped_sheen)
    tint_edge = (min(255, (outline[0] + 255) // 2), min(255, (outline[1] + 255) // 2), min(255, (outline[2] + 255) // 2))
    cd.rounded_rectangle([0, 0, bw - 1, bh - 1], radius=squircle_r, outline=(*tint_edge, 108), width=bw_stroke)
    cd.rounded_rectangle([1, 1, bw - 2, bh - 2], radius=max(3, squircle_r - 1), outline=(255, 255, 255, 86), width=max(1, round(s * 0.8)))
    arc_x1 = min(bw // 5, squircle_r + 2)
    arc_x2 = max(arc_x1 + 10, bw - arc_x1)
    cd.line([(arc_x1, round(s)), (arc_x2, round(s))], fill=(255, 255, 255, 205), width=max(1, round(1.2 * s)))
    cd.line([(arc_x1 + 8, bh - max(2, round(1.5 * s))), (arc_x2 - 8, bh - max(2, round(1.5 * s)))], fill=(255, 255, 255, 52), width=1)
    return clipped_sheen


@lru_cache(maxsize=8)
def _card_slab_patch(
    bw: int,
    bh: int,
    squircle_r: int,
    outline: Tuple[int, int, int],
    lip: int,
    line_w: int,
) -> Image.Image:
    """Renders & caches the 3D lower glass slab thickness lip for card boxes."""
    slab = Image.new("RGBA", (bw, bh + lip), (0, 0, 0, 0))
    sd = ImageDraw.Draw(slab)
    slab_col = (max(4, outline[0] // 4), max(6, outline[1] // 4), max(14, outline[2] // 3), 108)
    sd.rounded_rectangle([1, lip, bw - 2, bh + lip - 1], radius=squircle_r, fill=slab_col, outline=(*outline, 78), width=line_w)
    return slab


def _render_cache_fns():
    return (
        _cached_bg_surface,
        _card_box_mask,
        _card_shadow_patch,
        _card_chrome_patch,
        _card_slab_patch,
        _trophy_icon_patch,
        _ball_sprite_patch,
        _coin_icon_patch,
        _ai_crest_patch,
        _wickets_icon_patch,
        _over_layout_base,
        _player_layout_base,
        _avatar_circle_mask,
        _center_medallion_patch,
    )


def clear_render_caches() -> None:
    """Frees cached PIL backdrop surfaces, masks, shadow, slab, layout, and sprite buffers on idle cleanup."""
    global _last_render_ts
    for fn in _render_cache_fns():
        fn.cache_clear()
    _last_render_ts = 0.0


def clear_idle_render_caches(idle_seconds: float = 45.0) -> bool:
    """Flushes heavy cached PIL surfaces once card rendering has been idle for idle_seconds."""
    if _last_render_ts <= 0.0:
        return False
    if (time.monotonic() - _last_render_ts) >= max(0.0, idle_seconds):
        if any(fn.cache_info().currsize > 0 for fn in _render_cache_fns()):
            clear_render_caches()
            return True
    return False


def _apply_frosted_glass_backdrop(
    base_img: Image.Image,
    x1: int,
    y1: int,
    bw: int,
    bh: int,
    radius: int,
    tint_rgb: Tuple[int, int, int],
    glass_alpha: int,
):
    """Applies silky iOS-style frosted lens blur with tinting & mist computed at 1/3 scale for low CPU/RAM."""
    rx1, ry1 = max(0, x1), max(0, y1)
    rx2, ry2 = min(base_img.width, x1 + bw), min(base_img.height, y1 + bh)
    if rx2 <= rx1 + 4 or ry2 <= ry1 + 4:
        return
    crop = base_img.crop((rx1, ry1, rx2, ry2))
    try:
        cw, ch = crop.size
        tw, th = max(6, cw // 3), max(6, ch // 3)
        crop_rgb = crop.convert("RGB")
        try:
            tiny = crop_rgb.resize((tw, th), Image.Resampling.BILINEAR)
        finally:
            crop_rgb.close()
        try:
            blurred = tiny.filter(ImageFilter.GaussianBlur(radius=3))
            vibrant = ImageEnhance.Color(blurred).enhance(1.18)
            blurred.close()
            lifted = ImageEnhance.Brightness(vibrant).enhance(1.24)
            vibrant.close()

            # Pre-blend uniform scrim + mist (white, a=10) analytically into a single RGB blend
            a1 = min(72, glass_alpha) / 255.0
            a2 = 10.0 / 255.0
            k1 = a1 * (1.0 - a2)
            a_out = a2 + k1
            r_o = round((255.0 * a2 + tint_rgb[0] * k1) / a_out)
            g_o = round((255.0 * a2 + tint_rgb[1] * k1) / a_out)
            b_o = round((255.0 * a2 + tint_rgb[2] * k1) / a_out)
            overlay_sm = Image.new("RGB", (tw, th), (r_o, g_o, b_o))
            try:
                final_sm = Image.blend(lifted, overlay_sm, a_out)
            finally:
                overlay_sm.close()
                lifted.close()
            final_glass = final_sm.resize((cw, ch), Image.Resampling.BILINEAR)
            final_sm.close()
            try:
                base_img.paste(final_glass, (rx1, ry1), _card_box_mask(cw, ch, max(4, radius), inset=0))
            finally:
                final_glass.close()
        finally:
            tiny.close()
    finally:
        crop.close()


def _draw_card_box(
    base_img: Image.Image,
    bounds: List[int],
    radius: int = 14,
    fill: Tuple[int, int, int] = (12, 16, 30),
    outline: Tuple[int, int, int] = (72, 118, 178),
    width: int = 2,
    shadow: bool = True,
    alpha: int = 150,
):
    """Composites a 3D iPhone Liquid Glass squircle with frosted refraction, glass thickness lip & optical rim."""
    s = base_img.info.get("ui_scale", 1.0)
    x1, y1, x2, y2 = (round(v * s) for v in bounds)
    bw = max(8, x2 - x1)
    bh = max(8, y2 - y1)
    squircle_r = min(round(26 * s), max(round(12 * s), round((radius + 4) * s)), bw // 3, bh // 2)
    glass_alpha = max(18, min(68, int(alpha * 0.28)))

    if shadow:
        pad = round(14 * s)
        soft_sh = _card_shadow_patch(bw, bh, squircle_r, pad, round(5 * s))
        base_img.alpha_composite(soft_sh, dest=(max(0, x1 - pad), max(0, y1 - pad)))

    # Physical 3D lower glass slab thickness lip (gives elevated depth below card)
    lip = max(2, round(3.5 * s))
    lip_line_w = max(1, round(s))
    if bw * bh <= 400_000:
        base_img.alpha_composite(_card_slab_patch(bw, bh, squircle_r, outline, lip, lip_line_w), dest=(max(0, x1), max(0, y1)))
    else:
        slab = Image.new("RGBA", (bw, bh + lip), (0, 0, 0, 0))
        try:
            sd = ImageDraw.Draw(slab)
            slab_col = (max(4, outline[0] // 4), max(6, outline[1] // 4), max(14, outline[2] // 3), 108)
            sd.rounded_rectangle([1, lip, bw - 2, bh + lip - 1], radius=squircle_r, fill=slab_col, outline=(*outline, 78), width=lip_line_w)
            base_img.alpha_composite(slab, dest=(max(0, x1), max(0, y1)))
        finally:
            slab.close()

    _apply_frosted_glass_backdrop(base_img, x1, y1, bw, bh, squircle_r, fill, glass_alpha)

    bw_stroke = max(1, round(width * s * 0.8))
    s_q = round(s * 100)
    if bw * bh <= 400_000:
        chrome = _card_chrome_patch(bw, bh, squircle_r, outline, bw_stroke, s_q)
        base_img.alpha_composite(chrome, dest=(max(0, x1), max(0, y1)))
    else:
        sheen_h = min(max(2, bh - 3), max(8, int(bh * 0.56) - 2))
        sheen_w = max(2, bw - 9)
        clipped_sheen = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        try:
            ramp = _sheen_ramp_strip().resize((sheen_w, sheen_h), Image.Resampling.BILINEAR)
            try:
                mask_crop = _card_box_mask(bw, bh, squircle_r, inset=1).crop((4, 2, 4 + sheen_w, 2 + sheen_h))
                try:
                    ramp_a = ramp.getchannel("A")
                    clipped_a = ImageChops.darker(ramp_a, mask_crop)
                    ramp_a.close()
                    ramp.putalpha(clipped_a)
                    clipped_a.close()
                finally:
                    mask_crop.close()
                clipped_sheen.paste(ramp, (4, 2))
            finally:
                ramp.close()
            cd = ImageDraw.Draw(clipped_sheen)
            tint_edge = (min(255, (outline[0] + 255) // 2), min(255, (outline[1] + 255) // 2), min(255, (outline[2] + 255) // 2))
            cd.rounded_rectangle([0, 0, bw - 1, bh - 1], radius=squircle_r, outline=(*tint_edge, 108), width=bw_stroke)
            cd.rounded_rectangle([1, 1, bw - 2, bh - 2], radius=max(3, squircle_r - 1), outline=(255, 255, 255, 86), width=max(1, round(s * 0.8)))
            arc_x1 = min(bw // 5, squircle_r + 2)
            arc_x2 = max(arc_x1 + 10, bw - arc_x1)
            cd.line([(arc_x1, round(s)), (arc_x2, round(s))], fill=(255, 255, 255, 205), width=max(1, round(1.2 * s)))
            cd.line([(arc_x1 + 8, bh - max(2, round(1.5 * s))), (arc_x2 - 8, bh - max(2, round(1.5 * s)))], fill=(255, 255, 255, 52), width=1)
            base_img.alpha_composite(clipped_sheen, dest=(max(0, x1), max(0, y1)))
        finally:
            clipped_sheen.close()


def _init_canvas(W: int, H: int, theme: str, scale: float) -> Tuple[Image.Image, _ScaledDraw]:
    """Creates a native 720p HiDPI canvas with attached _ScaledDraw proxy."""
    img = _draw_gradient_bg(round(W * scale), round(H * scale), theme=theme)
    img.info["ui_scale"] = scale
    return img, _ScaledDraw(img, ImageDraw.Draw(img), scale)


def _tint_rgb(col: Tuple[int, ...], frac: float) -> Tuple[int, int, int]:
    """Mixes an RGB color toward white (frac > 0) or black (frac < 0) without alpha holes."""
    if frac >= 0:
        return (
            min(255, int(col[0] + (255 - col[0]) * frac)),
            min(255, int(col[1] + (255 - col[1]) * frac)),
            min(255, int(col[2] + (255 - col[2]) * frac)),
        )
    k = 1.0 + frac
    return (max(0, int(col[0] * k)), max(0, int(col[1] * k)), max(0, int(col[2] * k)))


def _draw_3d_progress_bar(draw: _ScaledDraw, x1: int, y1: int, x2: int, y2: int, pct: float, bar_col: Tuple[int, int, int]) -> None:
    """Draws a 3D recessed glass trough with a glowing rounded liquid tube & top specular glint."""
    h = max(6, y2 - y1)
    r = h // 2
    draw.rounded_rectangle([x1, y1, x2, y2], radius=r, fill=(8, 12, 26, 200), outline=(255, 255, 255, 56), width=1)
    fill_w = max(h, int((x2 - x1) * min(1.0, max(0.0, pct))))
    fx2 = min(x2, x1 + fill_w)
    draw.rounded_rectangle([x1, y1, fx2, y2], radius=r, fill=(*bar_col, 245))
    if fx2 - x1 > h + 4:
        draw.line([(x1 + r, y1 + 2), (fx2 - r, y1 + 2)], fill=(*_tint_rgb(bar_col, 0.62), 250), width=1)


def _draw_corner_brackets(draw: ImageDraw.ImageDraw, width: int, height: int, color: Tuple[int, int, int], pad: int = 6, arm: int = 14):
    """Minimal delicate specular corner accents matching iOS Liquid Glass framing."""
    soft_col = (min(255, (color[0] + 255) // 2), min(255, (color[1] + 255) // 2), min(255, (color[2] + 255) // 2))
    arm = min(arm, 10)
    for pts in (
        [(pad, pad + arm), (pad, pad), (pad + arm, pad)],
        [(width - pad - arm, pad), (width - pad, pad), (width - pad, pad + arm)],
        [(pad, height - pad - arm), (pad, height - pad), (pad + arm, height - pad)],
        [(width - pad - arm, height - pad), (width - pad, height - pad), (width - pad, height - pad - arm)],
    ):
        draw.line(pts, fill=soft_col, width=1)


def _draw_badge_pill(
    draw,
    x: float,
    y: float,
    text: str,
    fill: Tuple[int, int, int],
    text_fill: Tuple[int, int, int],
    font_size: int = 12,
    anchor: str = "la",
) -> int:
    """Draws a crisp 3D translucent Liquid Glass capsule with drop shadow & top specular highlight."""
    safe = _clean_pillow_text(text)
    s = getattr(draw, "scale", 1.0)
    raw = getattr(draw, "_raw", draw)
    font = draw.font(font_size, bold=True) if hasattr(draw, "font") else _load_font(font_size, bold=True)
    tw_p, th_p, _, _ = _text_size(raw, safe, font)
    pw_p = tw_p + round(20 * s)
    ph_p = th_p + round(10 * s)
    x_p = round(x * s)
    y_p = round(y * s)
    if anchor == "ra":
        px1 = x_p - pw_p
    elif anchor == "mm":
        px1 = x_p - pw_p // 2
    else:
        px1 = x_p
    py1 = y_p - (ph_p // 2 if anchor in ("mm", "ra") else 0)

    r_p = ph_p // 2
    img = getattr(draw, "_img", None)
    if img is not None:
        patch = Image.new("RGBA", (pw_p + 4, ph_p + round(4 * s) + 2), (0, 0, 0, 0))
        try:
            pd = ImageDraw.Draw(patch)
            sh_off = max(2, round(2.5 * s))
            pd.rounded_rectangle([1, sh_off, pw_p + 1, ph_p + sh_off], radius=r_p, fill=(2, 6, 16, 130))
            pd.rounded_rectangle([0, 0, pw_p, ph_p], radius=r_p, fill=(*fill, 232), outline=(255, 255, 255, 185), width=max(1, round(s)))
            # Top 3D pill dome gloss using pre-tinted hue so RGBA replace preserves opacity
            pd.rounded_rectangle([3, 2, pw_p - 3, max(4, ph_p // 2)], radius=max(2, r_p // 2), fill=(*_tint_rgb(fill, 0.28), 232))
            img.alpha_composite(patch, dest=(max(0, px1), max(0, py1)))
        finally:
            patch.close()
    else:
        raw.rounded_rectangle([px1, py1, px1 + pw_p, py1 + ph_p], radius=r_p, fill=fill, outline=(255, 255, 255), width=1)
    # Draw centered label directly in physical coords
    l_tw, l_th, loff, toff = _text_size(raw, safe, font)
    tx = px1 + (pw_p - l_tw) // 2 - loff
    ty = py1 + (ph_p - l_th) // 2 - toff
    if len(text_fill) >= 3 and max(text_fill[:3]) > 140:
        raw.text((tx + 1, ty + 1), safe, font=font, fill=(4, 8, 18, 135))
    raw.text((tx, ty), safe, font=font, fill=text_fill)
    return round(pw_p / s)


def _draw_star(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int, fill: Tuple[int, int, int]):
    pts = []
    for i in range(10):
        angle = -math.pi / 2 + i * math.pi / 5
        rad = r if i % 2 == 0 else r * 0.44
        pts.append((cx + rad * math.cos(angle), cy + rad * math.sin(angle)))
    draw.polygon(pts, fill=fill)


@lru_cache(maxsize=6)
def _trophy_icon_patch(phys_px: int, color: Tuple[int, int, int]) -> Image.Image:
    s = 2
    box = phys_px * 2 * s
    patch = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    try:
        d = ImageDraw.Draw(patch)
        m = box // 2
        r = int(phys_px * 0.52) * s
        d.ellipse([m - 14 * s, m + r + 11 * s, m + 14 * s, m + r + 19 * s], fill=(2, 6, 16, 145))
        d.arc([m - r - 9 * s, m - r + 2 * s, m - r + 7 * s, m + r // 2], 90, 270, fill=(*color, 235), width=3 * s)
        d.arc([m + r - 7 * s, m - r + 2 * s, m + r + 9 * s, m + r // 2], 270, 90, fill=(*color, 235), width=3 * s)
        d.pieslice([m - r, m - r, m + r, m + r], 0, 180, fill=(*color, 250))
        d.rectangle([m - r, m - r, m + r, m], fill=(*color, 250))
        d.rectangle([m + r // 3, m - r, m + r, m], fill=(*_tint_rgb(color, -0.32), 250))
        d.rectangle([m - r + 4 * s, m - r + 3 * s, m - r + 9 * s, m - 2 * s], fill=(*_tint_rgb(color, 0.62), 250))
        d.line([(m - r, m - r), (m + r, m - r)], fill=(255, 250, 200, 245), width=2 * s)
        d.rectangle([m - 3 * s, m + r - 2 * s, m + 3 * s, m + r + 10 * s], fill=(*color, 250))
        d.rounded_rectangle([m - 12 * s, m + r + 9 * s, m + 12 * s, m + r + 15 * s], radius=3 * s, fill=(*color, 250))
        return patch.resize((phys_px * 2, phys_px * 2), Image.Resampling.LANCZOS)
    finally:
        patch.close()


def _draw_trophy_icon(base_img: Image.Image, cx: int, cy: int, scale_px: int = 28, color: Tuple[int, int, int] = (250, 204, 21)):
    """Draws a HiDPI 3D metallic championship trophy emblem with shadow & specular shine."""
    ui_s = base_img.info.get("ui_scale", 1.0)
    cx_p, cy_p = round(cx * ui_s), round(cy * ui_s)
    phys_px = max(12, round(scale_px * ui_s))
    base_img.alpha_composite(_trophy_icon_patch(phys_px, color), dest=(cx_p - phys_px, cy_p - phys_px))


def _draw_header(
    base_img: Image.Image,
    draw,
    width: int,
    left_title: str,
    right_badge: str,
    accent: Tuple[int, int, int] = (245, 190, 55),
    live_dot: bool = False,
):
    """iPhone Dynamic-Island inspired translucent 3D Liquid Glass header capsule."""
    _draw_card_box(base_img, [18, 10, width - 18, 56], radius=22, fill=(14, 20, 38), outline=accent, width=1, shadow=True, alpha=128)
    f_brand = draw.font(17, bold=True) if hasattr(draw, "font") else _load_font(17, bold=True)
    if live_dot:
        draw.ellipse([29, 25, 45, 41], fill=(239, 68, 68, 85))
        draw.ellipse([32, 28, 42, 38], fill=(239, 68, 68))
        draw.ellipse([34, 30, 40, 36], fill=(254, 222, 222))
        text_x = 52
    else:
        draw.rounded_rectangle([32, 23, 36, 43], radius=2, fill=accent)
        text_x = 46
    _draw_text(draw, (text_x, 24), left_title, font=f_brand, fill=(255, 255, 255))
    if right_badge:
        _draw_badge_pill(draw, width - 32, 33, right_badge, fill=(44, 56, 86), text_fill=(245, 250, 255), font_size=12, anchor="ra")


@lru_cache(maxsize=12)
def _avatar_circle_mask(d: int) -> Image.Image:
    """Cached 4x supersampled circular alpha mask for razor-smooth avatar edges."""
    ss_d = max(16, d * 4)
    hi = Image.new("L", (ss_d, ss_d), 0)
    try:
        ImageDraw.Draw(hi).ellipse([2, 2, ss_d - 3, ss_d - 3], fill=255)
        return hi.resize((d, d), Image.Resampling.LANCZOS)
    finally:
        hi.close()


def _draw_avatar_circle(
    base_img: Image.Image,
    draw,
    cx: int,
    cy: int,
    radius: int,
    name: str,
    avatar_bytes: Optional[bytes] = None,
    ring_color: Tuple[int, int, int] = (245, 190, 55),
):
    """Draws a HiDPI 3D raised glass-bezel circular avatar with drop shadow & top sheen."""
    ui_s = base_img.info.get("ui_scale", 1.0)
    cx_p, cy_p = round(cx * ui_s), round(cy * ui_s)
    r_p = max(10, round(radius * ui_s))
    pad_p = round(8 * ui_s)
    patch_r = r_p + pad_p
    ss = 2
    size = patch_r * 2 * ss
    patch = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    try:
        pdraw = ImageDraw.Draw(patch)
        mid = size // 2
        glow_r = r_p * ss + round(6 * ui_s * ss)
        outer_r = r_p * ss + round(3 * ui_s * ss)
        inner_r = r_p * ss
        sh_off = round(3 * ui_s * ss)
        pdraw.ellipse([mid - outer_r - 2, mid - outer_r + sh_off, mid + outer_r + 2, mid + outer_r + sh_off], fill=(2, 5, 14, 155))
        pdraw.ellipse([mid - glow_r, mid - glow_r, mid + glow_r, mid + glow_r], fill=(*ring_color, 72))
        pdraw.ellipse([mid - outer_r, mid - outer_r, mid + outer_r, mid + outer_r], fill=(*ring_color, 255), outline=(255, 255, 255, 175), width=2)
        pdraw.ellipse([mid - inner_r - 2, mid - inner_r - 2, mid + inner_r + 2, mid + inner_r + 2], fill=(10, 14, 28, 255))

        pasted = False
        if avatar_bytes:
            try:
                d = inner_r * 2
                with Image.open(io.BytesIO(avatar_bytes)) as src:
                    av = src.convert("RGBA").resize((d, d), Image.Resampling.LANCZOS)
                    try:
                        patch.paste(av, (mid - inner_r, mid - inner_r), _avatar_circle_mask(d))
                        pasted = True
                    finally:
                        av.close()
            except Exception:
                pass

        if not pasted:
            pdraw.ellipse([mid - inner_r, mid - inner_r, mid + inner_r, mid + inner_r], fill=(20, 32, 66, 255))
            pdraw.pieslice(
                [mid - inner_r + 4, mid - inner_r + 4, mid + inner_r - 4, mid + inner_r // 3],
                180, 360, fill=(38, 56, 102, 255),
            )
            initial = (_clean_name(name, 2)[:1] or "P").upper()
            f_init = _load_font(max(24, int(inner_r * 0.92)), bold=True)
            _draw_text(pdraw, (mid, mid), initial, font=f_init, fill=(255, 232, 135), anchor="mm")

        # Clean inner glass bezel over the crop seam eliminates subpixel aliasing
        seam_w = max(2, round(1.8 * ui_s))
        pdraw.ellipse([mid - inner_r - 1, mid - inner_r - 1, mid + inner_r + 1, mid + inner_r + 1], outline=(12, 18, 34, 210), width=seam_w)
        pdraw.arc([mid - inner_r + 2, mid - inner_r + 2, mid + inner_r - 2, mid + inner_r - 2], 205, 335, fill=(224, 238, 255, 235), width=max(2, round(1.5 * ui_s)))

        down = patch.resize((patch_r * 2, patch_r * 2), Image.Resampling.LANCZOS)
        try:
            base_img.alpha_composite(down, dest=(cx_p - patch_r, cy_p - patch_r))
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


@lru_cache(maxsize=10)
def _ball_sprite_patch(tok: str, ui_s_q: int) -> Image.Image:
    """Caches 2x supersampled downscaled 3D glass ball spheres across tokens (0-6, W)."""
    ui_s = ui_s_q / 100.0
    cell = max(16, round(54 * ui_s))
    if cell % 2:
        cell += 1
    ss = 2
    hi = Image.new("RGBA", (cell * ss, cell * ss), (0, 0, 0, 0))
    try:
        hdraw = ImageDraw.Draw(hi)
        f_ball = _load_font(max(20, round(21 * ui_s * ss)), bold=True)
        r2 = round(20 * ui_s * ss)
        c2 = cell
        bg, fg = _pill_color(tok)
        sh_y = round(4 * ui_s * ss)
        hdraw.ellipse([c2 - r2 - 4, c2 - r2 + sh_y, c2 + r2 + 4, c2 + r2 + sh_y + 4], fill=(2, 5, 14, 175))
        hdraw.ellipse([c2 - r2, c2 - r2, c2 + r2, c2 + r2], fill=(*bg, 245), outline=(255, 255, 255, 165), width=max(2, round(2 * ui_s)))
        hdraw.pieslice([c2 - r2 + 2, c2 - r2 // 3, c2 + r2 - 2, c2 + r2 - 2], 15, 165, fill=(*_tint_rgb(bg, -0.32), 245))
        hdraw.pieslice([c2 - r2 + 5, c2 - r2 + 4, c2 + r2 - 5, c2 + 2], 190, 350, fill=(*_tint_rgb(bg, 0.28), 245))
        gx1, gy1 = c2 - r2 + round(r2 * 0.42), c2 - r2 + round(r2 * 0.24)
        hdraw.ellipse([gx1, gy1, gx1 + round(r2 * 0.55), gy1 + round(r2 * 0.28)], fill=(*_tint_rgb(bg, 0.62), 252))
        _draw_text(hdraw, (c2, c2), tok, font=f_ball, fill=fg, anchor="mm", shadow=(max(fg) > 120))
        return hi.resize((cell, cell), Image.Resampling.LANCZOS)
    finally:
        hi.close()


def _draw_ball_strip(base_img: Image.Image, start_x: int, cy: int, tokens: List[str]):
    """Draws 6 sculpted 3D glossy glass ball spheres with specular highlight hotspots."""
    if not tokens:
        return
    tokens = tokens[-6:]
    ui_s = base_img.info.get("ui_scale", 1.0)
    ui_s_q = round(ui_s * 100)
    step = 54
    cy_p = round(cy * ui_s)
    for idx, raw_tok in enumerate(tokens):
        sprite = _ball_sprite_patch(str(raw_tok).upper(), ui_s_q)
        half = sprite.width // 2
        dx = max(0, round((start_x + idx * step) * ui_s) - half)
        dy = max(0, cy_p - half)
        base_img.alpha_composite(sprite, dest=(dx, dy))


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
    """Draws a native 720p frosted 3D Liquid Glass worm chart."""
    ui_s = base_img.info.get("ui_scale", 1.0)
    px1, py1, px2, py2 = round(x1 * ui_s), round(y1 * ui_s), round(x2 * ui_s), round(y2 * ui_s)
    w, h = px2 - px1, py2 - py1
    _apply_frosted_glass_backdrop(base_img, px1, py1, w, h, round(14 * ui_s), (10, 14, 28), 42)
    hi = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    try:
        hd = ImageDraw.Draw(hi)
        hd.rounded_rectangle([0, 0, w * 2 - 2, h * 2 - 2], radius=round(28 * ui_s), outline=(140, 185, 245, 165), width=3)
        hd.rounded_rectangle([4, 4, w * 2 - 6, h * 2 - 6], radius=round(24 * ui_s), outline=(255, 255, 255, 85), width=2)
        f_sm = _load_font(max(18, round(12 * ui_s * 2)), bold=True)
        l1 = _fit_label(label1, 18)
        l2 = _fit_label(label2, 18)
        _draw_text(hd, (round(18 * ui_s * 2), round(7 * ui_s * 2)), f"WORM PROGRESSION  •  {l1} (Gold) vs {l2} (Cyan)", font=f_sm, fill=(220, 232, 250))

        p1, w1 = _innings_over_points(inn1)
        p2, w2 = _innings_over_points(inn2)
        max_overs = max(len(p1) - 1, len(p2) - 1, 1)
        max_runs = max(max(p1 or [0]), max(p2 or [0]), 10)

        gx1, gy1, gx2, gy2 = round(24 * ui_s * 2), round(28 * ui_s * 2), w * 2 - round(78 * ui_s * 2), h * 2 - round(12 * ui_s * 2)
        gw = max(1, gx2 - gx1)
        gh = max(1, gy2 - gy1)
        for frac in (0.33, 0.66):
            gy = gy1 + int(gh * frac)
            hd.line([(gx1, gy), (gx2, gy)], fill=(255, 255, 255, 38), width=2)
        hd.line([(gx1, gy2), (gx2, gy2)], fill=(255, 255, 255, 115), width=2)
        hd.line([(gx1, gy1), (gx1, gy2)], fill=(255, 255, 255, 95), width=2)

        end_labels: List[Tuple[int, int, str, Tuple[int, int, int]]] = []
        for pts, wk_overs, inn_obj, col in ((p1, w1, inn1, (250, 204, 21)), (p2, w2, inn2, (34, 211, 238))):
            if len(pts) < 2:
                continue
            coords = [
                (gx1 + int((i / max_overs) * gw), gy2 - int((val / max_runs) * gh))
                for i, val in enumerate(pts)
            ]
            area_poly = [(coords[0][0], gy2)] + coords + [(coords[-1][0], gy2)]
            hd.polygon(area_poly, fill=(*col, 42))
            hd.line([(cx, cy + 3) for cx, cy in coords], fill=(0, 0, 0, 120), width=round(4 * ui_s))
            hd.line(coords, fill=(*col, 255), width=round(4 * ui_s))
            r_pt = max(5, round(3.5 * ui_s))
            for cx, cy in coords[1:]:
                hd.ellipse([cx - r_pt, cy - r_pt, cx + r_pt, cy + r_pt], fill=(*col, 255), outline=(255, 255, 255, 175), width=1)
            r_wk = max(7, round(5 * ui_s))
            for wo in wk_overs:
                if wo < len(coords):
                    wx, wy = coords[wo]
                    hd.ellipse([wx - r_wk, wy - r_wk, wx + r_wk, wy + r_wk], fill=(239, 68, 68, 255), outline=(255, 255, 255, 255), width=3)
            if inn_obj is not None:
                end_labels.append((coords[-1][0] + round(10 * ui_s * 2), coords[-1][1], f"{inn_obj.runs}/{inn_obj.wickets}", col))

        if len(end_labels) == 2 and abs(end_labels[0][0] - end_labels[1][0]) < round(52 * ui_s * 2):
            min_sep = round(14 * ui_s * 2)
            if abs(end_labels[0][1] - end_labels[1][1]) < min_sep:
                end_labels[0] = (end_labels[0][0], max(gy1 + 4, end_labels[0][1] - min_sep // 2), end_labels[0][2], end_labels[0][3])
                end_labels[1] = (end_labels[1][0], min(gy2 - 4, end_labels[1][1] + min_sep // 2), end_labels[1][2], end_labels[1][3])
        f_end = _load_font(max(18, round(11 * ui_s * 2)), bold=True)
        for lx, ly, ltxt, lcol in end_labels:
            _draw_text(hd, (lx, ly), ltxt, font=f_end, fill=lcol, anchor="lm")

        down = hi.resize((w, h), Image.Resampling.LANCZOS)
        try:
            base_img.alpha_composite(down, dest=(px1, py1))
        finally:
            down.close()
    finally:
        hi.close()


@lru_cache(maxsize=4)
def _coin_icon_patch(phys_sz: int, label: str, ui_s_q: int) -> Image.Image:
    ui_s = ui_s_q / 100.0
    box = phys_sz * 2
    patch = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    try:
        cd = ImageDraw.Draw(patch)
        m = box // 2
        r_halo = round(box * 0.455)
        r_coin = round(box * 0.40)
        r_inner = round(box * 0.325)
        cd.ellipse([m - r_coin, m - r_coin + round(8 * ui_s), m + r_coin, m + r_coin + round(8 * ui_s)], fill=(2, 5, 14, 165))
        cd.ellipse([m - r_halo, m - r_halo, m + r_halo, m + r_halo], fill=(245, 180, 45, 55), outline=(255, 224, 110, 120), width=max(2, round(2 * ui_s)))
        cd.ellipse([m - r_coin, m - r_coin, m + r_coin, m + r_coin], fill=(242, 180, 36, 255), outline=(255, 244, 175, 255), width=max(4, round(4 * ui_s)))
        cd.pieslice([m - r_coin + 6, m - r_coin + 6, m + r_coin - 6, m + 12], 185, 355, fill=(*_tint_rgb((242, 180, 36), 0.36), 255))
        cd.ellipse([m - r_inner, m - r_inner, m + r_inner, m + r_inner], outline=(165, 110, 15, 255), width=max(3, round(3 * ui_s)))
        _draw_text(cd, (m, m), label, font=_load_font(max(24, round(22 * ui_s * 2)), bold=True), fill=(15, 20, 35), anchor="mm", shadow=False)
        return patch.resize((phys_sz, phys_sz), Image.Resampling.LANCZOS)
    finally:
        patch.close()


def _draw_3d_coin(base_img: Image.Image, center_x: int, top_y: int, outcome: str) -> None:
    """Draws a crisp HiDPI 3D metallic gold coin with outer halo, milled edge & dome highlight."""
    ui_s = base_img.info.get("ui_scale", 1.0)
    phys_sz = round(110 * ui_s)
    coin_down = _coin_icon_patch(phys_sz, outcome.upper()[:5], round(ui_s * 100))
    base_img.alpha_composite(coin_down, dest=(round(center_x * ui_s) - phys_sz // 2, round(top_y * ui_s)))


@lru_cache(maxsize=4)
def _ai_crest_patch(r_p: int, pad_p: int, ui_s_q: int) -> Image.Image:
    ui_s = ui_s_q / 100.0
    pr = r_p + pad_p
    ss = 2
    box = pr * 2 * ss
    patch = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    try:
        d = ImageDraw.Draw(patch)
        m = box // 2
        r2 = r_p * ss
        sh = round(4 * ui_s * ss)
        d.ellipse([m - r2 - 4, m - r2 + sh, m + r2 + 4, m + r2 + sh], fill=(2, 6, 16, 160))
        d.ellipse([m - r2 - 8, m - r2 - 8, m + r2 + 8, m + r2 + 8], fill=(34, 211, 238, 60))
        d.ellipse([m - r2, m - r2, m + r2, m + r2], fill=(10, 22, 46, 255), outline=(56, 232, 248, 255), width=max(3, round(3 * ui_s)))
        d.pieslice([m - r2 + 6, m - r2 + 5, m + r2 - 6, m + r2 // 3], 185, 355, fill=(28, 56, 98, 255))
        vw, vh = round(r2 * 1.18), round(r2 * 0.42)
        d.rounded_rectangle([m - vw // 2, m - vh // 2 + 2, m + vw // 2, m + vh // 2 + 2], radius=max(6, vh // 2), fill=(6, 12, 28, 255), outline=(34, 211, 238, 255), width=max(2, round(2 * ui_s)))
        eye_r = max(5, round(vh * 0.30))
        eye_dx = round(vw * 0.25)
        for ex in (m - eye_dx, m + eye_dx):
            d.ellipse([ex - eye_r - 4, m - eye_r - 2, ex + eye_r + 4, m + eye_r + 6], fill=(34, 211, 238, 95))
            d.ellipse([ex - eye_r, m - eye_r + 2, ex + eye_r, m + eye_r + 2], fill=(125, 249, 255, 255))
        d.line([(m, m - r2 + 4), (m, m - vh // 2 - 4)], fill=(56, 232, 248, 240), width=max(2, round(2 * ui_s)))
        d.ellipse([m - 6, m - r2 + 6, m + 6, m - r2 + 18], fill=(250, 204, 21, 255))
        return patch.resize((pr * 2, pr * 2), Image.Resampling.LANCZOS)
    finally:
        patch.close()


def _draw_ai_crest(base_img: Image.Image, cx: int, cy: int, radius: int = 42) -> None:
    """Draws a crisp HiDPI 3D cyber-cyan holographic AI visor shield emblem."""
    ui_s = base_img.info.get("ui_scale", 1.0)
    r_p = max(16, round(radius * ui_s))
    pad_p = round(10 * ui_s)
    pr = r_p + pad_p
    down = _ai_crest_patch(r_p, pad_p, round(ui_s * 100))
    base_img.alpha_composite(down, dest=(round(cx * ui_s) - pr, round(cy * ui_s) - pr))


@lru_cache(maxsize=4)
def _wickets_icon_patch(phys: int, color: Tuple[int, int, int]) -> Image.Image:
    box = phys * 4
    patch = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    try:
        d = ImageDraw.Draw(patch)
        m = box // 2
        stump_h = round(phys * 1.45)
        stump_w = max(5, round(phys * 0.17))
        gap = round(phys * 0.34)
        top_y = m - stump_h // 2 + round(phys * 0.15)
        bot_y = top_y + stump_h
        d.ellipse([m - gap - stump_w * 2, bot_y - 4, m + gap + stump_w * 2, bot_y + 10], fill=(2, 6, 16, 155))
        for idx, offset in enumerate((-gap, 0, gap)):
            tilt = -6 if idx == 0 else (10 if idx == 2 else 0)
            x0, x1 = m + offset - stump_w // 2, m + offset + stump_w // 2
            d.polygon(
                [(x0 + tilt, top_y), (x1 + tilt, top_y), (x1, bot_y), (x0, bot_y)],
                fill=(*color, 252),
                outline=(*_tint_rgb(color, 0.55), 255),
            )
        for bx, by, ang_dy in ((m - gap // 2 - 4, top_y - 16, -8), (m + gap // 2 + 8, top_y - 22, 10)):
            d.line([(bx - 12, by), (bx + 12, by + ang_dy)], fill=(253, 224, 71, 255), width=max(4, stump_w))
        return patch.resize((phys * 2, phys * 2), Image.Resampling.LANCZOS)
    finally:
        patch.close()


def _draw_wickets_icon(base_img: Image.Image, cx: int, cy: int, scale_px: int = 34, color: Tuple[int, int, int] = (248, 113, 113)) -> None:
    """Draws HiDPI 3D shattered cricket stumps with flying tumbling bails."""
    ui_s = base_img.info.get("ui_scale", 1.0)
    phys = max(20, round(scale_px * ui_s))
    base_img.alpha_composite(_wickets_icon_patch(phys, color), dest=(round(cx * ui_s) - phys, round(cy * ui_s) - phys))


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


_HD_LANDSCAPE_SCALE = 1.6  # 800 logical -> 1280px native 720p HD width
_HD_PORTRAIT_SCALE = 1.4   # 600x780 logical -> 840x1092 native HD portrait


@lru_cache(maxsize=16)
def _center_medallion_patch(r_p: int, pad_p: int, label: str, ring_col: Tuple[int, int, int], font_size: int, ui_s_q: int) -> Image.Image:
    ui_s = ui_s_q / 100.0
    pr = r_p + pad_p
    ss = 2
    box = pr * 2 * ss
    patch = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    try:
        md = ImageDraw.Draw(patch)
        m = box // 2
        r2 = r_p * ss
        sh = round(5 * ui_s * ss)
        halo_pad = round(6 * ui_s * ss)

        md.ellipse([m - r2, m - r2 + sh, m + r2, m + r2 + sh], fill=(2, 5, 14, 165))
        md.ellipse([m - r2 - halo_pad, m - r2 - halo_pad, m + r2 + halo_pad, m + r2 + halo_pad], outline=(*ring_col, 98), width=max(3, round(2 * ui_s * ss)))
        md.ellipse([m - r2, m - r2, m + r2, m + r2], fill=(14, 19, 36, 238))

        # Smooth clipped radial-like glass sheen fading cleanly toward center (no hard oval cutoff)
        d_sheen = (r2 - 4) * 2
        sheen_layer = Image.new("RGBA", (d_sheen, d_sheen), (0, 0, 0, 0))
        try:
            ramp = _sheen_ramp_strip().resize((d_sheen, max(2, d_sheen // 2)), Image.Resampling.BILINEAR)
            try:
                sheen_layer.paste(ramp, (0, 0))
            finally:
                ramp.close()
            c_mask = _avatar_circle_mask(d_sheen)
            sa = sheen_layer.getchannel("A")
            clipped_a = ImageChops.darker(sa, c_mask)
            sa.close()
            sheen_layer.putalpha(clipped_a)
            clipped_a.close()
            patch.alpha_composite(sheen_layer, dest=(m - r2 + 4, m - r2 + 4))
        finally:
            sheen_layer.close()

        md.ellipse([m - r2, m - r2, m + r2, m + r2], outline=(*ring_col, 255), width=max(4, round(2.6 * ui_s * ss)))
        md.arc([m - r2 + 8, m - r2 + 8, m + r2 - 8, m + r2 - 8], 200, 340, fill=(255, 255, 255, 185), width=max(2, round(1.5 * ui_s * ss)))
        f_lbl = _load_font(max(20, round(font_size * ui_s * ss)), bold=True)
        _draw_text(md, (m, m), label, font=f_lbl, fill=ring_col, anchor="mm")
        return patch.resize((pr * 2, pr * 2), Image.Resampling.LANCZOS)
    finally:
        patch.close()


def _draw_center_medallion(
    draw: _ScaledDraw,
    cx: int,
    cy: int,
    label: str,
    ring_col: Tuple[int, int, int] = (250, 204, 21),
    font_size: int = 32,
    y_top: int = 82,
    y_bot: int = 282,
    r: int = 42,
) -> None:
    """Draws a smooth supersampled 3D Liquid Glass orb & energy divider for split clash cards."""
    draw.line([(cx, y_top), (cx, cy - r - 6)], fill=ring_col, width=2)
    draw.line([(cx, cy + r + 6), (cx, y_bot)], fill=ring_col, width=2)
    base_img = getattr(draw, "_img", None)
    if base_img is not None:
        ui_s = base_img.info.get("ui_scale", 1.0)
        r_p = max(16, round(r * ui_s))
        pad_p = round(10 * ui_s)
        pr = r_p + pad_p
        patch = _center_medallion_patch(r_p, pad_p, label, ring_col, font_size, round(ui_s * 100))
        base_img.alpha_composite(patch, dest=(round(cx * ui_s) - pr, round(cy * ui_s) - pr))
        return
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(16, 20, 38, 232), outline=ring_col, width=3)
    _draw_text(draw, (cx, cy), label, font=draw.font(font_size, bold=True), fill=ring_col, anchor="mm")


def _clone_layout_canvas(base_img: Image.Image, scale: float) -> Tuple[Image.Image, _ScaledDraw]:
    """Copy a pre-baked static layout surface and bind a fresh `_ScaledDraw` context."""
    img = base_img.copy()
    img.info["ui_scale"] = scale
    return img, _ScaledDraw(img, ImageDraw.Draw(img), scale)


@lru_cache(maxsize=2)
def _over_layout_base(
    theme: str,
    card_outline: Tuple[int, int, int],
    hl_col: Tuple[int, int, int],
) -> Image.Image:
    """Pre-bake static frosted-glass boxes and static labels for over summary cards."""
    W, H = 800, 416
    img, draw = _init_canvas(W, H, theme=theme, scale=_HD_LANDSCAPE_SCALE)
    _draw_card_box(img, [24, 70, W - 24, 206], radius=16, fill=(12, 16, 28), outline=card_outline, width=2)
    _draw_card_box(img, [24, 214, W - 24, 272], radius=12, fill=(10, 14, 26), outline=(76, 98, 142), width=1, shadow=False, alpha=145)
    _draw_text(draw, (40, 233), "THIS OVER:", font=draw.font(18, bold=True), fill=(210, 224, 245))
    _draw_card_box(img, [24, 282, W - 24, 374], radius=14, fill=(14, 26, 36), outline=hl_col, width=2)
    return img


_PLAYER_GRID_LABELS: Tuple[Tuple[str, str], ...] = (
    ("RUNS", "HIGH SCORE"),
    ("BATTING AVG", "STRIKE RATE"),
    ("4s / 6s", "50s / 100s"),
    ("WICKETS", "ECONOMY"),
    ("MOTM AWARDS", "CUPS WON"),
)


@lru_cache(maxsize=2)
def _player_layout_base(
    tier: str,
    frame_col: Tuple[int, int, int],
    portrait_theme: str,
) -> Image.Image:
    """Pre-bake all 14 frosted-glass boxes, brackets, stars, tier badge, and static labels for career cards."""
    W, H = 600, 780
    img, draw = _init_canvas(W, H, theme=portrait_theme, scale=_HD_PORTRAIT_SCALE)
    f_brand = draw.font(16, bold=True)
    f_lbl = draw.font(13, bold=True)

    _draw_card_box(img, [16, 16, W - 16, H - 16], radius=22, fill=(9, 13, 24), outline=frame_col, width=3, shadow=False, alpha=84)
    _draw_card_box(img, [30, 28, W - 30, 72], radius=12, fill=(12, 18, 34), outline=frame_col, width=1, shadow=True, alpha=148)
    _draw_corner_brackets(draw, W, H, frame_col, pad=6, arm=14)
    _draw_text(draw, (46, 42), "JPL CRICKET • CAREER CARD", font=f_brand, fill=frame_col)
    _draw_badge_pill(draw, W - 44, 50, tier, fill=frame_col, text_fill=(15, 20, 35), font_size=13, anchor="ra")
    if tier == "LEGEND":
        _draw_star(draw, 54, 114, 11, frame_col)
        _draw_star(draw, W - 54, 114, 11, frame_col)

    for row_idx, (l1, l2) in enumerate(_PLAYER_GRID_LABELS):
        ry = 276 + row_idx * 64
        for col_i, (x1, x2, lbl) in enumerate(((30, 290, l1), (310, W - 30, l2))):
            cell_outline = frame_col if (row_idx + col_i) % 2 == 0 else (76, 112, 168)
            _draw_card_box(img, [x1, ry, x2, ry + 54], radius=12, fill=(12, 18, 34), outline=cell_outline, width=1, shadow=True, alpha=145)
            _draw_text(draw, (x1 + 14, ry + 7), lbl, font=f_lbl, fill=(170, 194, 226))

    _draw_card_box(img, [30, 598, W - 30, 672], radius=12, fill=(10, 15, 28), outline=frame_col, width=1, shadow=True, alpha=145)
    _draw_text(draw, (44, 610), "WIN RATE", font=f_lbl, fill=(195, 214, 240))
    _draw_text(draw, (44, 644), "BOUNDARY %", font=f_lbl, fill=(195, 214, 240))

    _draw_card_box(img, [30, 684, W - 30, 748], radius=12, fill=(18, 16, 36), outline=frame_col, width=1, shadow=True, alpha=148)
    _draw_text(draw, (46, 694), "ACHIEVEMENT BADGES", font=f_lbl, fill=frame_col)
    return img


class ScoreboardImageGenerator:
    """Renders native 720p 3D iPhone Liquid Glass broadcast JPEGs over multi-theme templates."""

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

        hl_col = (248, 113, 113) if has_wicket else ((250, 204, 21) if over_runs >= 18 else (52, 211, 153))
        img, draw = _clone_layout_canvas(_over_layout_base(theme, card_outline, hl_col), _HD_LANDSCAPE_SCALE)

        f_title = draw.font(24, bold=True)
        f_score = draw.font(42, bold=True)
        f_sub = draw.font(18, bold=False)
        f_small = draw.font(14, bold=False)

        over_num = max(1, match.solo_completed_overs if match.is_solo_rotation else (innings.balls // 6))
        inn_team = match.team1_name if innings.innings_num == 1 else match.team2_name
        inn_label = f"{_fit_label(inn_team.upper(), 16)} | INN {innings.innings_num}" if inn_team else f"INN {innings.innings_num}"
        default_hdr = f"OVER {over_num} | SOLO" if match.is_solo_rotation else f"OVER {over_num} | {inn_label}"
        _draw_header(img, draw, W, "JPL CRICKET", title_override or default_hdr, accent=accent, live_dot=True)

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
            _draw_3d_progress_bar(draw, 42, 164, 340, 176, pct, bar_col)
            chase_txt = f"Need {need} off {rem}b (RRR {rrr:.2f})" if match.max_balls > 0 else f"Target {innings.target} • Need {need}"
            _draw_text(draw, (356, 161), chase_txt, font=f_small, fill=bar_col)
        else:
            proj = int(round(crr * (match.max_balls / 6.0))) if match.max_balls > 0 else 0
            proj_txt = f"  •  PROJ {proj}" if proj > 0 else ""
            _draw_text(draw, (44, 162), f"4s: {innings.fours}  •  6s: {innings.sixes}{proj_txt}", font=f_small, fill=(180, 204, 236))

        _draw_ball_strip(img, 175, 243, last_balls)

        hl_title, hl_detail = _over_highlight(innings, match)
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
        img, draw = _init_canvas(W, H, theme=theme, scale=_HD_LANDSCAPE_SCALE)

        f_title = draw.font(21, bold=True)
        f_score = draw.font(34, bold=True)
        f_sub = draw.font(16, bold=False)
        f_bold = draw.font(18, bold=True)
        f_small = draw.font(14, bold=False)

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
            t1_tag = f"{_fit_label(match.team1_name.upper(), 16)} | 1ST" if match.team1_name else "1ST INNINGS"
            t2_tag = f"{_fit_label(match.team2_name.upper(), 16)} | 2ND" if match.team2_name else "2ND INNINGS"
            boxes = [
                (24, y_cursor, 388, y_cursor + 164, t1_tag, match.first_innings, (248, 113, 113)),
                (412, y_cursor, W - 24, y_cursor + 164, t2_tag, match.second_innings, (251, 191, 36)),
            ]
            for x1, y1, x2, y2, tag, inn, team_stripe in boxes:
                is_win = bool(inn and match.winner_id and inn.batsman_id == match.winner_id)
                _draw_card_box(img, [x1, y1, x2, y2], radius=16, fill=(14, 12, 24), outline=(250, 204, 21) if is_win else team_stripe, width=3 if is_win else 2)
                draw.rounded_rectangle([x1 + 4, y1 + 16, x1 + 9, y2 - 16], radius=3, fill=team_stripe)
                _draw_badge_pill(
                    draw, x1 + 20, y1 + 12,
                    f"WIN | {tag}" if is_win else tag,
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
        """Generates a crisp 720p split crimson-vs-sapphire 3D Liquid Glass VS clash poster."""
        avatars = avatars or {}
        W, H = 800, 386
        img, draw = _init_canvas(W, H, theme="vs_clash", scale=_HD_LANDSCAPE_SCALE)
        f_brand = draw.font(17, bold=True)
        f_title = draw.font(22, bold=True)
        f_sub = draw.font(16, bold=False)

        _draw_header(img, draw, W, "JPL CRICKET", _fit_label(f"MATCHDAY | {match.round_name.upper()}", 30), accent=(250, 204, 21))

        p1 = _clean_name(match.team1_name or match.player1_username, 18)
        p2 = _clean_name(match.team2_name or match.player2_username, 18)
        _draw_card_box(img, [24, 74, 344, 290], radius=16, fill=(18, 10, 20), outline=(248, 113, 113), width=2)
        _draw_card_box(img, [456, 74, W - 24, 290], radius=16, fill=(10, 16, 32), outline=(56, 189, 248), width=2)

        p1_is_bat = (match.current_batsman_id == match.player1_id)
        _draw_avatar_circle(img, draw, 184, 144, 42, p1, avatars.get(match.player1_id), ring_color=(248, 113, 113))
        _draw_text(draw, (184, 212), p1, font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (184, 248), f"{'BAT 1ST' if p1_is_bat else 'BOWL 1ST'}: {_clean_name(match.player1_username, 14)}", font=f_sub, fill=(134, 239, 172) if p1_is_bat else (186, 220, 255), anchor="mm")

        _draw_center_medallion(draw, W // 2, 182, "VS", ring_col=(250, 204, 21), font_size=32)

        _draw_avatar_circle(img, draw, 616, 144, 42, p2, avatars.get(match.player2_id), ring_color=(56, 189, 248))
        _draw_text(draw, (616, 212), p2, font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (616, 248), f"{'BOWL 1ST' if p1_is_bat else 'BAT 1ST'}: {_clean_name(match.player2_username, 14)}", font=f_sub, fill=(186, 220, 255) if p1_is_bat else (134, 239, 172), anchor="mm")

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
        """Generates a crisp 720p 2-column 3D Liquid Glass Playing Squads card."""
        max_rows = max(len(team_a), len(team_b), 1)
        W = 800
        H = min(760, 216 + max_rows * 34)
        img, draw = _init_canvas(W, H, theme="vs_clash", scale=_HD_LANDSCAPE_SCALE)
        f_title = draw.font(20, bold=True)
        f_sub = draw.font(16, bold=False)
        f_sm = draw.font(14, bold=True)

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
        """Generates a crisp HiDPI 3D Liquid Glass IPL/FIFA Career Trading Card."""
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

        img, draw = _clone_layout_canvas(_player_layout_base(tier, frame_col, portrait_theme), _HD_PORTRAIT_SCALE)
        f_name = draw.font(26, bold=True)
        f_val = draw.font(22, bold=True)
        f_lbl = draw.font(13, bold=True)
        f_sub = draw.font(15, bold=False)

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

        values_grid = (
            (str(runs), str(stats.get("highest_score", 0))),
            (str(stats.get("batting_average", 0.0)), str(stats.get("strike_rate", 0.0))),
            (f"{stats.get('fours', 0)} / {stats.get('sixes', 0)}", f"{stats.get('fifties', 0)} / {stats.get('hundreds', 0)}"),
            (str(stats.get("wickets_taken", 0)), str(stats.get("economy_rate", 0.0))),
            (str(stats.get("motm_awards", 0)), str(stats.get("tournament_victories", 0))),
        )
        for row_idx, (v1, v2) in enumerate(values_grid):
            ry = 276 + row_idx * 64
            _draw_text(draw, (44, ry + 24), v1, font=f_val, fill=(255, 222, 85))
            _draw_text(draw, (324, ry + 24), v2, font=f_val, fill=(255, 222, 85))

        win_pct = min(100.0, max(0.0, float(stats.get("win_percentage", 0.0))))
        b_runs = stats.get("fours", 0) * 4 + stats.get("sixes", 0) * 6
        b_pct = round((b_runs / runs) * 100.0, 1) if runs > 0 else 0.0
        for by, pct_val, bar_col in (
            (610, win_pct, (52, 211, 153)),
            (644, min(100.0, b_pct), (250, 204, 21)),
        ):
            _draw_3d_progress_bar(draw, 154, by + 2, 488, by + 14, pct_val / 100.0, bar_col)
            _draw_text(draw, (W - 44, by), f"{pct_val:.1f}%", font=f_lbl, fill=bar_col, anchor="ra")

        badges = stats.get("badges", []) or []
        badge_txt = ", ".join(b.replace("_", " ").title() for b in badges[:4]) or "Play matches to unlock badges!"
        _draw_text(draw, (46, 716), badge_txt[:52], font=f_sub, fill=(242, 248, 255))
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_champion_card(
        tournament_name: str,
        champion_name: str,
        detail_line: str,
        avatar_bytes: Optional[bytes] = None,
    ) -> bytes:
        """Generates a 720p royal-gold 3D Liquid Glass championship trophy poster."""
        W, H = 800, 386
        img, draw = _init_canvas(W, H, theme="royal_gold", scale=_HD_LANDSCAPE_SCALE)
        f_brand = draw.font(17, bold=True)
        f_big = draw.font(34, bold=True)
        f_sub = draw.font(18, bold=False)

        _draw_card_box(img, [18, 16, W - 18, H - 16], radius=20, fill=(11, 14, 28), outline=(250, 204, 21), width=3, shadow=False, alpha=84)
        _draw_card_box(img, [32, 26, W - 32, 66], radius=12, fill=(16, 18, 36), outline=(245, 185, 55), width=1, shadow=True, alpha=148)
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
        """Generates a crisp 720p ember-surge 3D Liquid Glass milestone banner."""
        W, H = 800, 256
        img, draw = _init_canvas(W, H, theme="ember_surge", scale=_HD_LANDSCAPE_SCALE)
        f_title = draw.font(32, bold=True)
        f_sub = draw.font(20, bold=False)

        _draw_card_box(img, [18, 16, W - 18, H - 16], radius=18, fill=(14, 12, 24), outline=(251, 146, 60), width=3, shadow=True, alpha=132)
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
        avatars: Optional[Dict[int, Optional[bytes]]] = None,
    ) -> bytes:
        """Generates a 720p Royal Gold 3D Liquid Glass Top-5 Leaderboard Podium JPEG."""
        avatars = avatars or {}
        top = entries[:5]
        W = 800
        H = max(320, 122 + len(top) * 56)
        img, draw = _init_canvas(W, H, theme="royal_gold", scale=_HD_LANDSCAPE_SCALE)
        f_row = draw.font(19, bold=True)
        f_val = draw.font(18, bold=True)
        f_rank = draw.font(14, bold=True)

        _draw_header(img, draw, W, "JPL CRICKET • PODIUM", title[:30].upper(), accent=(250, 204, 21))

        rank_colors = [(250, 204, 21), (205, 215, 228), (215, 145, 85), (120, 155, 210), (120, 155, 210)]
        if not top:
            _draw_text(draw, (W // 2, H // 2), "No leaderboard records yet!", font=f_row, fill=(200, 215, 240), anchor="mm")
        for idx, item in enumerate(top):
            ry = 76 + idx * 54
            col = rank_colors[idx]
            row_fill = (24, 20, 14) if idx == 0 else (12, 16, 28)
            _draw_card_box(img, [24, ry, W - 24, ry + 44], radius=12, fill=row_fill, outline=col if idx < 3 else (72, 98, 145), width=2 if idx < 3 else 1)
            draw.ellipse([39, ry + 10, 67, ry + 38], fill=(2, 6, 16, 130))
            draw.ellipse([38, ry + 8, 66, ry + 36], fill=col if idx < 3 else (46, 62, 100), outline=(255, 255, 255, 170), width=1)
            _draw_text(draw, (52, ry + 22), f"#{idx + 1}", font=f_rank, fill=(15, 20, 35) if idx < 3 else (225, 235, 248), anchor="mm", shadow=idx >= 3)
            uid = int(item.get("user_id") or 0)
            uname = _clean_name(item.get("username", f"Player {uid}"), 22)
            _draw_avatar_circle(img, draw, 94, ry + 22, 15, uname, avatars.get(uid), ring_color=col if idx < 3 else (75, 105, 155))
            _draw_text(draw, (122, ry + 12), uname, font=f_row, fill=(255, 255, 255))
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
        """Generates a crisp 720p Royal Gold 3D Coin Toss Decision graphic."""
        W, H = 800, 284
        img, draw = _init_canvas(W, H, theme="royal_gold", scale=_HD_LANDSCAPE_SCALE)
        f_brand = draw.font(17, bold=True)
        f_sub = draw.font(16, bold=False)

        _draw_card_box(img, [18, 16, W - 18, H - 16], radius=18, fill=(11, 14, 28), outline=(250, 204, 21), width=3, shadow=False, alpha=84)
        _draw_card_box(img, [32, 24, W - 32, 60], radius=10, fill=(16, 20, 38), outline=(245, 185, 55), width=1, shadow=True, alpha=148)
        _draw_corner_brackets(draw, W, H, (253, 224, 71), pad=6, arm=14)
        _draw_text(draw, (W // 2, 42), f"COIN TOSS • LANDED ON {outcome.upper()}", font=f_brand, fill=(253, 224, 71), anchor="mm")

        w_clean = _clean_name(winner_name, 16)
        l_clean = _clean_name(loser_name or "Opponent", 16)
        _draw_avatar_circle(img, draw, 152, 138, 40, w_clean, winner_avatar, ring_color=(250, 204, 21))
        _draw_badge_pill(draw, 152, 198, f"WON: {w_clean}", fill=(250, 204, 21), text_fill=(15, 20, 35), font_size=12, anchor="mm")

        _draw_3d_coin(img, W // 2, 81, outcome)

        _draw_avatar_circle(img, draw, W - 152, 138, 40, l_clean, loser_avatar, ring_color=(100, 125, 175))
        _draw_text(draw, (W - 152, 198), l_clean, font=f_sub, fill=(200, 216, 242), anchor="mm")

        action = "BAT FIRST" if choice == "bat" else "BOWL FIRST"
        _draw_card_box(img, [170, 222, W - 170, 260], radius=10, fill=(14, 48, 36), outline=(52, 211, 153), width=1, shadow=True, alpha=148)
        _draw_text(draw, (W // 2, 241), f"{w_clean.upper()} ELECTED TO {action}", font=f_brand, fill=(255, 255, 255), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_solo_lobby_card(
        tournament_name: str,
        numbers_label: str = "1 TO 6",
        timer_secs: int = 60,
        countdown_label: str = "02:00",
    ) -> bytes:
        """Generates a crisp 720p Royal Gold 3D Liquid Glass Solo Registration banner."""
        W, H = 800, 280
        img, draw = _init_canvas(W, H, theme="royal_gold", scale=_HD_LANDSCAPE_SCALE)
        f_title = draw.font(32, bold=True)
        f_sub = draw.font(18, bold=False)
        f_cta = draw.font(16, bold=True)

        _draw_header(img, draw, W, "JPL CRICKET • SOLO ARENA", "REGISTRATION OPEN", accent=(250, 204, 21), live_dot=True)
        _draw_card_box(img, [24, 72, W - 24, H - 16], radius=16, fill=(11, 14, 28), outline=(250, 204, 21), width=2)
        _draw_text(draw, (W // 2, 114), _clean_name(tournament_name, 26).upper(), font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (W // 2, 158), f"NUMBERS {numbers_label}  •  TURN TIMER {timer_secs}S  •  LAST BATTER STANDING", font=f_sub, fill=(200, 218, 245), anchor="mm")
        _draw_card_box(img, [190, 194, W - 190, 244], radius=12, fill=(14, 48, 36), outline=(52, 211, 153), width=2)
        _draw_text(draw, (W // 2, 219), f"STARTS IN {countdown_label} • TAP REGISTER BELOW", font=f_cta, fill=(245, 255, 248), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_chase_target_card(match: MatchState, avatars: Optional[Dict[int, Optional[bytes]]] = None) -> bytes:
        """Generates a 720p 3D Liquid Glass Innings Break & Target Chase banner."""
        avatars = avatars or {}
        W, H = 800, 386
        img, draw = _init_canvas(W, H, theme="crimson_clash", scale=_HD_LANDSCAPE_SCALE)
        f_title = draw.font(20, bold=True)
        f_score = draw.font(34, bold=True)
        f_sub = draw.font(15, bold=False)
        f_bold = draw.font(17, bold=True)

        _draw_header(img, draw, W, "JPL CRICKET • INNINGS BREAK", "TARGET CHASE", accent=(34, 211, 238), live_dot=True)

        inn1 = match.first_innings
        target = int(match.target or ((inn1.runs + 1) if inn1 else 1))
        t1_name = _clean_name((match.team1_name or (inn1.batsman_username if inn1 else match.player1_username)), 14)
        def_runs = f"{inn1.runs}/{inn1.wickets}" if inn1 else "0/0"
        def_ov = _format_overs(inn1.balls) if inn1 else "0.0"

        _draw_card_box(img, [24, 72, 342, 286], radius=16, fill=(18, 10, 20), outline=(248, 113, 113), width=2)
        _draw_badge_pill(draw, 40, 82, "1ST INNINGS", fill=(248, 113, 113), text_fill=(255, 255, 255), font_size=11)
        if inn1:
            _draw_avatar_circle(img, draw, 298, 120, 24, t1_name, avatars.get(inn1.batsman_id), ring_color=(248, 113, 113))
        _draw_text(draw, (40, 116), t1_name, font=f_title, fill=(255, 255, 255))
        _draw_text(draw, (40, 152), def_runs, font=f_score, fill=(255, 222, 85))
        _draw_text(draw, (40, 200), f"({def_ov} Ov)  •  DEFENDING", font=f_sub, fill=(205, 220, 242))
        if inn1:
            _draw_text(draw, (40, 242), f"4s: {inn1.fours}  •  6s: {inn1.sixes}", font=f_sub, fill=(180, 198, 228))

        _draw_center_medallion(draw, W // 2, 180, str(target), ring_col=(250, 204, 21), font_size=30, y_top=78, y_bot=278, r=42)
        _draw_badge_pill(draw, W // 2, 122, "TARGET", fill=(250, 204, 21), text_fill=(15, 20, 35), font_size=10, anchor="mm")

        chaser = _clean_name(match.team2_name or match.current_batsman_username, 14)
        bowl_lbl = _clean_name(match.current_bowler_username, 14)
        _draw_card_box(img, [458, 72, W - 24, 286], radius=16, fill=(10, 16, 32), outline=(34, 211, 238), width=2)
        _draw_badge_pill(draw, 474, 82, "2ND INN • CHASE", fill=(34, 211, 238), text_fill=(12, 18, 30), font_size=11)
        _draw_avatar_circle(img, draw, W - 66, 120, 24, chaser, avatars.get(match.current_batsman_id), ring_color=(34, 211, 238))
        _draw_text(draw, (474, 116), chaser, font=f_title, fill=(255, 255, 255))
        _draw_text(draw, (474, 148), f"BOWL: {bowl_lbl}", font=f_sub, fill=(186, 220, 255))
        balls_lbl = f"{match.max_balls} BALLS" if match.max_balls > 0 else "UNLIMITED BALLS"
        _draw_text(draw, (474, 186), f"NEED {target} OFF {balls_lbl}", font=f_bold, fill=(134, 239, 172))
        if match.max_balls > 0:
            rrr = target / (match.max_balls / 6.0)
            _draw_badge_pill(draw, 474, 226, f"REQ RATE {rrr:.2f} RPO", fill=(250, 204, 21), text_fill=(15, 20, 35), font_size=11)
        else:
            _draw_badge_pill(draw, 474, 226, "UNLIMITED OVERS", fill=(52, 211, 153), text_fill=(12, 18, 30), font_size=11)

        _draw_card_box(img, [24, 298, W - 24, 362], radius=14, fill=(12, 18, 34), outline=(34, 211, 238), width=2)
        _draw_3d_progress_bar(draw, 44, 314, W - 44, 326, 0.04, (34, 211, 238))
        _draw_text(draw, (W // 2, 344), f"CHASE READY  •  {target} NEEDED TO WIN  •  60S TURN TIMER", font=draw.font(14, bold=True), fill=(220, 238, 255), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_super_over_card(
        match: MatchState,
        tied_summary: Optional[str] = None,
        avatars: Optional[Dict[int, Optional[bytes]]] = None,
    ) -> bytes:
        """Generates a dramatic 720p Ember-Surge 3D Super Over Shootout card."""
        avatars = avatars or {}
        W, H = 800, 386
        img, draw = _init_canvas(W, H, theme="ember_surge", scale=_HD_LANDSCAPE_SCALE)
        f_title = draw.font(21, bold=True)
        f_sub = draw.font(15, bold=False)

        _draw_header(img, draw, W, "SUPER OVER SHOOTOUT", "1 OVER • 1 WICKET", accent=(251, 146, 60), live_dot=True)

        bat_name = _clean_name(match.current_batsman_username, 18)
        bowl_name = _clean_name(match.current_bowler_username, 18)
        _draw_card_box(img, [24, 74, 344, 290], radius=16, fill=(22, 12, 18), outline=(250, 204, 21), width=2)
        _draw_card_box(img, [456, 74, W - 24, 290], radius=16, fill=(16, 12, 24), outline=(248, 113, 113), width=2)

        _draw_avatar_circle(img, draw, 184, 140, 42, bat_name, avatars.get(match.current_batsman_id), ring_color=(250, 204, 21))
        _draw_badge_pill(draw, 184, 204, "BAT 1ST • SHOOTOUT", fill=(250, 204, 21), text_fill=(15, 20, 35), font_size=11, anchor="mm")
        _draw_text(draw, (184, 246), bat_name, font=f_title, fill=(255, 255, 255), anchor="mm")

        _draw_center_medallion(draw, W // 2, 182, "SO", ring_col=(251, 146, 60), font_size=30)

        _draw_avatar_circle(img, draw, 616, 140, 42, bowl_name, avatars.get(match.current_bowler_id), ring_color=(248, 113, 113))
        _draw_badge_pill(draw, 616, 204, "BOWL 1ST • DEFENDER", fill=(248, 113, 113), text_fill=(255, 255, 255), font_size=11, anchor="mm")
        _draw_text(draw, (616, 246), bowl_name, font=f_title, fill=(255, 255, 255), anchor="mm")

        score_note = _fit_label(tied_summary, 28) if tied_summary else "SCORES TIED"
        _draw_card_box(img, [24, 306, W - 24, 360], radius=12, fill=(24, 14, 12), outline=(251, 146, 60), width=2)
        _draw_text(draw, (W // 2, 333), f"MATCH TIED ({score_note})  •  6-BALL WIN-OR-GO-HOME", font=draw.font(16, bold=True), fill=(255, 224, 130), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_bot_challenge_card(match: MatchState, human_avatar: Optional[bytes] = None) -> bytes:
        """Generates a cyber-cyan 720p holographic VS AI Bot arena clash banner."""
        W, H = 800, 386
        img, draw = _init_canvas(W, H, theme="cyber_cyan", scale=_HD_LANDSCAPE_SCALE)
        f_title = draw.font(22, bold=True)
        f_sub = draw.font(15, bold=False)

        _draw_header(img, draw, W, "JPL CRICKET • AI ARENA", _fit_label(match.round_name.upper(), 28), accent=(34, 211, 238), live_dot=True)

        human_is_p1 = (match.player1_id >= 0)
        h_id = match.player1_id if human_is_p1 else match.player2_id
        h_name = _clean_name(match.player1_username if human_is_p1 else match.player2_username, 18)
        b_name = _clean_name(match.player2_username if human_is_p1 else match.player1_username, 18)
        h_bat_first = (match.current_batsman_id == h_id)

        _draw_card_box(img, [24, 74, 344, 290], radius=16, fill=(10, 22, 30), outline=(52, 211, 153), width=2)
        _draw_card_box(img, [456, 74, W - 24, 290], radius=16, fill=(10, 18, 36), outline=(34, 211, 238), width=2)

        _draw_avatar_circle(img, draw, 184, 142, 42, h_name, human_avatar, ring_color=(52, 211, 153))
        _draw_text(draw, (184, 210), h_name, font=f_title, fill=(255, 255, 255), anchor="mm")
        _draw_text(draw, (184, 246), f"{'BAT 1ST' if h_bat_first else 'BOWL 1ST'}  •  CHALLENGER", font=f_sub, fill=(134, 239, 172), anchor="mm")

        _draw_center_medallion(draw, W // 2, 182, "VS", ring_col=(34, 211, 238), font_size=32)

        _draw_ai_crest(img, 616, 142, radius=42)
        _draw_text(draw, (616, 210), b_name.upper(), font=f_title, fill=(125, 249, 255), anchor="mm")
        _draw_text(draw, (616, 246), f"{'BOWL 1ST' if h_bat_first else 'BAT 1ST'}  •  ADAPTIVE AI", font=f_sub, fill=(186, 230, 255), anchor="mm")

        overs_lbl = f"{match.max_balls // 6} OVERS" if match.max_balls > 0 else "UNLIMITED"
        _draw_card_box(img, [24, 306, W - 24, 360], radius=12, fill=(10, 20, 34), outline=(34, 211, 238), width=2)
        _draw_text(draw, (W // 2, 333), f"{overs_lbl}  •  NUMBERS {match.min_number}-{match.max_number}  •  PSYCHOLOGY ENGINE AI", font=draw.font(16, bold=True), fill=(180, 245, 255), anchor="mm")
        return _to_jpeg_bytes(img)

    @staticmethod
    def render_static_banner(kind: str) -> bytes:
        """Generates cohesive <50KB HD 3D Liquid Glass banners for static asset refreshes."""
        W, H = 800, 386
        static_s = 1.25
        if kind == "wicket":
            img, draw = _init_canvas(W, H, theme="crimson_clash", scale=static_s)
            _draw_header(img, draw, W, "JPL CRICKET • BREAKTHROUGH", "WICKET FALLEN", accent=(248, 113, 113), live_dot=True)
            _draw_card_box(img, [32, 74, W - 32, H - 24], radius=20, fill=(18, 10, 18), outline=(248, 113, 113), width=3, alpha=116)
            _draw_wickets_icon(img, 148, 186, scale_px=42, color=(248, 113, 113))
            _draw_wickets_icon(img, W - 148, 186, scale_px=42, color=(248, 113, 113))
            _draw_badge_pill(draw, W // 2, 118, "BIG STRIKE", fill=(248, 113, 113), text_fill=(255, 255, 255), font_size=13, anchor="mm")
            _draw_text(draw, (W // 2, 184), "OUT! WICKET!", font=draw.font(46, bold=True), fill=(255, 255, 255), anchor="mm")
            _draw_text(draw, (W // 2, 244), "CLEAN BOWLED  •  BACK TO THE PAVILION", font=draw.font(18, bold=True), fill=(252, 195, 195), anchor="mm")
            _draw_card_box(img, [170, 286, W - 170, 336], radius=12, fill=(32, 12, 18), outline=(248, 113, 113), width=1, alpha=145)
            _draw_text(draw, (W // 2, 311), "NEW BATTER WALKING TO THE CREASE", font=draw.font(15, bold=True), fill=(255, 224, 130), anchor="mm")
            return _to_jpeg_bytes(img, quality=80, max_kb=47)
        if kind == "champion":
            img, draw = _init_canvas(W, H, theme="royal_gold", scale=static_s)
            _draw_header(img, draw, W, "JPL CRICKET • HALL OF FAME", "CHAMPIONSHIP VICTORY", accent=(250, 204, 21))
            _draw_card_box(img, [32, 74, W - 32, H - 24], radius=20, fill=(16, 14, 24), outline=(250, 204, 21), width=3, alpha=116)
            _draw_trophy_icon(img, 142, 188, scale_px=38, color=(250, 204, 21))
            _draw_trophy_icon(img, W - 142, 188, scale_px=38, color=(250, 204, 21))
            _draw_badge_pill(draw, W // 2, 118, "TOURNAMENT WINNER", fill=(250, 204, 21), text_fill=(15, 20, 35), font_size=13, anchor="mm")
            _draw_text(draw, (W // 2, 186), "CHAMPION", font=draw.font(48, bold=True), fill=(255, 226, 95), anchor="mm")
            _draw_text(draw, (W // 2, 246), "JPL CRICKET LEGEND  •  CROWNED VICTORY", font=draw.font(18, bold=True), fill=(242, 248, 255), anchor="mm")
            _draw_card_box(img, [170, 286, W - 170, 336], radius=12, fill=(14, 48, 36), outline=(52, 211, 153), width=1, alpha=145)
            _draw_text(draw, (W // 2, 311), "CHECK /CARD & /LEADERBOARD FOR UPDATED ELO", font=draw.font(14, bold=True), fill=(225, 255, 240), anchor="mm")
            return _to_jpeg_bytes(img, quality=80, max_kb=47)
        # solo_challenge
        img, draw = _init_canvas(W, H, theme="vs_clash", scale=static_s)
        _draw_header(img, draw, W, "JPL CRICKET • SOLO ARENA", "SURVIVAL MODE", accent=(34, 211, 238), live_dot=True)
        _draw_card_box(img, [32, 74, W - 32, H - 24], radius=20, fill=(12, 16, 30), outline=(56, 189, 248), width=3, alpha=116)
        _draw_star(draw, 110, 186, 20, (250, 204, 21))
        _draw_star(draw, W - 110, 186, 20, (250, 204, 21))
        _draw_badge_pill(draw, W // 2, 118, "ROTATION TOURNAMENT", fill=(56, 189, 248), text_fill=(12, 18, 32), font_size=13, anchor="mm")
        _draw_text(draw, (W // 2, 184), "SOLO ARENA", font=draw.font(46, bold=True), fill=(255, 224, 90), anchor="mm")
        _draw_text(draw, (W // 2, 244), "SURVIVE THE CREASE  •  LAST BATTER STANDING", font=draw.font(18, bold=True), fill=(225, 238, 255), anchor="mm")
        _draw_card_box(img, [130, 286, W - 130, 336], radius=12, fill=(14, 22, 42), outline=(250, 204, 21), width=1, alpha=145)
        _draw_text(draw, (W // 2, 311), "BAT UNTIL OUT  •  6-BALL BOWLER CYCLE  •  NUMBERS 1-6", font=draw.font(14, bold=True), fill=(255, 226, 130), anchor="mm")
        return _to_jpeg_bytes(img, quality=80, max_kb=47)
