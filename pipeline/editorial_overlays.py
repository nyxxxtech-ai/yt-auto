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
        out = subprocess.check_output(["fc-list", ":", "file", "family", "style"], text=True, stderr=subprocess.DEVNULL)
        lines = [line.strip() for line in out.splitlines() if ":" in line]
        for pref in preferred_names:
            p_low = pref.strip().lower()
            for allow_light in (False, True):
                for line in lines:
                    fpath, _, rest = line.partition(":")
                    low_meta = f"{fpath} {rest}".lower()
                    if not allow_light and any(w in low_meta for w in ("thin", "extralight", "light", "italic")):
                        continue
                    if p_low in rest.lower() and os.path.exists(fpath.strip()):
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
    font_sub_path = _resolve_font_file(["Barlow Condensed", "Rajdhani", "DejaVu Sans"])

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
    f_kick = _f(font_sub_path, 25)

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
    draw.rounded_rectangle([14, 16, 12 + card_w, 14 + card_h], radius=16, fill=(0, 0, 0, 140))
    # Dark frosted slate backing + crisp accent rim
    draw.rounded_rectangle(
        [10, 10, 10 + card_w, 10 + card_h],
        radius=15,
        fill=(10, 14, 22, 245),
        outline=(r, g, b, 215),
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

    draw.text((tx, ty_k), kicker_clean, font=f_kick, fill=(min(255, r + 60), min(255, g + 60), min(255, b + 60), 255))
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
    font_sub_path = _resolve_font_file(["Barlow Condensed", "Rajdhani", "DejaVu Sans"])

    def _f(path, size):
        if path:
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
        return ImageFont.load_default()

    f_badge = _f(font_sub_path, 28)
    fs_hook = 92  # V6: the most important text on screen; was 48px
    tmp = Image.new("RGBA", (920, 200), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    while fs_hook > 30 and hook_clean:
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
    pill_w = bw + 48
    pill_h = bh + 24
    total_w = max(pill_w + 20, hw + 64, 420)
    total_h = pill_h + (hh + 34 if hook_clean else 10) + 16

    img = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Top pill tag centered (crisp bold ink inside vivid accent badge)
    px0 = (total_w - pill_w) // 2
    draw.rounded_rectangle([px0, 6, px0 + pill_w, 6 + pill_h], radius=pill_h // 2, fill=(r, g, b, 250), outline=(8, 12, 20, 210), width=2)
    draw.text((px0 + 24 - bb_b[0], 6 + (pill_h - bh) // 2 - bb_b[1]), badge_clean, font=f_badge, fill=(8, 12, 20, 255))

    if hook_clean:
        bb_h = draw.textbbox((0, 0), hook_clean, font=f_hook)
        hx = (total_w - (bb_h[2] - bb_h[0])) // 2 - bb_h[0]
        hy = 6 + pill_h + 14 - bb_h[1]
        draw.text((hx + 3, hy + 4), hook_clean, font=f_hook, fill=(0, 0, 0, 220))
        draw.text((hx, hy), hook_clean, font=f_hook, fill=(255, 255, 255, 255), stroke_width=3, stroke_fill=(8, 12, 20))

    img.save(out_path, "PNG", optimize=False)
    return out_path


def render_source_badge(
    source_label: str,
    accent_hex: str,
    out_path: str,
    fonts: Iterable[str] = ("Montserrat", "Rajdhani", "DejaVu Sans"),
) -> str:
    """
    Render compact Vox-style upper-left archival provenance pill (e.g. 'NASA // PUBLIC ARCHIVE').
    Tiny PNG footprint keeps FFmpeg overlay near zero-cost compared to full-screen RGBA blending.
    """
    from PIL import Image, ImageDraw, ImageFont

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    clean_lbl = re.sub(r"[^\x20-\x7E]", "", str(source_label or "VERIFIED ARCHIVE")).strip().upper()[:34]
    if not clean_lbl:
        clean_lbl = "VERIFIED ARCHIVE"

    f_path = _resolve_font_file(["Barlow Condensed", "Rajdhani", "DejaVu Sans"])
    try:
        font = ImageFont.truetype(f_path, 22) if f_path else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()

    tmp = Image.new("RGBA", (620, 72), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    bb = td.textbbox((0, 0), clean_lbl, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]

    r, g, b = _hex_to_rgb(accent_hex)
    pad_x, pad_y = 18, 11
    dot_space = 18
    pw = min(560, tw + pad_x * 2 + dot_space)
    ph = th + pad_y * 2

    img = Image.new("RGBA", (pw + 8, ph + 8), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([3, 4, 3 + pw, 4 + ph], radius=9, fill=(0, 0, 0, 125))
    draw.rounded_rectangle(
        [1, 2, 1 + pw, 2 + ph],
        radius=9,
        fill=(10, 14, 22, 214),
        outline=(r, g, b, 170),
        width=1,
    )
    # Minimal indicator bar on left edge
    draw.rounded_rectangle([9, 9, 15, 2 + ph - 7], radius=3, fill=(r, g, b, 255))
    draw.text((1 + pad_x + 8 - bb[0], 2 + (ph - th) // 2 - bb[1]), clean_lbl, font=font, fill=(242, 246, 255, 245))
    img.save(out_path, "PNG", optimize=False)
    return out_path


def render_documentary_evidence_plate(
    headline_text: str,
    accent_hex: str,
    w: int,
    h: int,
    out_path: str,
    source_img_path: str | None = None,
    kicker: str = "VERIFIED RECORD",
    fonts: Iterable[str] = ("Barlow Condensed", "Bebas Neue", "Montserrat", "DejaVu Sans"),
) -> str:
    """
    Build a high-craft tactile archival blueprint plate when genuine footage is scarce or
    when spotlighting a primary photograph inside a Vox/Johnny Harris editorial frame.
    Never produces a featureless blank gradient screen.
    """
    from PIL import Image, ImageDraw, ImageFont
    import numpy as np

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    r, g, b = _hex_to_rgb(accent_hex)

    # Rich dark charcoal drafting canvas with architectural blueprint grid lines
    y_c = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
    x_c = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    rad = np.sqrt((x_c * 0.9) ** 2 + (y_c * 0.85) ** 2)
    base_lum = np.clip(46.0 - rad * 16.0, 22.0, 52.0)

    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = np.clip(base_lum * 0.85, 18, 60).astype(np.uint8)
    arr[:, :, 1] = np.clip(base_lum * 1.02, 22, 68).astype(np.uint8)
    arr[:, :, 2] = np.clip(base_lum * 1.24, 28, 86).astype(np.uint8)

    # Fine subtle studio paper texture & tonal edge framing (NO fake radar crosshairs / HUD reticles!)
    step = 96
    arr[::step, :, :] = np.clip(arr[::step, :, :].astype(np.int16) + 8, 0, 255).astype(np.uint8)
    arr[:, ::step, :] = np.clip(arr[:, ::step, :].astype(np.int16) + 8, 0, 255).astype(np.uint8)

    # Tactile archival grain
    rng = np.random.default_rng(abs(hash(headline_text or "plate")) % 10000)
    grain = rng.integers(-5, 6, size=(h // 2, w // 2, 1), dtype=np.int16)
    grain_full = np.repeat(np.repeat(grain, 2, axis=0), 2, axis=1)[:h, :w, :]
    arr = np.clip(arr.astype(np.int16) + grain_full, 0, 255).astype(np.uint8)

    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    cx, cy = w // 2, int(h * 0.44)
    # Subtle soft directional ambient highlight behind center focal plate
    draw.rectangle([int(w * 0.06), int(h * 0.12), int(w * 0.94), int(h * 0.78)], outline=(r, g, b, 68), width=2)

    # Optional inset specimen photo anchored nicely inside pinned archival card frame
    has_inset = False
    if source_img_path and os.path.exists(source_img_path) and os.path.getsize(source_img_path) > 4000:
        try:
            with Image.open(source_img_path) as src_im:
                src_im = src_im.convert("RGB")
                box_w = int(w * 0.78)
                box_h = int(h * 0.42)
                src_im.thumbnail((box_w, box_h), Image.Resampling.LANCZOS)
                iw, ih = src_im.size
                px = (w - iw) // 2
                py = cy - ih // 2
                draw.rounded_rectangle([px - 10, py - 10, px + iw + 10, py + ih + 10], radius=12, fill=(8, 12, 20, 230), outline=(r, g, b, 210), width=3)
                img.paste(src_im, (px, py))
                has_inset = True
        except Exception:
            has_inset = False

    clean_kicker = re.sub(r"[^\x20-\x7E]", "", str(kicker or "ARCHIVAL RECORD")).strip().upper()[:28]
    clean_head = " ".join(re.sub(r"[^\x20-\x7E]", "", str(headline_text or "")).split()).upper()[:42]

    f_main_path = _resolve_font_file(fonts)
    f_sub_path = _resolve_font_file(["Barlow Condensed", "Rajdhani", "DejaVu Sans"])
    try:
        f_kick = ImageFont.truetype(f_sub_path, 28) if f_sub_path else ImageFont.load_default()
        f_head = ImageFont.truetype(f_main_path, 48 if w <= h else 54) if f_main_path else ImageFont.load_default()
    except Exception:
        f_kick = f_head = ImageFont.load_default()

    # Crisp dark-ink highlighter pill + bold white headline (never thin washed-out text!)
    label_y = (cy + int(h * 0.24)) if has_inset else cy - 36
    if clean_kicker:
        bb_k = draw.textbbox((0, 0), clean_kicker, font=f_kick)
        kw = bb_k[2] - bb_k[0]
        kx = (w - kw) // 2 - bb_k[0]
        draw.rounded_rectangle([cx - kw // 2 - 22, label_y - 50, cx + kw // 2 + 22, label_y - 8], radius=10, fill=(r, g, b, 245))
        draw.text((kx, label_y - 44 - bb_k[1]), clean_kicker, font=f_kick, fill=(8, 12, 20, 255))

    if clean_head:
        bb_h = draw.textbbox((0, 0), clean_head, font=f_head)
        hw = bb_h[2] - bb_h[0]
        hx = (w - hw) // 2 - bb_h[0]
        draw.text((hx, label_y + 10 - bb_h[1]), clean_head, font=f_head, fill=(248, 250, 255, 255))

    img.save(out_path, "JPEG", quality=92)
    return out_path


def render_archival_print_lift(
    source_img_path: str,
    accent_hex: str,
    w: int,
    h: int,
    out_path: str,
    kicker: str = "DETAIL VIEW",
    fonts: Iterable[str] = ("Barlow Condensed", "Rajdhani", "DejaVu Sans"),
) -> bool:
    """
    Create a genuine Johnny Harris / Vox 2.5D archival cutout frame from a real verified photograph:
    darkened Gaussian-blurred bokeh copy of the photo in back + sharp shadow-lifted detail print in front.
    """
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

    if not source_img_path or not os.path.exists(source_img_path) or os.path.getsize(source_img_path) < 4000:
        return False
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    r, g, b = _hex_to_rgb(accent_hex)

    try:
        with Image.open(source_img_path) as raw_im:
            rgb = raw_im.convert("RGB")
            rw, rh = rgb.size
            if max(rw, rh) < 320:
                return False

            # 1. Softly darkened photographic bokeh canvas (preserves real color & scene context)
            bg_scale = max(w / rw, h / rh)
            bg_w, bg_h = int(rw * bg_scale), int(rh * bg_scale)
            bg = rgb.resize((bg_w, bg_h), Image.Resampling.BILINEAR)
            bx0, by0 = (bg_w - w) // 2, (bg_h - h) // 2
            bg = bg.crop((bx0, by0, bx0 + w, by0 + h)).filter(ImageFilter.GaussianBlur(radius=20))
            bg = ImageEnhance.Brightness(bg).enhance(0.40)

            # 2. Tight detail punch-in crop safely inside central 72% safe zone (survives 1.22x dynamic crop pan unclipped)
            cw, ch = max(240, int(rw * 0.70)), max(240, int(rh * 0.70))
            cx0, cy0 = (rw - cw) // 2, int((rh - ch) * 0.35)
            fg = rgb.crop((cx0, cy0, cx0 + cw, cy0 + ch))

            card_w_max = int(w * 0.72)
            card_h_max = int(h * 0.44) if h > w else int(h * 0.62)
            fg.thumbnail((card_w_max, card_h_max), Image.Resampling.LANCZOS)
            fw, fh = fg.size

            # Keep foreground crisp print above caption belt
            px = (w - fw) // 2
            py = int(h * 0.44 - fh * 0.5) if h > w else (h - fh) // 2

            canvas = bg.convert("RGBA")
            draw = ImageDraw.Draw(canvas)
            # Soft ambient drop shadow & thin museum mount border
            draw.rounded_rectangle([px - 10, py + 12, px + fw + 16, py + fh + 22], radius=16, fill=(0, 0, 0, 165))
            draw.rounded_rectangle([px - 8, py - 8, px + fw + 8, py + fh + 8], radius=12, fill=(18, 22, 30, 245), outline=(r, g, b, 210), width=3)
            canvas.paste(fg, (px, py))

            # Subtle small archival caption tag below cutout corner
            clean_k = re.sub(r"[^\x20-\x7E]", "", str("DETAIL VIEW" if kicker is None else kicker)).strip().upper()[:24]
            if clean_k:
                f_p = _resolve_font_file(fonts)
                try:
                    fk = ImageFont.truetype(f_p, 21) if f_p else ImageFont.load_default()
                except Exception:
                    fk = ImageFont.load_default()
                bb = draw.textbbox((0, 0), clean_k, font=fk)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
                tx0, ty0 = px + 8, py + fh - th - 26
                draw.rounded_rectangle([tx0, ty0, tx0 + tw + 22, ty0 + th + 14], radius=7, fill=(10, 14, 22, 225), outline=(r, g, b, 195), width=1)
                draw.text((tx0 + 11 - bb[0], ty0 + 7 - bb[1]), clean_k, font=fk, fill=(245, 248, 255, 250))

            canvas.convert("RGB").save(out_path, "JPEG", quality=93)
            return True
    except Exception:
        return False
