"""
editorial_overlays.py — Lightweight Pillow/NumPy editorial motion graphics for yt-auto.
Renders tactile grain+vignette plates, opening hook badges, and Vox/Abram-style
frosted glass data callout cards with zero heavy runtime dependencies (<40 MB RAM).
"""
import os
import re
from typing import Iterable


def _resolve_font_file(preferred_names: Iterable[str]) -> str | None:
    """Resolve installed TrueType/OpenType font file path via fc-list."""
    import subprocess
    candidates = [
        ("barlow", "/usr/share/fonts/truetype/barlow/BarlowCondensed-Bold.ttf"),
        ("bebas", "/usr/share/fonts/truetype/bebas-neue/BebasNeue-Regular.ttf"),
        ("montserrat", "/usr/share/fonts/truetype/montserrat/Montserrat-Bold.ttf"),
        ("rajdhani", "/usr/share/fonts/truetype/rajdhani/Rajdhani-Bold.ttf"),
    ]
    try:
        out = subprocess.check_output(["fc-list", ":", "file", "family"], text=True, stderr=subprocess.DEVNULL)
        lines = [line.strip() for line in out.splitlines() if ":" in line]
        for pref in preferred_names:
            p_low = pref.strip().lower()
            for line in lines:
                fpath, _, fam = line.partition(":")
                if p_low in fam.lower() and os.path.exists(fpath.strip()):
                    return fpath.strip()
        for pref in preferred_names:
            p_low = pref.strip().lower()
            for token, path in candidates:
                if token in p_low and os.path.exists(path):
                    return path
        if lines:
            first_p = lines[0].partition(":")[0].strip()
            if os.path.exists(first_p):
                return first_p
    except Exception:
        pass
    for _, path in candidates:
        if os.path.exists(path):
            return path
    return None


def _hex_to_rgb(hex_color: str, fallback=(0, 229, 255)) -> tuple[int, int, int]:
    h = str(hex_color or "").strip().lstrip("#")
    if len(h) == 6:
        try:
            return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        except ValueError:
            pass
    return fallback


def render_grain_vignette_plate(w: int, h: int, out_path: str) -> str:
    """
    Create a subtle dark editorial vignette + bottom caption contrast scrim +
    light tactile film grain RGBA overlay plate (rendered once per assembly).
    """
    from PIL import Image
    import numpy as np

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    y_norm = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x_norm = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]

    # Radial perimeter vignette (darkens corners subtly to anchor eye center)
    r2 = (x_norm ** 2) * 0.65 + ((y_norm - 0.45) ** 2) * 1.15
    vig_alpha = np.clip((r2 - 0.36) * 105.0, 0.0, 118.0)

    # Soft bottom caption zone contrast scrim + upper safe-zone slight balance
    bottom_scrim = np.clip((y_norm - 0.62) / 0.24, 0.0, 1.0) * 112.0
    top_scrim = np.clip((0.14 - y_norm) / 0.14, 0.0, 1.0) * 58.0

    alpha = np.maximum(vig_alpha, np.maximum(bottom_scrim, top_scrim))

    # Subtle 2px tactile editorial film grain (alpha-modulated so zero black crush)
    rng = np.random.default_rng(42)
    grain_small = rng.integers(0, 24, size=(h // 2, w // 2), dtype=np.uint8)
    grain = np.repeat(np.repeat(grain_small, 2, axis=0), 2, axis=1)[:h, :w]

    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    # Dark neutral ink for vignette/scrim + faint warm silver grain shimmer
    rgba[:, :, 0] = grain
    rgba[:, :, 1] = grain
    rgba[:, :, 2] = np.clip(grain.astype(np.int16) + 6, 0, 255).astype(np.uint8)
    rgba[:, :, 3] = np.clip(alpha + (grain > 15).astype(np.float32) * 6.0, 0.0, 165.0).astype(np.uint8)

    Image.fromarray(rgba, mode="RGBA").save(out_path, "PNG", optimize=False)
    return out_path


def render_callout_card(
    value_text: str,
    accent_hex: str,
    out_path: str,
    kicker: str = "VERIFIED METRIC",
    fonts: Iterable[str] = ("Barlow Condensed", "Bebas Neue", "Montserrat", "DejaVu Sans"),
) -> str:
    """
    Render a sleek Vox / Cleo Abram frosted dark glass stat badge (RGBA PNG).
    Eliminates generic glowing ASS rectangles.
    """
    from PIL import Image, ImageDraw, ImageFont

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    text_clean = " ".join(str(value_text or "").strip().split())[:28].upper()
    if not text_clean:
        text_clean = "KEY FINDING"
    kicker_clean = str(kicker or "DATA").strip().upper()[:22]

    font_main_path = _resolve_font_file(fonts)
    font_sub_path = _resolve_font_file(["Montserrat", "Rajdhani", "DejaVu Sans"])

    def _f(path, size):
        if path:
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
        return ImageFont.load_default()

    # Auto-fit bold display stat size inside 680px inner max width
    fs_main = 54
    tmp = Image.new("RGBA", (860, 180), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    while fs_main > 30:
        f_main = _f(font_main_path, fs_main)
        bb = td.textbbox((0, 0), text_clean, font=f_main)
        if (bb[2] - bb[0]) <= 680:
            break
        fs_main -= 4

    f_main = _f(font_main_path, fs_main)
    f_kick = _f(font_sub_path, 20)

    bb_m = td.textbbox((0, 0), text_clean, font=f_main)
    bb_k = td.textbbox((0, 0), kicker_clean, font=f_kick)
    mw, mh = bb_m[2] - bb_m[0], bb_m[3] - bb_m[1]
    kw, kh = bb_k[2] - bb_k[0], bb_k[3] - bb_k[1]

    pad_x, pad_y, bar_w = 34, 22, 8
    card_w = min(820, max(320, max(mw, kw) + pad_x * 2 + bar_w + 18))
    card_h = pad_y * 2 + kh + 10 + mh + 12

    img = Image.new("RGBA", (card_w + 24, card_h + 24), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r, g, b = _hex_to_rgb(accent_hex)

    # Subtle drop shadow
    draw.rounded_rectangle([14, 16, 12 + card_w, 14 + card_h], radius=16, fill=(0, 0, 0, 130))
    # Dark frosted slate backing + thin accent rim
    draw.rounded_rectangle(
        [10, 10, 10 + card_w, 10 + card_h],
        radius=15,
        fill=(10, 14, 22, 242),
        outline=(r, g, b, 195),
        width=2,
    )
    # Left solid telemetry accent bar
    draw.rounded_rectangle(
        [22, 24, 22 + bar_w, 10 + card_h - 14],
        radius=4,
        fill=(r, g, b, 255),
    )

    tx = 22 + bar_w + 18
    ty_k = 24 - bb_k[1]
    ty_m = 24 + kh + 12 - bb_m[1]

    draw.text((tx, ty_k), kicker_clean, font=f_kick, fill=(r, g, b, 255))
    draw.text((tx, ty_m), text_clean, font=f_main, fill=(255, 255, 255, 255))

    img.save(out_path, "PNG", optimize=False)
    return out_path


def render_hook_stamp(
    hook_text: str,
    badge_text: str,
    accent_hex: str,
    out_path: str,
    fonts: Iterable[str] = ("Barlow Condensed", "Bebas Neue", "Montserrat", "DejaVu Sans"),
) -> str:
    """
    Render compact editorial opener pill + bold headline lockup for frames 0.1s–2.2s.
    """
    from PIL import Image, ImageDraw, ImageFont

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    # Strip emoji chars unsupported by DejaVu/Bebas
    badge_clean = re.sub(r'[^\x20-\x7E]', '', str(badge_text or "INVESTIGATION")).strip()[:26].upper() or "INVESTIGATION"
    hook_clean = re.sub(r'[^\x20-\x7E]', '', str(hook_text or "")).strip()[:44].upper()

    font_main_path = _resolve_font_file(fonts)
    font_sub_path = _resolve_font_file(["Montserrat", "Rajdhani", "DejaVu Sans"])

    def _f(path, size):
        if path:
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
        return ImageFont.load_default()

    f_badge = _f(font_sub_path, 24)
    fs_hook = 46
    tmp = Image.new("RGBA", (920, 200), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    while fs_hook > 28 and hook_clean:
        f_h = _f(font_main_path, fs_hook)
        bb = td.textbbox((0, 0), hook_clean, font=f_h)
        if (bb[2] - bb[0]) <= 780:
            break
        fs_hook -= 3
    f_hook = _f(font_main_path, fs_hook)

    bb_b = td.textbbox((0, 0), badge_clean, font=f_badge)
    bw, bh = bb_b[2] - bb_b[0], bb_b[3] - bb_b[1]
    hw, hh = (0, 0)
    if hook_clean:
        bb_h = td.textbbox((0, 0), hook_clean, font=f_hook)
        hw, hh = bb_h[2] - bb_h[0], bb_h[3] - bb_h[1]

    r, g, b = _hex_to_rgb(accent_hex)
    pill_w = bw + 40
    pill_h = bh + 22
    total_w = max(pill_w + 20, hw + 64, 420)
    total_h = pill_h + (hh + 34 if hook_clean else 10) + 16

    img = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Top pill tag centered
    px0 = (total_w - pill_w) // 2
    draw.rounded_rectangle([px0, 6, px0 + pill_w, 6 + pill_h], radius=pill_h // 2, fill=(r, g, b, 245))
    draw.text((px0 + 20 - bb_b[0], 6 + (pill_h - bh) // 2 - bb_b[1]), badge_clean, font=f_badge, fill=(8, 12, 20, 255))

    if hook_clean:
        bb_h = draw.textbbox((0, 0), hook_clean, font=f_hook)
        hx = (total_w - (bb_h[2] - bb_h[0])) // 2 - bb_h[0]
        hy = 6 + pill_h + 14 - bb_h[1]
        draw.text((hx + 3, hy + 4), hook_clean, font=f_hook, fill=(0, 0, 0, 220))
        draw.text((hx, hy), hook_clean, font=f_hook, fill=(255, 255, 255, 255), stroke_width=3, stroke_fill=(8, 12, 20))

    img.save(out_path, "PNG", optimize=False)
    return out_path
