"""
Generates lightweight (~20-34 KB) multi-theme cinematic stadium background templates
in assets/images/templates/ so ScoreboardImageGenerator overlays live scores with
zero runtime GaussianBlur CPU cost and minimal RAM.
"""
import math
import random
from pathlib import Path
from typing import Tuple
from PIL import Image, ImageDraw, ImageFilter

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "assets" / "images" / "templates"
RGB = Tuple[int, int, int]


def _diagonal_gradient(w: int, h: int, c_tl: RGB, c_tr: RGB, c_bl: RGB, c_br: RGB) -> Image.Image:
    sw = 180
    sh = max(100, int(180 * h / w))
    small = Image.new("RGB", (sw, sh))
    px = small.load()
    for y in range(sh):
        ty = y / max(1, sh - 1)
        for x in range(sw):
            tx = x / max(1, sw - 1)
            r = int((1 - tx) * (1 - ty) * c_tl[0] + tx * (1 - ty) * c_tr[0] + (1 - tx) * ty * c_bl[0] + tx * ty * c_br[0])
            g = int((1 - tx) * (1 - ty) * c_tl[1] + tx * (1 - ty) * c_tr[1] + (1 - tx) * ty * c_bl[1] + tx * ty * c_br[1])
            b = int((1 - tx) * (1 - ty) * c_tl[2] + tx * (1 - ty) * c_tr[2] + (1 - tx) * ty * c_bl[2] + tx * ty * c_br[2])
            px[x, y] = (r, g, b)
    res = small.resize((w, h), Image.Resampling.BICUBIC)
    small.close()
    return res


def _add_orb(base: Image.Image, center: Tuple[int, int], rx: int, ry: int, color: RGB, alpha: int, blur: int) -> Image.Image:
    w, h = base.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = center
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=(*color, alpha))
    blurred = layer.filter(ImageFilter.GaussianBlur(radius=blur))
    layer.close()
    cur = base.convert("RGBA")
    out = Image.alpha_composite(cur, blurred)
    blurred.close()
    cur.close()
    return out


def _add_stadium_lighting(
    base: Image.Image,
    left_ray: RGB,
    right_ray: RGB,
    turf_tint: RGB,
    lamp_power: int = 44,
) -> Image.Image:
    w, h = base.size
    cur = base.convert("RGBA")

    # Smooth turf mist & soft upper/lower vignette depth (never cuts a hard mid-canvas shape)
    turf = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(turf)
    td.rectangle([0, int(h * 0.80), w, h], fill=(*turf_tint, 80))
    td.rectangle([0, int(h * 0.88), w, h], fill=(5, 8, 16, 125))
    turf_blur = turf.filter(ImageFilter.GaussianBlur(radius=24))
    turf.close()
    nxt = Image.alpha_composite(cur, turf_blur)
    turf_blur.close()
    cur.close()
    cur = nxt

    # Dual diagonal floodlight cones from top-left & top-right corners
    rays = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rays)
    rd.polygon([(0, 0), (int(w * 0.16), 0), (int(w * 0.64), h), (int(w * 0.16), h)], fill=(*left_ray, lamp_power))
    rd.polygon([(w, 0), (int(w * 0.84), 0), (int(w * 0.84), h), (int(w * 0.36), h)], fill=(*right_ray, lamp_power))
    rays_blur = rays.filter(ImageFilter.GaussianBlur(radius=32))
    rays.close()
    nxt = Image.alpha_composite(cur, rays_blur)
    rays_blur.close()
    cur.close()
    cur = nxt

    # Soft stadium corner floodlight flare halos (no boxy dot arrays)
    flares = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fd = ImageDraw.Draw(flares)
    for col, cx in ((left_ray, int(w * 0.04)), (right_ray, int(w * 0.96))):
        cy = int(h * 0.06)
        fd.ellipse([cx - 56, cy - 36, cx + 56, cy + 36], fill=(*col, 75))
        fd.ellipse([cx - 18, cy - 12, cx + 18, cy + 12], fill=(255, 250, 238, 125))
    flares_blur = flares.filter(ImageFilter.GaussianBlur(radius=18))
    flares.close()
    out = Image.alpha_composite(cur, flares_blur)
    flares_blur.close()
    cur.close()
    return out


def _add_hex_mesh(base: Image.Image, color: RGB, alpha: int = 16, radius: int = 22) -> Image.Image:
    w, h = base.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    dx = radius * 1.5
    dy = radius * math.sqrt(3)
    cols = int(w / dx) + 3
    rows = int(h / dy) + 3
    for c in range(-1, cols):
        for r in range(-1, rows):
            cx = c * dx
            cy = r * dy + (dy / 2 if c % 2 else 0)
            edge_weight = math.hypot((cx - w * 0.5) / (w * 0.55), (cy - h * 0.5) / (h * 0.55))
            a = int(alpha * max(0.18, min(1.0, edge_weight)))
            pts = [(cx + radius * math.cos(math.radians(60 * k)), cy + radius * math.sin(math.radians(60 * k))) for k in range(6)]
            d.polygon(pts, outline=(*color, a), width=1)
    cur = base.convert("RGBA")
    out = Image.alpha_composite(cur, layer)
    layer.close()
    cur.close()
    return out


def _add_vignette_and_sparks(base: Image.Image, seed: int, count: int, palette, confetti: bool = False) -> Image.Image:
    rng = random.Random(seed)
    w, h = base.size
    soft = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sharp = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ds = ImageDraw.Draw(soft)
    dp = ImageDraw.Draw(sharp)

    # Keep particles focused around perimeter & ambient stage so center typography stays razor-sharp
    for i in range(count):
        x = rng.uniform(0, w)
        y = rng.uniform(0, h)
        r = rng.uniform(2.0, 9.5)
        col = rng.choice(palette)
        ds.ellipse([x - r * 1.8, y - r * 1.8, x + r * 1.8, y + r * 1.8], fill=(*col, rng.randint(38, 95)))
        if confetti and i % 3 == 0:
            ang = rng.uniform(0, math.pi)
            dx, dy = math.cos(ang) * 4.5, math.sin(ang) * 2.2
            dp.polygon([(x - dx, y - dy), (x + dy, y - dx), (x + dx, y + dy), (x - dy, y + dx)], fill=(*col, rng.randint(120, 190)))
        else:
            core = max(1.0, r * 0.30)
            dp.ellipse([x - core, y - core, x + core, y + core], fill=(255, 250, 238, rng.randint(120, 200)))

    soft_blur = soft.filter(ImageFilter.GaussianBlur(radius=6))
    soft.close()
    cur = base.convert("RGBA")
    mid = Image.alpha_composite(cur, soft_blur)
    soft_blur.close()
    cur.close()
    out = Image.alpha_composite(mid, sharp)
    mid.close()
    sharp.close()
    return out


def _build_theme(
    w: int,
    h: int,
    corners: Tuple[RGB, RGB, RGB, RGB],
    orbs,
    rays: Tuple[RGB, RGB, RGB],
    hex_col: RGB,
    sparks,
    seed: int,
    confetti: bool = False,
) -> Image.Image:
    img = _diagonal_gradient(w, h, *corners)
    for cx_f, cy_f, rx, ry, col, alpha, blur in orbs:
        img = _add_orb(img, (int(w * cx_f), int(h * cy_f)), rx, ry, col, alpha, blur)
    img = _add_stadium_lighting(img, *rays)
    img = _add_hex_mesh(img, hex_col, alpha=15, radius=22)
    img = _add_vignette_and_sparks(img, seed=seed, count=48, palette=sparks, confetti=confetti)
    return img


def generate_templates():
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    specs = {
        # 1. Crimson Red + Gold Ember (Live Match / Chase / Wicket Over)
        "crimson_clash.jpg": _build_theme(
            800, 440,
            corners=((72, 10, 22), (24, 12, 36), (14, 6, 14), (62, 14, 20)),
            orbs=[(0.22, 0.22, 260, 165, (220, 38, 38), 115, 55), (0.78, 0.72, 240, 155, (245, 130, 32), 78, 60)],
            rays=((255, 85, 70), (251, 191, 36), (48, 18, 22)),
            hex_col=(255, 140, 120),
            sparks=[(255, 95, 65), (251, 191, 36), (248, 113, 113)],
            seed=101,
        ),
        # 2. Royal Gold + Midnight Sapphire (Champion / Podium / Toss / Solo Lobby)
        "royal_gold.jpg": _build_theme(
            800, 420,
            corners=((16, 22, 48), (58, 38, 12), (10, 13, 28), (38, 24, 12)),
            orbs=[(0.50, 0.16, 310, 155, (245, 185, 55), 115, 56), (0.18, 0.78, 210, 135, (217, 119, 6), 72, 58)],
            rays=((253, 224, 71), (245, 158, 11), (18, 56, 40)),
            hex_col=(253, 224, 71),
            sparks=[(253, 224, 71), (245, 158, 11), (255, 244, 192)],
            seed=202,
            confetti=True,
        ),
        # 3. Split Crimson vs Electric Sapphire Clash (VS / Squads)
        "vs_clash.jpg": _build_theme(
            800, 400,
            corners=((72, 12, 26), (12, 34, 78), (18, 8, 18), (10, 22, 52)),
            orbs=[(0.22, 0.45, 250, 170, (225, 48, 68), 110, 56), (0.78, 0.45, 250, 170, (37, 132, 245), 110, 56)],
            rays=((248, 92, 92), (56, 189, 248), (16, 62, 48)),
            hex_col=(180, 210, 255),
            sparks=[(248, 113, 113), (56, 189, 248), (251, 191, 36)],
            seed=303,
        ),
        # 4. Fiery Ember Orange & Gold Surge (Milestones / Explosive 18+ Over)
        "ember_surge.jpg": _build_theme(
            800, 400,
            corners=((78, 22, 10), (34, 12, 30), (22, 10, 8), (68, 28, 10)),
            orbs=[(0.30, 0.28, 260, 165, (249, 115, 22), 120, 54), (0.74, 0.65, 240, 150, (250, 204, 21), 85, 58)],
            rays=((251, 146, 60), (253, 224, 71), (42, 20, 12)),
            hex_col=(251, 191, 36),
            sparks=[(249, 115, 22), (253, 224, 71), (255, 160, 80)],
            seed=404,
        ),
        # 5. Electric Cyan + Emerald Stadium Broadcast (Standard Over Summary)
        "cyber_cyan.jpg": _build_theme(
            800, 420,
            corners=((8, 44, 52), (14, 26, 58), (10, 16, 34), (10, 50, 44)),
            orbs=[(0.22, 0.20, 250, 155, (16, 185, 129), 105, 58), (0.78, 0.25, 250, 155, (6, 182, 212), 105, 58)],
            rays=((52, 211, 153), (34, 211, 238), (16, 74, 58)),
            hex_col=(56, 220, 205),
            sparks=[(52, 211, 153), (34, 211, 238), (226, 245, 255)],
            seed=505,
        ),
        # 6. Portrait Card: Neon Cyan / Emerald / Violet (Rookie / Pro /card)
        "card_neon_portrait.jpg": _build_theme(
            600, 780,
            corners=((8, 48, 54), (12, 24, 54), (12, 18, 38), (54, 14, 62)),
            orbs=[
                (0.20, 0.16, 225, 210, (16, 185, 129), 110, 62),
                (0.80, 0.28, 220, 210, (6, 182, 212), 105, 60),
                (0.76, 0.84, 240, 215, (168, 85, 247), 95, 64),
            ],
            rays=((52, 211, 153), (34, 211, 238), (14, 72, 56)),
            hex_col=(56, 220, 205),
            sparks=[(52, 211, 153), (34, 211, 238), (192, 132, 252)],
            seed=606,
        ),
        # 7. Portrait Card: Elite Royal Violet & Magenta-Cyan (/card ELITE)
        "card_elite_violet.jpg": _build_theme(
            600, 780,
            corners=((48, 14, 68), (14, 24, 62), (16, 12, 34), (62, 12, 48)),
            orbs=[
                (0.22, 0.18, 230, 215, (168, 85, 247), 115, 60),
                (0.80, 0.30, 220, 205, (236, 72, 153), 95, 60),
                (0.26, 0.82, 230, 210, (34, 211, 238), 90, 62),
            ],
            rays=((192, 132, 252), (244, 114, 182), (22, 26, 62)),
            hex_col=(216, 180, 254),
            sparks=[(192, 132, 252), (244, 114, 182), (56, 189, 248)],
            seed=707,
        ),
        # 8. Portrait Card: Legend Crimson & Molten Gold (/card LEGEND)
        "card_legend_gold.jpg": _build_theme(
            600, 780,
            corners=((66, 12, 24), (58, 38, 10), (18, 8, 16), (48, 22, 10)),
            orbs=[
                (0.50, 0.18, 250, 210, (245, 185, 55), 115, 60),
                (0.20, 0.56, 225, 205, (220, 38, 38), 100, 62),
                (0.80, 0.84, 230, 200, (234, 179, 8), 95, 62),
            ],
            rays=((253, 224, 71), (248, 113, 113), (38, 18, 18)),
            hex_col=(253, 224, 71),
            sparks=[(253, 224, 71), (245, 158, 11), (248, 113, 113)],
            seed=808,
            confetti=True,
        ),
    }

    for name, rgba_img in specs.items():
        path = TEMPLATES_DIR / name
        rgb = rgba_img.convert("RGB")
        rgb.save(path, format="JPEG", quality=85, optimize=True)
        rgb.close()
        rgba_img.close()
        print(f"Generated {path.name}: {path.stat().st_size / 1024:.1f} KB")


if __name__ == "__main__":
    generate_templates()
