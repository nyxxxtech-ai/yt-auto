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


def _is_vertical(path: str) -> bool:
    try:
        wh = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                      "stream=width,height", "-of", "csv=p=0", path], text=True, timeout=30).strip()
        w, h = [int(x) for x in wh.split(",")[:2]]
        return h > w
    except Exception:
        return True  # this fleet is Shorts-first


def _vision_pick_hero(paths: list[str], topic: str) -> int | None:
    """V7.5: one vision call picks the scroll-stopping frame (the nature-channel lesson: a striking creature
    filling the frame outperforms everything). Returns index into paths or None."""
    try:
        import base64, json as _json
        from PIL import Image, ImageDraw
        import io as _io
        tiles = []
        for i, p in enumerate(paths[:12]):
            im = Image.open(p).convert("RGB")
            im.thumbnail((270, 480))
            t = Image.new("RGB", (270, 480), (0, 0, 0))
            t.paste(im, ((270 - im.width) // 2, (480 - im.height) // 2))
            d = ImageDraw.Draw(t)
            d.rectangle([0, 0, 46, 34], fill=(0, 0, 0))
            d.text((8, 8), str(i), fill=(255, 255, 0))
            tiles.append(t)
        cols = min(6, len(tiles))
        rows = (len(tiles) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * 274, rows * 484), (20, 20, 20))
        for i, t in enumerate(tiles):
            sheet.paste(t, ((i % cols) * 274, (i // cols) * 484))
        buf = _io.BytesIO()
        sheet.save(buf, "JPEG", quality=85)
        prompt = (f"These numbered tiles are frames from a YouTube Short about: {topic}.\n"
                  "Pick the ONE frame that would make the strongest Shorts thumbnail / feed cover: a single real, "
                  "striking subject filling the frame (creature, face/eye, fire, extreme close-up, dramatic action), "
                  "sharp (no motion blur), high contrast, instantly readable at phone size, clearly about the topic. "
                  "Avoid frames with burned-in text, logos, blur, transitions, empty sky or clutter.\n"
                  'Return JSON: {"best": <index>, "score": <0-100>, "why": "<10 words>"}')
        payload = {"contents": [{"parts": [{"text": prompt}, {"inlineData": {"mimeType": "image/jpeg",
                    "data": base64.b64encode(buf.getvalue()).decode()}}]}],
                   "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1024, "responseMimeType": "application/json",
                                        "thinkingConfig": {"thinkingBudget": 256}}}
        from pipeline.config import GEMINI_API_BASE, GEMINI_FLASH
        from pipeline.gemini import _post_with_rotation, VISION_MODELS
        from pipeline.gemini import rotate_models as _rmv
        for model in [m for m in _rmv([GEMINI_FLASH]) if m in VISION_MODELS or m == GEMINI_FLASH][:5]:  # V9.44
            try:
                r = _post_with_rotation(f"{GEMINI_API_BASE}/models/{model}:generateContent?key={{key}}", payload, timeout=60)
                if r is None or r.status_code != 200:
                    continue
                parts = r.json()["candidates"][0]["content"].get("parts", [])
                txt = "".join(x.get("text", "") for x in parts if not x.get("thought"))
                obj, _ = _json.JSONDecoder().raw_decode(txt[txt.find("{"):])
                b = int(obj.get("best"))
                if 0 <= b < len(tiles):
                    print(f"[Thumbnail] Vision hero pick: frame {b} score={obj.get('score')} ({str(obj.get('why', ''))[:70]})")
                    return b
            except Exception:
                continue
    except Exception as e:
        print(f"[Thumbnail] vision hero pick skipped: {e}")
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
    vertical = _is_vertical(final_video_path)
    for seg_i in range(8):
        raw_jpg = f"output/broll_{seg_i}.jpg"
        if os.path.exists(raw_jpg) and os.path.getsize(raw_jpg) > 10_000:
            continue  # stills/cards never make the cover
        for suffix, ts in (("", 0.6), ("", 1.6), ("_b", 0.8)):
            raw_mp4 = f"output/broll_{seg_i}{suffix}.mp4"
            cand_f = f"output/thumb_cand_{seg_i}{suffix}_{int(ts * 10)}.jpg"
            if not (os.path.exists(raw_mp4) and os.path.getsize(raw_mp4) > 20_000):
                continue
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-threads", "2", "-ss", f"{ts:.2f}", "-i", raw_mp4, "-frames:v", "1", "-q:v", "2", cand_f],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90,
                )
            except Exception as _te:  # V7: one slow frame grab must never kill a finished video
                print(f"[Thumbnail] candidate {seg_i}{suffix} skipped: {_te}")
                continue
            if os.path.exists(cand_f) and os.path.getsize(cand_f) > 10_000:
                cand_paths.append((cand_f, True))
    cand_paths = cand_paths[:12]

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

    W, H = (1080, 1920) if vertical else (1280, 720)
    _vis = _vision_pick_hero([c for c, _ in cand_paths], topic_prompt or thumbnail_text) if (cand_paths and os.environ.get("THUMB_VISION", "1") == "1") else None
    if _vis is not None:
        try:
            with Image.open(cand_paths[_vis][0]) as bim:
                bim.convert("RGB").save("output/hook_frame.jpg", "JPEG", quality=94)
            bg_file = "output/hook_frame.jpg"
            cand_paths = []  # skip heuristic scan
        except Exception:
            pass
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
                        crop_h = ch if vertical else max(200, min(ch, int(cw * 9 / 16)))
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
                    bim.convert("RGB").crop(best_crop_box).save("output/hook_frame.jpg", "JPEG", quality=94)
                bg_file = "output/hook_frame.jpg"
                print(f"[Thumbnail] Extracted full-bleed luminous hero frame ({best_frame_p}, score={best_score:.1f}) as thumbnail base.")
        except Exception as vf_err:
            print(f"[Thumbnail] Hero frame extraction note: {vf_err}")

    if not bg_file or not os.path.exists(bg_file):
        bg_file = _generate_ai_background(topic_prompt or thumbnail_text, niche=channel)

    try:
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

        # Keep upper hero imagery luminous; feather contrast via vectorized NumPy ramp (<2ms vs 1920 draw.line calls)
        t_col = np.linspace(0.0, 1.0, H, dtype=np.float32)
        if vertical:
            a_col = np.clip(150.0 * np.maximum(0.0, (0.42 - t_col) / 0.42), 0.0, 150.0).astype(np.uint8)
        else:
            a_col = np.clip(22.0 + 146.0 * np.maximum(0.0, (t_col - 0.30) / 0.70), 0.0, 168.0).astype(np.uint8)
        grad_arr = np.zeros((H, W, 4), dtype=np.uint8)
        grad_arr[..., 0] = 5
        grad_arr[..., 1] = 8
        grad_arr[..., 2] = 16
        grad_arr[..., 3] = a_col[:, None]
        grad = Image.fromarray(grad_arr, "RGBA")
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
        fs = 176 if vertical else 148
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
        _y1, _y2, _y0 = (0.14, 0.235, 0.18) if vertical else (0.56, 0.76, 0.65)
        if line2:
            coords.append((_draw_centered(int(H * _y1), line1, color1), line1, color1))
            coords.append((_draw_centered(int(H * _y2), line2, color2), line2, color2))
        else:
            coords.append((_draw_centered(int(H * _y0), line1, color2), line1, color2))

        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=9))
        comp = Image.alpha_composite(comp, shadow_layer)
        td = ImageDraw.Draw(comp)
        for (tx, ty), txt, fill_c in coords:
            td.text((tx, ty), txt, font=title_font, fill=fill_c, stroke_width=8, stroke_fill="#06080E")

        # Subtle glowing bottom accent bar
        if not vertical:
            td.rectangle([0, H - 8, W, H], fill=badge_border)

        for _q in (92, 86, 78, 70):  # YouTube thumbnails.set limit: 2 MB
            comp.convert("RGB").save(thumbnail_path, "JPEG", quality=_q, optimize=True)
            if os.path.getsize(thumbnail_path) < 1_900_000:
                break
        print(f"[Thumbnail] Poster thumbnail generated: {thumbnail_path} ({os.path.getsize(thumbnail_path)} bytes)")
        return thumbnail_path
    except Exception as pil_err:
        print(f"[Thumbnail] Pillow compositor fallback ({pil_err}); rendering via FFmpeg...")
        cmd_fb = ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0x0d1117:s=1080x1920:d=1", "-vframes", "1", thumbnail_path]
        subprocess.run(cmd_fb, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return thumbnail_path
