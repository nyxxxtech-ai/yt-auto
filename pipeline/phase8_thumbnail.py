import os
import random
import subprocess
import requests
import urllib.parse
import re

from pipeline.config import get_channel_profile


def _extract_punchy_hook(topic: str, title: str) -> tuple[str, str]:
    """Generate or extract a 2-4 word ultra-punchy ALL CAPS hook for high CTR."""
    meta_words = {"THUMBNAIL", "TEXT", "THUMBNAILTEXT", "HOOK", "TITLE", "JSON", "RESPONSE"}
    candidate = title.strip() or topic.strip()
    clean_candidate = re.sub(r"[^A-Za-z0-9'\s]", " ", candidate).strip()
    cand_words = [w.upper() for w in clean_candidate.split() if w.upper() not in meta_words]
    if 2 <= len(cand_words) <= 4:
        hook_words = cand_words
    else:
        hook_words = []
        try:
            from pipeline.gemini import GeminiClient, _robust_json_loads
            client = GeminiClient()
            prompt = (
                f"Topic: '{topic}' | Title: '{title}'\n"
                f"Generate a 2 to 4 word ultra-punchy YouTube thumbnail text hook. "
                f"ALL CAPS, 2-4 words only, high curiosity. "
                f"Return JSON: {{\"hook\": \"OCEANS OF DIAMONDS\"}}"
            )
            res = client.generate_text(prompt, max_tokens=60).strip()
            data = _robust_json_loads(res)
            hook_str = data.get("hook", "")
            clean = re.sub(r"[^A-Za-z0-9'\s]", " ", hook_str).strip()
            words = [w.upper() for w in clean.split() if w.upper() not in meta_words]
            if 2 <= len(words) <= 4:
                hook_words = words
        except Exception as e:
            print(f"[Thumbnail] Gemini hook generation fallback: {e}")

    if not hook_words:
        stop = {
            "breakthrough", "logic", "superposition", "fundamental", "discovery", "the", "and", "for", "with",
            "how", "why", "what", "in", "of", "to", "a", "an", "is", "by", "that", "this", "inside", "overturns"
        }
        raw_words = [w.upper() for w in re.findall(r"[A-Za-z0-9']+", title or topic) if len(w.replace("'", "")) > 2 and w.lower() not in stop and w.upper() not in meta_words]
        hook_words = raw_words[:3] if raw_words else ["DISCOVERY", "UNLOCKED"]

    if len(hook_words) == 1:
        return hook_words[0], ""
    elif len(hook_words) == 2:
        return hook_words[0], hook_words[1]
    elif len(hook_words) == 3:
        return hook_words[0], " ".join(hook_words[1:])
    else:
        mid = len(hook_words) // 2
        return " ".join(hook_words[:mid]), " ".join(hook_words[mid:])


def _generate_ai_background(topic: str, niche: str = "general") -> str | None:
    """Generates a high-contrast 16:9 cinematic background image via Pollinations AI (Flux)."""
    niche_styles = {
        "science": "futuristic quantum laboratory glowing energy core particle physics neon blue cyan amber dramatic lighting 8k cinematic",
        "nature": "deep ocean abyssal bioluminescent glowing sea creature dark abyssal water ultra detailed 8k cinematic",
        "history": "ancient battle fortress siege warfare cinematic dust volumetric lighting 8k photorealistic",
        "mystery": "unexplained ancient archaeological megalith dark mysterious atmosphere glowing mist cinematic 8k",
        "engineering": "colossal megaproject subsea tunnel massive industrial hydraulic machinery 8k cinematic",
        "business": "dramatic megaport container crane shipyard twilight industrial logistics 8k photorealistic",
        "general": "cinematic 8k high contrast dramatic lighting photorealistic 16:9",
    }
    style = niche_styles.get(niche, niche_styles["general"])
    prompt = f"{topic}, {style}, 16:9, Unreal Engine 5 render, award winning photography, no text, no words, no letters, no watermark"
    encoded = urllib.parse.quote(prompt[:240])
    seed = random.randint(1, 999999)
    url = f"https://image.pollinations.ai/prompt/{encoded}?width=1280&height=720&model=flux&nologo=true&seed={seed}"

    temp_bg = "output/thumb_bg.jpg"
    os.makedirs("output", exist_ok=True)
    try:
        r = requests.get(url, timeout=25)
        if r.status_code == 200 and len(r.content) > 10_000:
            with open(temp_bg, "wb") as f:
                f.write(r.content)
            # Crop out bottom 10% where Pollinations stamps its logo watermark, then scale cleanly to 1280x720
            try:
                from PIL import Image
                with Image.open(temp_bg) as im:
                    im = im.convert("RGB")
                    iw, ih = im.size
                    cropped = im.crop((0, 0, iw, max(100, int(ih * 0.90))))
                    scale = max(1280 / cropped.width, 720 / cropped.height)
                    resized = cropped.resize((int(cropped.width * scale), int(cropped.height * scale)), Image.Resampling.LANCZOS)
                    left = (resized.width - 1280) // 2
                    resized.crop((left, 0, left + 1280, 720)).save(temp_bg, "JPEG", quality=94)
            except Exception:
                pass
            print("[Thumbnail] Generated watermark-free 16:9 background via Pollinations + crop.")
            return temp_bg
    except Exception as e:
        print(f"[Thumbnail] AI background generator error: {e}")
    return None


def _resolve_font_path(candidates: list[str]) -> str | None:
    """Resolve direct TTF path via fc-match for clean Pillow text rendering."""
    for name in candidates:
        try:
            p = subprocess.check_output(
                ["fc-match", "-f", "%{file}\n", name], text=True, stderr=subprocess.DEVNULL
            ).strip()
            if p and os.path.exists(p):
                return p
        except Exception:
            continue
    return None


def generate_thumbnail(final_video_path: str, thumbnail_text: str, topic_prompt: str = "", channel: str = "general", look: dict = None) -> str:
    """Compose a high-CTR 1280x720 poster thumbnail with radial dark contrast falloff and neon badge."""
    print(f"[Thumbnail] Generating poster thumbnail for topic='{topic_prompt}' | channel='{channel}'...")
    os.makedirs("output", exist_ok=True)
    thumbnail_path = "output/thumbnail.jpg"
    from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageEnhance
    import numpy as np

    profile = get_channel_profile(channel)
    if look and look.get("palette"):
        # V6: thumbnail shares the video's editorial palette (no neon defaults)
        _p = look["palette"]
        profile = dict(profile, thumb_color1=_p["paper"], thumb_color2=_p["accent"],
                       badge_border=_p["accent"], badge_bg=_p["ink"])
    color1 = profile.get("thumb_color1", "#FFFFFF")
    color2 = profile.get("thumb_color2", "#FFE500")
    badge_text = re.sub(r"[^\w\s&\-!/$]", "", str(profile.get("badge_text", "FACTS"))).strip() or "FACTS"
    badge_border = profile.get("badge_border", "#FFE500")
    badge_bg = profile.get("badge_bg", "#0d1117")

    line1, line2 = _extract_punchy_hook(topic_prompt, thumbnail_text)
    print(f"[Thumbnail] Hook: '{line1}' / '{line2}' | Badge: '{badge_text}'")

    bg_file = None
    # Priority 1: Scan raw Shot A full-bleed B-roll frames (avoids Shot B 2.5D card borders & dark bands)
    import glob as _glob
    cand_paths = []
    for seg_i in range(8):
        raw_jpg = f"output/broll_{seg_i}.jpg"
        raw_mp4 = f"output/broll_{seg_i}.mp4"
        cand_f = f"output/thumb_cand_{seg_i}.jpg"
        if os.path.exists(raw_jpg) and os.path.getsize(raw_jpg) > 10_000:
            cand_paths.append((raw_jpg, True))
        elif os.path.exists(raw_mp4) and os.path.getsize(raw_mp4) > 20_000:
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-threads", "2", "-ss", "1.10", "-i", raw_mp4, "-frames:v", "1", "-q:v", "2", cand_f],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90,
                )
            except Exception as _te:  # V7: one slow frame grab must never kill a finished video
                print(f"[Thumbnail] candidate {seg_i} skipped: {_te}")
                continue
            if os.path.exists(cand_f) and os.path.getsize(cand_f) > 10_000:
                cand_paths.append((cand_f, True))

    if not cand_paths:
        hero_source = "output/assembled_video.mp4" if os.path.exists("output/assembled_video.mp4") else final_video_path
        using_clean = (hero_source == "output/assembled_video.mp4")
        if hero_source and os.path.exists(hero_source):
            dur_probe = 28.0
            try:
                dur_probe = float(subprocess.check_output(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", hero_source],
                    text=True, timeout=45
                ).strip())
            except Exception:
                pass
            for fi, frac in enumerate([0.05, 0.22, 0.42, 0.62, 0.84]):
                cand_f = f"output/thumb_cand_{fi}.jpg"
                ts_f = max(0.3, min(dur_probe - 0.4, dur_probe * frac))
                subprocess.run(
                    ["ffmpeg", "-y", "-threads", "2", "-ss", f"{ts_f:.2f}", "-i", hero_source, "-frames:v", "1", "-q:v", "2", cand_f],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90,
                )
                if os.path.exists(cand_f) and os.path.getsize(cand_f) > 10_000:
                    cand_paths.append((cand_f, using_clean))

    if cand_paths:
        try:
            best_score = -1.0
            best_crop_box = None
            best_frame_p = None
            for cand_f, _is_clean in cand_paths:
                try:
                    with Image.open(cand_f) as cim:
                        cim_rgb = cim.convert("RGB")
                        cw, ch = cim_rgb.size
                        crop_h = max(200, min(ch, int(cw * 9 / 16)))
                        y_steps = [0.16, 0.30, 0.44] if ch > crop_h * 1.1 else [0.0]
                        for yf in y_steps:
                            y0 = min(max(0, int((ch - crop_h) * yf / 0.6)), max(0, ch - crop_h))
                            patch = cim_rgb.crop((0, y0, cw, y0 + crop_h))
                            arr = np.array(patch, dtype=np.float32)
                            luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                            top_mean = float(luma[: crop_h // 2, :].mean())
                            bot_mean = float(luma[crop_h // 2 :, :].mean())
                            std_v = float(luma.std())
                            # Reject pitch-black sky/void halves and flat synthetic backgrounds
                            if top_mean < 24.0 or bot_mean < 20.0 or std_v < 20.0:
                                continue
                            # Reject sharp rectangular print-lift card borders (abrupt horizontal border jump)
                            gx = np.abs(np.diff(luma, axis=1)).mean()
                            gy = np.abs(np.diff(luma, axis=0)).mean()
                            sat = float((arr.max(axis=2) - arr.min(axis=2)).mean())
                            rich_sc = float(gx + gy) * (min(std_v, 70.0) ** 0.5) * (1.0 + min(sat, 80.0) / 80.0)
                            if rich_sc > best_score:
                                best_score = rich_sc
                                best_frame_p = cand_f
                                best_crop_box = (0, y0, cw, y0 + crop_h)
                except Exception:
                    continue
            if best_frame_p and best_crop_box:
                with Image.open(best_frame_p) as bim:
                    bim.convert("RGB").crop(best_crop_box).resize((1280, 720), Image.Resampling.LANCZOS).save("output/hook_frame.jpg", "JPEG", quality=94)
                bg_file = "output/hook_frame.jpg"
                print(f"[Thumbnail] Extracted full-bleed luminous hero frame ({best_frame_p}, score={best_score:.1f}) as thumbnail base.")
        except Exception as vf_err:
            print(f"[Thumbnail] Hero frame extraction note: {vf_err}")

    if not bg_file or not os.path.exists(bg_file):
        bg_file = _generate_ai_background(topic_prompt or thumbnail_text, niche=channel)

    try:
        W, H = 1280, 720

        if bg_file and os.path.exists(bg_file):
            base = Image.open(bg_file).convert("RGB")
            bw, bh = base.size
            scale = max(W / bw, H / bh)
            base = base.resize((int(bw * scale), int(bh * scale)), Image.Resampling.LANCZOS)
            left = (base.width - W) // 2
            top = (base.height - H) // 2
            base = base.crop((left, top, left + W, top + H))
        else:
            base = Image.new("RGB", (W, H), (12, 16, 26))

        base = ImageEnhance.Contrast(base).enhance(1.16)
        base = ImageEnhance.Color(base).enhance(1.18).convert("RGBA")

        # Keep upper hero imagery luminous; feather bottom contrast only behind display title
        grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad)
        for y in range(H):
            t = y / float(H)
            alpha = int(min(168, 22 + (146 * max(0.0, (t - 0.30) / 0.70))))
            gd.line([(0, y), (W, y)], fill=(5, 8, 16, alpha))
        comp = Image.alpha_composite(base, grad)

        font_path = _resolve_font_path([profile.get("thumb_font", "Bebas Neue"), "Montserrat Black", "Rajdhani", "DejaVuSans-Bold"])

        def _load_font(sz: int):
            if font_path:
                try:
                    return ImageFont.truetype(font_path, sz)
                except Exception:
                    pass
            return ImageFont.load_default()

        draw = ImageDraw.Draw(comp)
        # Top-left accent badge pill (V7: off by default — "QUANTUM LAB" pills read as template slop)
        _show_badge = os.environ.get("THUMB_BADGE") == "1"
        badge_font = _load_font(28)
        bbox_b = draw.textbbox((0, 0), badge_text, font=badge_font)
        bw_txt, bh_txt = bbox_b[2] - bbox_b[0], bbox_b[3] - bbox_b[1]
        px, py = 54, 46
        if _show_badge:
            draw.rounded_rectangle(
                [px, py, px + bw_txt + 36, py + bh_txt + 22],
                radius=10, fill=badge_bg + "E8", outline=badge_border, width=3
            )
            draw.text((px + 18, py + 8), badge_text, font=badge_font, fill=badge_border)

        # Auto-fit 1 or 2 lines inside 86% width (1100px)
        max_tw = int(W * 0.86)
        longest = line1 if len(line1) >= len(line2) else line2
        fs = 148
        while fs > 64:
            f_try = _load_font(fs)
            bb = draw.textbbox((0, 0), longest, font=f_try)
            if (bb[2] - bb[0]) <= max_tw:
                break
            fs -= 6
        title_font = _load_font(fs)

        # Blurred shadow layer + bold stroked main display text
        shadow_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow_layer)

        def _draw_centered(y_center: int, txt: str, fill_hex: str):
            bb = draw.textbbox((0, 0), txt, font=title_font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            x = (W - tw) // 2
            y = y_center - th // 2
            sd.text((x + 6, y + 10), txt, font=title_font, fill=(0, 0, 0, 235), stroke_width=14, stroke_fill=(0, 0, 0, 240))
            return x, y

        coords = []
        if line2:
            coords.append((_draw_centered(int(H * 0.56), line1, color1), line1, color1))
            coords.append((_draw_centered(int(H * 0.76), line2, color2), line2, color2))
        else:
            coords.append((_draw_centered(int(H * 0.65), line1, color2), line1, color2))

        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=9))
        comp = Image.alpha_composite(comp, shadow_layer)
        td = ImageDraw.Draw(comp)
        for (tx, ty), txt, fill_c in coords:
            td.text((tx, ty), txt, font=title_font, fill=fill_c, stroke_width=8, stroke_fill="#06080E")

        # Subtle glowing bottom accent bar
        td.rectangle([0, H - 8, W, H], fill=badge_border)

        comp.convert("RGB").save(thumbnail_path, "JPEG", quality=93)
        print(f"[Thumbnail] Poster thumbnail generated: {thumbnail_path} ({os.path.getsize(thumbnail_path)} bytes)")
        return thumbnail_path
    except Exception as pil_err:
        print(f"[Thumbnail] Pillow compositor fallback ({pil_err}); rendering via FFmpeg...")
        cmd_fb = ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0x0d1117:s=1280x720:d=1", "-vframes", "1", thumbnail_path]
        subprocess.run(cmd_fb, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return thumbnail_path
