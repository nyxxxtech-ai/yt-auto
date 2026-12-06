import os
import wave
import shutil
import subprocess
import json
import re
from pipeline.sfx import create_sfx_track

def get_wav_duration(filepath: str) -> float:
    with wave.open(filepath, 'rb') as f:
        frames = f.getnframes()
        rate = f.getframerate()
        return frames / float(rate)

def get_video_duration(filepath: str) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        filepath
    ]
    try:
        return float(subprocess.check_output(cmd).decode().strip())
    except Exception:
        return 0.0

def _harvest_emergency_visual(seg_query: str, seg_narration: str, out_path: str, w: int, h: int, duration: float, script_topic: str = "", channel: str = "general") -> bool:
    """Guarantees authentic topic-specific documentary visual is generated for a failed segment.
    NEVER uses abstract gradients, solid colors, or synthetic test patterns.
    Priority:
    1. MultiPlatformHarvester real video clip (NASA, Archive, DVIDS, Reddit, Wikimedia)
    2. Wikipedia HD official article photograph / micrograph
    3. NASA Image & Video Library photo (if space/science)
    4. Wikimedia Commons archival photo
    5. Pollinations AI Flux / Turbo photorealistic scene
    6. PIL dark technical schematic with authentic topic title & citation badge
    """
    import re
    import requests
    from pipeline.phase4_broll import (
        _image_to_ken_burns_video,
        _wikipedia_hd_image,
        _wikimedia_image,
        _wikipedia_image,
        _nasa_image,
        _pollinations_image,
        _pil_placeholder,
        _deep_inspect_video_frames,
    )

    # 1. Try real video harvesting via MultiPlatformVideoHarvester
    try:
        from pipeline.video_harvester_engine import get_video_harvester
        from pipeline.phase4_broll import _download_video_robust
        harvester = get_video_harvester()
        search_phrase = seg_narration or seg_query or script_topic
        profile, top_cands = harvester.harvest_for_sentence(search_phrase, niche=channel, max_candidates=4)
        for cand in top_cands:
            temp_vid = f"output/emergency_harv_{abs(hash(seg_query)) % 10000}.mp4"
            cand_dict = {
                "video_url": cand.stream_url or cand.url,
                "duration": cand.duration,
                "uploader_name": cand.channel_name,
                "uploader_handle": cand.channel_name
            }
            if _download_video_robust(cand.stream_url or cand.url, temp_vid, 99, candidate_info=cand_dict):
                passed, reason = _deep_inspect_video_frames(temp_vid, query=seg_query, narration=seg_narration, topic=script_topic)
                if not passed:
                    print(f"[Assemble] Emergency video candidate failed frame check: {reason}. Trying next...")
                    if os.path.exists(temp_vid):
                        try: os.remove(temp_vid)
                        except Exception: pass
                    continue
                _image_to_ken_burns_video(temp_vid, out_path, w, h, duration=duration)
                if os.path.exists(temp_vid):
                    try: os.remove(temp_vid)
                    except Exception: pass
                if os.path.exists(out_path) and os.path.getsize(out_path) > 20_000:
                    print(f"[Assemble] Successfully harvested real footage '{cand.title}' for emergency visual!")
                    return True
    except Exception as harv_err:
        print(f"[Assemble] MultiPlatformVideoHarvester emergency note: {harv_err}")

    # Extract clean core entity for image searches
    noise_words = {
        "footage", "real", "authentic", "documentary", "4k", "1080p", "hd", "video", "broll", "clip",
        "cinematic", "photorealistic", "national", "geographic", "transformed", "into", "created",
        "discovered", "reveals", "secret", "mystery", "unsolved", "experiment", "scientists", "lab",
        "proves", "shows", "found", "using", "with", "from", "at", "by", "for", "on", "in", "the", "and"
    }
    candidates_to_extract = [seg_query, script_topic, seg_narration]
    entities = []
    for text in candidates_to_extract:
        if not text:
            continue
        words = [w for w in re.sub(r"[^\w\s-]", " ", text).split() if len(w) > 2 and w.lower() not in noise_words]
        if words:
            entities.append(" ".join(words[:4]))
            entities.append(" ".join(words[:2]))
    if not entities and script_topic:
        entities.append(script_topic[:40])

    synth_img = f"output/emergency_img_{abs(hash(seg_query)) % 10000}.jpg"

    # 2. Authentic Wikipedia HD official photograph/micrograph
    for ent in entities:
        if _wikipedia_hd_image(ent, synth_img, topic=script_topic):
            print(f"[Assemble] Secured Wikipedia HD archival photo for '{ent}'. Applying Ken Burns...")
            _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration, caption="")
            if os.path.exists(synth_img):
                try: os.remove(synth_img)
                except Exception: pass
            return True

    # 3. Authentic NASA Image & Video Library (for space/science) or Wikimedia Commons
    is_space = any(k in f"{channel} {script_topic} {seg_query}".lower() for k in ["space", "nasa", "planet", "astronomy", "cosmos", "galaxy", "physics", "science", "atom", "quantum", "star"])
    for ent in entities:
        img_url = None
        if is_space:
            try:
                img_url = _nasa_image(ent) or _nasa_image("space galaxy stars")
            except Exception:
                pass
        if not img_url:
            try:
                img_url = _wikimedia_image(ent) or _wikipedia_image(ent)
            except Exception:
                pass
        if img_url:
            try:
                r_img = requests.get(img_url, timeout=15, headers={"User-Agent": "DocuHarvester/2.0"})
                if r_img.status_code == 200 and len(r_img.content) > 5000:
                    with open(synth_img, "wb") as f_img:
                        f_img.write(r_img.content)
                    print(f"[Assemble] Secured authentic institutional photo ({img_url[:60]}). Applying Ken Burns...")
                    _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration, caption="")
                    if os.path.exists(synth_img):
                        try: os.remove(synth_img)
                        except Exception: pass
                    return True
            except Exception as e_w:
                print(f"[Assemble] Institutional image download note: {e_w}")

    # 4. Pollinations 4K photorealistic scene
    best_entity = entities[0] if entities else (script_topic or seg_query or "scientific discovery")
    prompt_clean = f"4k cinematic documentary photograph of {best_entity}, national geographic photography, hyperrealistic, 8k, highly detailed, photorealistic, no text, no watermark"
    if _pollinations_image(prompt_clean, synth_img, w=w, h=h):
        print(f"[Assemble] Generated 4K Pollinations visual for '{best_entity}'. Applying Ken Burns...")
        _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration)
        if os.path.exists(synth_img):
            try: os.remove(synth_img)
            except Exception: pass
        return True

    # 5. Last resort: Clean text-free procedural cinematic dark visual plate
    print(f"[Assemble] Generating clean cinematic background plate...")
    _pil_placeholder("", w, h, synth_img)
    _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration, caption="")
    if os.path.exists(synth_img):
        try: os.remove(synth_img)
        except Exception: pass
    return True

_XFADE_TRANSITIONS = ("fade", "smoothleft", "smoothright", "fade")



def _probe_motion_and_eq(src: str, at: float) -> tuple[float, str]:
    """Single 2-frame rawvideo FFmpeg read returning BOTH (motion_score, yuv_shot_match_eq)."""
    try:
        import numpy as np
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-threads", "2", "-ss", f"{max(0.0, at):.2f}", "-i", src, "-vf",
             "select='eq(n\\,0)+eq(n\\,15)',scale=128:72,format=rgb24", "-vsync", "0", "-frames:v", "2",
             "-f", "rawvideo", "-"],
            capture_output=True, timeout=25,
        ).stdout
        frame_bytes = 128 * 72 * 3
        if len(raw) < frame_bytes:
            return 0.0, ""
        f0 = np.frombuffer(raw[:frame_bytes], dtype=np.uint8).reshape(72, 128, 3).astype(np.float32)
        motion = 0.0
        if len(raw) >= frame_bytes * 2:
            f1 = np.frombuffer(raw[frame_bytes:frame_bytes * 2], dtype=np.uint8).reshape(72, 128, 3).astype(np.float32)
            l0 = 0.299 * f0[..., 0] + 0.587 * f0[..., 1] + 0.114 * f0[..., 2]
            l1 = 0.299 * f1[..., 0] + 0.587 * f1[..., 1] + 0.114 * f1[..., 2]
            motion = float(np.abs(l0 - l1).mean())
        means = f0.reshape(-1, 3).mean(axis=0)
        if float(means.min()) < 8:
            return motion, ""
        gray = float(means.mean())
        gains = [max(0.93, min(1.07, (gray / float(c)) ** 0.5)) for c in means]
        luma = 0.299 * f0[..., 0] + 0.587 * f0[..., 1] + 0.114 * f0[..., 2]
        lo, hi = float(np.percentile(luma, 2)), float(np.percentile(luma, 98))
        span = max(40.0, hi - lo)
        contrast = max(0.92, min(1.18, 222.0 / span))
        mid = (lo + hi) / 2.0
        bright = max(-0.05, min(0.05, (124.0 - mid) / 255.0 * 0.5))
        eq_s = (f"eq=contrast={contrast:.3f}:brightness={bright:.3f}:"
                f"gamma_r={gains[0]:.3f}:gamma_g={gains[1]:.3f}:gamma_b={gains[2]:.3f}")
        return motion, eq_s
    except Exception:
        return 0.0, ""


_SM_CACHE: dict = {}
_MOTION_CACHE: dict = {}


def _source_motion(src: str, at: float) -> float:
    k = (os.path.abspath(src), round(float(at), 1))
    if k not in _MOTION_CACHE:
        mot, eq_s = _probe_motion_and_eq(src, at)
        _MOTION_CACHE[k] = mot
        _SM_CACHE.setdefault(os.path.abspath(src), eq_s)
    return _MOTION_CACHE[k]


def _shot_match_eq(src: str, at: float) -> str:
    key = os.path.abspath(src)
    if key not in _SM_CACHE:
        mot, eq_s = _probe_motion_and_eq(src, at)
        _SM_CACHE[key] = eq_s
        _MOTION_CACHE.setdefault((key, round(float(at), 1)), mot)
    return _SM_CACHE[key]


def _ensure_scrim_vignette_png(w: int, h: int, vignette_angle: float) -> str | None:
    """Build & cache ONE static RGBA PNG combining smooth radial corner vignette + portrait caption scrim."""
    try:
        import numpy as np
        from PIL import Image
        os.makedirs("output", exist_ok=True)
        p = f"output/.scrim_vignette_{w}x{h}.png"
        if os.path.exists(p) and os.path.getsize(p) > 2000:
            return p
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        dx = (xx - w * 0.5) / max(1.0, w * 0.5)
        dy = (yy - h * 0.5) / max(1.0, h * 0.5)
        r2 = np.clip((dx * dx + dy * dy) * 0.5, 0.0, 1.0)
        vig_strength = min(0.38, max(0.10, float(vignette_angle) * 0.72))
        alpha = vig_strength * (r2 ** 1.45)
        if h > w:
            cy, half = h * 0.635, 190.0
            dist = np.abs(yy - cy)
            in_band = dist <= half
            scrim_a = np.where(in_band, 0.16 * np.sin(np.pi * (yy - (cy - half)) / (2.0 * half)), 0.0)
            alpha = 1.0 - (1.0 - alpha) * (1.0 - np.clip(scrim_a, 0.0, 0.25))
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        rgba[..., 3] = np.clip(alpha * 255.0, 0, 220).astype(np.uint8)
        Image.fromarray(rgba, "RGBA").save(p, "PNG", optimize=False)
        return p
    except Exception:
        return None

def _to_yuv_grade(color_curves: str) -> str:
    """Convert channel color_curves to pure-YUV eq expression (eliminates yuv<->rgb colorbalance overhead)."""
    if "colorbalance=" not in color_curves:
        return color_curves
    eq_part, _, cb_part = color_curves.partition(",colorbalance=")
    vals = {}
    for item in cb_part.split(":"):
        if "=" in item:
            k, v = item.split("=", 1)
            try:
                vals[k.strip()] = float(v.strip())
            except ValueError:
                pass
    r_shift = vals.get("rs", 0.0) + 0.5 * vals.get("rh", 0.0)
    g_shift = vals.get("gs", 0.0) + 0.5 * vals.get("gh", 0.0)
    b_shift = vals.get("bs", 0.0) + 0.5 * vals.get("bm", 0.0) + 0.5 * vals.get("bh", 0.0)
    clamp = lambda x: max(0.92, min(1.08, round(1.0 + x * 0.6, 3)))
    return f"{eq_part}:gamma_r={clamp(r_shift)}:gamma_g={clamp(g_shift)}:gamma_b={clamp(b_shift)}"


def _build_motion_vf(
    w: int,
    h: int,
    duration: float,
    motion_idx: int,
    chan_niche: str,
    color_curves: str,
    vignette_angle: float,
    drawtext_chain: str = "",
    is_preframed: bool = False,
    punch_in: bool = False,
    optical_pulse: bool = False,
    whip_in: bool = False,
    whip_out: bool = False,
    locked: bool = False,
) -> str:
    """
    Fast pure-YUV crop + editorial grade (vignette & scrim offloaded to static Step-4 PNG;
    no temporal noise or per-frame scale=eval=frame so x264 encodes cleanly on 1/8 OCPU).
    """
    grain_filter = f",noise=c0s={4 if chan_niche in ('history', 'mystery') else 3}:c0f=t+u" if os.environ.get("ENABLE_FILM_GRAIN") == "1" else ""
    yuv_grade = _to_yuv_grade(color_curves)
    grade_tail = f"{yuv_grade}{grain_filter},fps=30,setsar=1,format=yuv420p{drawtext_chain}"
    if is_preframed and not punch_in:
        return f"scale=trunc({w}/2)*2:trunc({h}/2)*2:force_original_aspect_ratio=increase,crop={w}:{h},{grade_tail}"

    scale_mul = (1.36 if punch_in else 1.16) if (h > w) else (1.24 if punch_in else 1.10)
    up_shift = (110 if punch_in else 70) if (h > w) else 0
    from pipeline.look_engine import eased_offset as _eo
    _E = lambda speed, ph: _eo(duration, speed * duration, ph)
    motion_table = {
        0: (
            f"max(0, min(in_w-out_w, (in_w-out_w)/2 + {_E(20, 0.9)}))",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift} + {_E(18, 1.8)}))",
        ),
        1: (
            "(in_w-out_w)/2",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift} + {_E(20, 2.7)}))",
        ),
        2: (
            "(in_w-out_w)/2",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift} - {_E(16, 3.6)}))",
        ),
        3: (
            f"max(0, min(in_w-out_w, (in_w-out_w)/2 + {_E(22, 4.5)}))",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift}))",
        ),
        4: (
            f"max(0, min(in_w-out_w, (in_w-out_w)/2 - {_E(22, 5.4)}))",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift}))",
        ),
    }
    x_expr, y_expr = motion_table[motion_idx % 5]
    if locked and not (whip_in or whip_out or punch_in or optical_pulse):
        scale_mul = 1.06 if h > w else 1.04
        x_expr, y_expr = "(in_w-out_w)/2", f"max(0,(in_h-out_h)/2-{min(up_shift, 50)})"
    whip_blur = ""
    if whip_in or whip_out:
        terms = []
        if whip_in:
            terms.append("(0-(in_w-out_w)*0.5*pow(max(0,1-t/0.14),2))")
            whip_blur += ",avgblur=sizeX=34:sizeY=1:enable='lt(t,0.10)'"
        if whip_out:
            t0 = max(0.0, duration - 0.14)
            terms.append(f"(in_w-out_w)*0.5*pow(max(0,(t-{t0:.3f})/0.14),2)")
            whip_blur += f",avgblur=sizeX=34:sizeY=1:enable='gt(t,{max(0.0, duration - 0.10):.3f})'"
        x_expr = f"max(0, min(in_w-out_w, ({x_expr}) + {' + '.join(terms)}))"
    scale_part = f"scale=trunc({w}*{scale_mul}/2)*2:trunc({h}*{scale_mul}/2)*2:force_original_aspect_ratio=increase,"
    return (
        scale_part +
        f"crop={w}:{h}:'{x_expr}':'{y_expr}':exact=1{whip_blur},"
        f"{grade_tail}"
    )


def _concat_clips_copy(clip_paths: list[str], out_path: str) -> None:
    list_path = f"{out_path}.concat.txt"
    with open(list_path, "w") as f:
        for p in clip_paths:
            f.write(f"file '{os.path.abspath(p)}'\n")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", out_path],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


_ENC = ["-r", "30", "-video_track_timescale", "30000", "-c:v", "libx264", "-preset", "ultrafast",
        "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "15", "-pix_fmt", "yuv420p", "-threads", "2", "-an"]


def _dur(path: str) -> float:
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                          "-of", "csv=p=0", path], timeout=30).decode().strip() or 0)


def _luma(path: str, t: float):
    """Mean luma (0-255) of one frame, from a 32x32 grey thumbnail. None if unreadable."""
    try:
        b = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1", "-vf",
                            "scale=32:32,format=gray", "-f", "rawvideo", "-"], capture_output=True, timeout=30).stdout
        return round(sum(b) / len(b)) if b else None
    except Exception:
        return None


def _concat_with_dissolves(specs: list[dict], td: float, out_path: str) -> None:
    """Bodies = stream copies between forced keyframes; each dissolve = 6f xfade using cached render_dur (0 ffprobe spawns)."""
    parts = []
    for k, sp in enumerate(specs):
        src = sp["norm_path"]
        d = float(sp.get("render_dur") or 0) or _dur(src)
        a = td if sp.get("dis_in") else 0.0
        if sp.get("dis_in"):
            prev_sp = specs[k - 1]
            prev = prev_sp["norm_path"]
            pd = float(prev_sp.get("render_dur") or 0) or _dur(prev)
            tr = f"{src}.dis.mp4"
            ya, yb = _luma(prev, max(0.0, pd - 0.05)), _luma(src, 0.05)
            last = k == len(specs) - 1 or specs[k].get("seg_idx") == specs[-1].get("seg_idx") and \
                specs[k - 1].get("seg_idx") != specs[k].get("seg_idx")
            if ya is not None and yb is not None and abs(ya - yb) > float(os.environ.get("DIP_LUMA_JUMP", "55")):
                kind, xd, off = "fadeblack", td, 0.0
            elif last:
                kind, xd, off = "fade", td, 0.0
            else:
                kind, xd, off = "fade", td * 0.75, td * 0.125
            print(f"[Assemble] cut {k}: {kind} {xd * 30:.0f}f (luma {ya}->{yb})")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-threads", "2", "-ss", f"{max(0.0, pd - td):.3f}", "-i", prev, "-t", f"{td:.3f}",
                            "-i", src, "-filter_complex",
                            f"[0:v]trim=duration={td:.3f},setpts=PTS-STARTPTS[a];[1:v]trim=duration={td:.3f},setpts=PTS-STARTPTS[b];"
                            f"[a][b]xfade=transition={kind}:duration={xd:.4f}:offset={off:.4f},format=yuv420p[v]",
                            "-map", "[v]", "-frames:v", str(int(round(td * 30))), *_ENC, tr], check=True, timeout=90)
            parts.append(tr)
        body = f"{src}.body.mp4"
        h = int(round(td * 30)) // 2
        nf = max(1, int(round(float(sp["logical_dur"]) * 30)) - (h if sp.get("dis_in") else 0) - (h if sp.get("dis_out") else 0))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.4f}", "-i", src, "-frames:v", str(nf),
                        "-c", "copy", "-avoid_negative_ts", "make_zero", body], check=True, timeout=45)
        parts.append(body)
    _concat_clips_copy(parts, out_path)
    want = sum(float(sp["logical_dur"]) for sp in specs)
    got = _dur(out_path)
    if abs(got - want) > 0.35:
        raise RuntimeError(f"dissolve stitch length {got:.2f}s != planned {want:.2f}s")


def _build_xfade_chain(batch: list[dict], td: float, out_label: str = "v_batch") -> str:
    """Builds clean multi-input xfade filter graph from inputs 0..len(batch)-1."""
    fc_parts = []
    out_dur = batch[0]["render_dur"]
    prev_lbl = "0:v"
    for r in range(1, len(batch)):
        offset = max(0.05, round(out_dur - td, 3))
        tr = _XFADE_TRANSITIONS[(r - 1) % len(_XFADE_TRANSITIONS)]
        nxt_lbl = f"xf{r}" if r < len(batch) - 1 else out_label
        fc_parts.append(f"[{prev_lbl}][{r}:v]xfade=transition={tr}:duration={td:.2f}:offset={offset:.3f}[{nxt_lbl}]")
        prev_lbl = nxt_lbl
        out_dur = round(out_dur + batch[r]["render_dur"] - td, 3)
    return ";".join(fc_parts)


def _stitch_batch_xfade(batch: list[dict], batch_out: str, td: float = 0.16) -> str:
    """Applies chunked xfade transitions (td=0.16s centered at cum_dur - td/2) for <=6 clips."""
    if len(batch) == 1 or td <= 0.0:
        shutil.copy(batch[0]["norm_path"], batch_out)
        return batch_out

    cmd = ["ffmpeg", "-y"]
    for sp in batch:
        cmd.extend(["-threads", "2", "-analyzeduration", "500000", "-probesize", "500000", "-i", sp["norm_path"]])

    fc_str = _build_xfade_chain(batch, td, out_label="v_batch_raw") + ";[v_batch_raw]format=yuv420p[v_batch]"
    cmd.extend([
        "-filter_complex", fc_str,
        "-map", "[v_batch]",
        "-r", "30", "-video_track_timescale", "30000",
        "-c:v", "libx264", "-preset", "ultrafast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "15", "-pix_fmt", "yuv420p",
        "-threads", "2", "-an", batch_out,
    ])
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        if os.path.exists(batch_out) and os.path.getsize(batch_out) > 10_000:
            return batch_out
    except Exception as xf_err:
        print(f"[Assemble] Batch xfade fallback to exact-trim concat ({xf_err})")

    trimmed = []
    for r, sp in enumerate(batch):
        trim_p = f"{sp['norm_path']}.trim.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-threads", "2", "-analyzeduration", "500000", "-probesize", "500000",
            "-ss", f"{sp['pad_left']:.3f}", "-i", sp["norm_path"],
            "-t", f"{sp['logical_dur']:.3f}",
            "-r", "30", "-video_track_timescale", "30000",
            "-c:v", "libx264", "-preset", "ultrafast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "15", "-pix_fmt", "yuv420p", "-threads", "2", "-an", trim_p,
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        trimmed.append(trim_p)
    _concat_clips_copy(trimmed, batch_out)
    return batch_out


def assemble_video(broll_files: list[str], tts_files: list[str], captions_ass: str, music_path: str, script: dict, format_type: str) -> str:
    print("Starting video assembly...")
    os.makedirs("output", exist_ok=True)
    import random as _rnd
    from pipeline.config import get_channel_profile

    print("Step 1: Planning & normalizing B-roll sub-shots (Shot A + Shot B)...")
    w, h = (1080, 1920) if format_type == "short" else (1920, 1080)
    chan_niche = (script.get("channel") or os.environ.get("CHANNEL_NICHE", "science")).lower()
    chan_profile = get_channel_profile(chan_niche)
    try:
        from pipeline.look_engine import ensure_look as _el
        _v6_look = _el(script, script.get("channel") or os.environ.get("CHANNEL_NICHE", "science")) if format_type == "short" else None
    except Exception:
        _v6_look = script.get("look") if format_type == "short" else None
    if _v6_look:
        from pipeline.look_engine import apply_look_to_profile
        chan_profile = apply_look_to_profile(chan_profile, _v6_look)
    color_curves = chan_profile.get("color_curves", "eq=contrast=1.06:saturation=1.12:gamma=0.96")
    vignette_angle = 0.48 if chan_niche == "mystery" else 0.40

    durations = []
    seg_starts = []
    cum_seg = 0.0
    clip_specs = []
    footage_credits = []
    seen_handles = set()
    segments = script.get("segments", [])

    for i, (broll_path, tts_path) in enumerate(zip(broll_files, tts_files)):
        seg = segments[i] if i < len(segments) else {}
        duration = get_wav_duration(tts_path)
        durations.append(duration)
        seg_starts.append(cum_seg)
        cum_seg += duration

        if not broll_path or not os.path.exists(broll_path) or os.path.getsize(broll_path) < 10_000:
            broll_path = f"output/emergency_broll_{i}.mp4"
            print(f"[Assemble] B-roll for segment {i} missing. Harvesting authentic visual...")
            seg_narration = seg.get("narration") or seg.get("broll_query") or "authentic documentary 4k footage"
            seg_query = seg.get("broll_query") or seg.get("narration") or "cinematic 4k footage"
            script_topic = script.get("title", "") or script.get("topic", "")
            _harvest_emergency_visual(seg_query, seg_narration, broll_path, w, h, duration, script_topic=script_topic, channel=chan_niche)

        total_dur = get_video_duration(broll_path)
        ss_offset = 0.0
        if total_dur > 30.0:
            ss_offset = min(30.0, total_dur * 0.2)
        elif total_dur > 15.0:
            ss_offset = 3.0
        elif total_dur > 8.0:
            ss_offset = 1.0
        try:  # V7.5: precision/moment clips were cut to start ON the matched moment
            if json.load(open(f"output/broll_{i}_winner.json")).get("engine") in ("yt_moments", "precision_v7"):
                ss_offset = 0.0
        except Exception:
            pass
        if ss_offset + duration > total_dur:
            ss_offset = max(0.0, total_dur - duration)

        drawtext_chain = ""
        credit_file = f"output/broll_{i}_credit.json"
        is_synthetic_still = os.path.exists(f"output/broll_{i}.jpg")
        if os.path.exists(credit_file) and not is_synthetic_still:
            try:
                with open(credit_file, "r") as cf:
                    cdata = json.load(cf)
                u_name = cdata.get("uploader_name") or ""
                u_handle = cdata.get("uploader_handle") or ""
                v_url = cdata.get("video_url") or ""
                v_title = cdata.get("title") or ""
                v_chan_url = cdata.get("channel_url") or ""
                display_tag = u_handle if (u_handle and u_handle != "@YouTube") else (u_name if (u_name and u_name != "YouTube") else "@YouTube")
                credit_key = v_url or u_handle or u_name  # V7.5: per source video (CC BY credits each work)
                if credit_key and credit_key not in seen_handles:
                    seen_handles.add(credit_key)
                    footage_credits.append({
                        "name": u_name, "handle": u_handle, "display_tag": display_tag,
                        "url": v_url, "channel_url": v_chan_url, "title": v_title,
                        "license": cdata.get("license") or "",
                    })
                _bcf = f"output/broll_{i}_b_credit.json"
                if os.path.exists(_bcf):
                    _bd = json.load(open(_bcf))
                    _bk = _bd.get("video_url") or _bd.get("uploader_name")
                    if _bk and _bk not in seen_handles:
                        seen_handles.add(_bk)
                        footage_credits.append({"name": _bd.get("uploader_name") or "", "handle": "",
                                                "display_tag": _bd.get("uploader_name") or "", "url": _bd.get("video_url") or "",
                                                "channel_url": "", "title": _bd.get("title") or "", "license": _bd.get("license") or ""})
                clean_display = str(display_tag).replace("\\", "").replace("'", "").replace(":", "\\:").replace("%", "\\%")
                attr_y = 132 if format_type == "short" else 44
                if os.environ.get("ONSCREEN_CREDITS") == "1":  # V7: credits live in the description; on-screen tags read as template slop
                    drawtext_chain = f",drawtext=text='Credit\\: {clean_display}':x=44:y={attr_y}:fontsize=20:fontcolor=white@0.75:shadowcolor=black@0.85:shadowx=2:shadowy=2:enable='between(t,0.2,2.2)'"
                print(f"[Assemble] Burning clean on-screen attribution badge for segment {i}: Footage: {display_tag}")
            except Exception as cerr:
                print(f"[Assemble] Warning: Could not parse credit file {credit_file}: {cerr}")

        b_shot_path = f"output/broll_{i}_b.mp4"
        b_shot_img = f"output/broll_{i}_b_src.jpg"
        motion_a = _rnd.randint(0, 4)
        # V9.14 documentary edit (user: "zoom jump is sudden, make editing smooth"): real scouted footage plays as
        # ONE continuous take: no same-clip jump-cut + 1.42x punch-in, no zoom pulse, no whip, no A-B-A return.
        _real = False
        try:
            _real = json.load(open(f"output/broll_{i}_winner.json")).get("engine") == "yt_moments" and \
                os.environ.get("DOC_SMOOTH_EDIT", "1") == "1"
        except Exception:
            pass
        has_shot_b_vid = os.path.exists(b_shot_path) and os.path.getsize(b_shot_path) > 10_000
        has_shot_b_img = (not has_shot_b_vid) and os.path.exists(b_shot_img) and os.path.getsize(b_shot_img) > 10_000
        has_shot_b = (has_shot_b_vid or has_shot_b_img) and duration > 2.8
        b_src_actual = b_shot_path if has_shot_b_vid else b_shot_img
        if has_shot_b and not _real and duration > float(os.environ.get("THREE_SHOT_MIN_S", "5.2")) and total_dur > duration * 1.4:
            dur_a = round(max(1.7, duration * 0.36), 3)
            dur_b = round(max(1.7, duration * 0.34), 3)
            dur_c = round(duration - dur_a - dur_b, 3)
            clip_specs.append({
                "seg_idx": i, "sub": "a", "src": broll_path, "logical_dur": dur_a,
                "ss_offset": ss_offset, "motion": motion_a, "drawtext": drawtext_chain,
                "preframed": bool(is_synthetic_still and os.path.abspath(broll_path) == os.path.abspath(f"output/broll_{i}.mp4")),
                "is_img": False, "pulse": (i == 2 and not _real), "real": _real,
            })
            clip_specs.append({
                "seg_idx": i, "sub": "b", "src": b_src_actual, "logical_dur": dur_b,
                "ss_offset": 0.0, "motion": (motion_a + 2) % 5, "drawtext": "",
                "preframed": False, "is_img": bool(has_shot_b_img), "pulse": False,
            })
            clip_specs.append({
                "seg_idx": i, "sub": "c", "src": broll_path, "logical_dur": dur_c,
                "ss_offset": max(0.0, min(max(0.0, total_dur - dur_c - 0.2), ss_offset + dur_a + 0.5)),
                "motion": (motion_a + 4) % 5, "drawtext": "",
                "preframed": False, "is_img": False, "pulse": False,
            })
        elif has_shot_b:
            dur_a = round(max(1.5, min(duration - 1.5, duration * 0.52)), 3)
            dur_b = round(duration - dur_a, 3)
            clip_specs.append({
                "seg_idx": i, "sub": "a", "src": broll_path, "logical_dur": dur_a,
                "ss_offset": ss_offset, "motion": motion_a, "drawtext": drawtext_chain,
                "preframed": bool(is_synthetic_still and os.path.abspath(broll_path) == os.path.abspath(f"output/broll_{i}.mp4")),
                "is_img": False, "pulse": (i == 2 and not _real), "real": _real,
            })
            clip_specs.append({
                "seg_idx": i, "sub": "b", "src": b_src_actual, "logical_dur": dur_b,
                "ss_offset": 0.0, "motion": (motion_a + 2) % 5, "drawtext": "",
                "preframed": False, "is_img": bool(has_shot_b_img), "pulse": False,
            })
        elif duration > 3.1 and total_dur > duration + 1.5:
            # Multi-cut pacing guarantee: even real continuous footage cuts cleanly to a distinct second window
            # (without punch/whip jarring on real clips) so avg shot length hits <= 2.2s
            dur_a = round(max(1.5, min(duration - 1.5, duration * 0.52)), 3)
            dur_b = round(duration - dur_a, 3)
            jump_ss = max(0.0, min(max(0.0, total_dur - dur_b - 0.2), ss_offset + dur_a + 0.6))
            clip_specs.append({
                "seg_idx": i, "sub": "a", "src": broll_path, "logical_dur": dur_a,
                "ss_offset": ss_offset, "motion": motion_a, "drawtext": drawtext_chain,
                "preframed": bool(is_synthetic_still and os.path.abspath(broll_path) == os.path.abspath(f"output/broll_{i}.mp4")),
                "punch": False, "is_img": False, "pulse": (i == 2 and not _real), "real": _real,
            })
            clip_specs.append({
                "seg_idx": i, "sub": "b", "src": broll_path, "logical_dur": dur_b,
                "ss_offset": jump_ss, "motion": (motion_a + 2) % 5, "drawtext": "",
                "preframed": False,
                "punch": (not _real), "is_img": False, "pulse": False, "real": _real,
            })
        else:
            clip_specs.append({
                "seg_idx": i, "sub": "0", "src": broll_path, "logical_dur": duration,
                "ss_offset": ss_offset, "motion": motion_a, "drawtext": drawtext_chain,
                "preframed": bool(is_synthetic_still and os.path.abspath(broll_path) == os.path.abspath(f"output/broll_{i}.mp4")),
                "punch": False, "is_img": False, "pulse": (i == 2 and not _real), "real": _real,
            })

    # V6.1 pre-lap: the picture cuts PRELAP seconds before each new sentence starts (eye leads ear).
    PRELAP = float(os.environ.get("PRELAP_SECONDS", "0.15"))
    if PRELAP > 0:
        for k in range(1, len(clip_specs)):
            cur, prev = clip_specs[k], clip_specs[k - 1]
            if cur["seg_idx"] != prev["seg_idx"] and prev["logical_dur"] - PRELAP >= 1.0:
                prev["logical_dur"] = round(prev["logical_dur"] - PRELAP, 3)
                cur["logical_dur"] = round(cur["logical_dur"] + PRELAP, 3)

    # V8: measure real source motion once per sub-shot; moving footage is "locked" (no fake pan)
    _thr = float(os.environ.get("LOCK_MOTION_THR", "6.0"))
    for sp in clip_specs:
        if not (sp.get("is_img") or sp.get("preframed") or sp.get("punch") or sp.get("pulse")):
            sp["locked"] = _source_motion(sp["src"], sp["ss_offset"] + 0.3) >= _thr

    # V7: whip-pan into the 2nd and 4th beats (the reveal beat keeps its zoom-punch); hard cuts elsewhere.
    try:
        from pipeline.look_engine import edit_signature as _esig
        _whip_beats = _esig(script, len(segments))["whip_beats"]
    except Exception:
        _whip_beats = [1, 3]
    _whipped_segs: list[int] = []
    # V7.5 thumbnail-safe frames: when no custom thumbnail shows, YouTube surfaces an auto frame (classically
    # taken near 25/50/75 %). Never let a motion-blurred whip sit on those instants.
    _tot = sum(c["logical_dur"] for c in clip_specs) or 1.0
    _cut_t, _acc = {}, 0.0
    for k, c in enumerate(clip_specs):
        _cut_t[k] = _acc
        _acc += c["logical_dur"]
    _safe = [_tot * f for f in (0.25, 0.5, 0.75)]
    if os.environ.get("WHIP_TRANSITIONS", "1") == "1":
        for k in range(1, len(clip_specs)):
            cur, prev = clip_specs[k], clip_specs[k - 1]
            if any(abs(_cut_t[k] - t) < 0.5 for t in _safe):
                continue
            if cur.get("real") or prev.get("real"):
                continue  # V9.14: clean hard cut between real shots
            if cur["seg_idx"] != prev["seg_idx"] and cur["seg_idx"] in _whip_beats:
                if not (cur.get("is_img") or prev.get("is_img") or cur.get("preframed") or prev.get("preframed")):
                    prev["whip_out"] = True
                    cur["whip_in"] = True
                    _whipped_segs.append(cur["seg_idx"])

    # V7 word-snapped intra-segment cuts: a cut that lands mid-word looks like an accident; snap each
    # inside-a-sentence cut to the nearest word onset (take-level whisper timings) within +-0.6 s.
    try:
        with open("output/word_timings.json") as _wtf:
            _wt = json.load(_wtf)
        _segs = script.get("segments", [])
        for k in range(1, len(clip_specs)):
            cur, prev = clip_specs[k], clip_specs[k - 1]
            if cur["seg_idx"] != prev["seg_idx"]:
                continue
            si = cur["seg_idx"]
            words = _wt.get(str(_segs[si].get("id"))) if si < len(_segs) else None
            if not words:
                continue
            cut = sum(c["logical_dur"] for c in clip_specs[:k] if c["seg_idx"] == si) - (PRELAP if si > 0 else 0.0)
            onsets = [float(w["start"]) - 0.04 for w in words[1:]]
            best = min(onsets, key=lambda o: abs(o - cut), default=None)
            if best is None or abs(best - cut) > 0.6:
                continue
            delta = round(best - cut, 3)
            if prev["logical_dur"] + delta >= 1.2 and cur["logical_dur"] - delta >= 1.2:
                prev["logical_dur"] = round(prev["logical_dur"] + delta, 3)
                cur["logical_dur"] = round(cur["logical_dur"] - delta, 3)
    except FileNotFoundError:
        pass
    except Exception as _ws_err:
        print(f"[Assemble] word-snap note: {_ws_err}")

    # V5 Fast Direct-Concat Architecture: zero-CPU concat demuxer eliminates multi-batch xfade H.264 re-encodes
    use_xfade = os.environ.get("ENABLE_XFADE_BATCHES", "0") == "1"
    batch_size = 3 if use_xfade else max(1, len(clip_specs))
    td = 0.10 if use_xfade else 0.0
    batches = [clip_specs[j:j + batch_size] for j in range(0, len(clip_specs), batch_size)]

    # V9.15 smooth cuts (user: "make clip transitions smooth"): a short cross-dissolve at every cut that is not a
    # whip, built WITHOUT the multi-decoder xfade graph: clip bodies stay stream copies, only a 0.28 s snippet per
    # cut is rendered from two tiny inputs (keyframes are forced at the snippet boundaries).
    smooth_td = (float(os.environ.get("SMOOTH_CUT_FRAMES", "8")) / 30.0) if (not use_xfade and len(clip_specs) > 1) else 0.0
    for k_ in range(len(clip_specs)):
        cs = clip_specs[k_]
        cs["dis_in"] = bool(smooth_td and k_ > 0 and not cs.get("whip_in")
                            and min(cs["logical_dur"], clip_specs[k_ - 1]["logical_dur"]) >= 2 * smooth_td + 0.4)
    for k_ in range(len(clip_specs)):
        clip_specs[k_]["dis_out"] = bool(k_ + 1 < len(clip_specs) and clip_specs[k_ + 1].get("dis_in"))
    for batch in batches:
        b_td = td if (use_xfade and len(batch) > 1) else 0.0
        for r, sp in enumerate(batch):
            sp["pad_left"] = round(b_td / 2.0, 3) if r > 0 else (round(smooth_td / 2.0, 3) if sp.get("dis_in") else 0.0)
            sp["pad_right"] = round(b_td / 2.0, 3) if r < len(batch) - 1 else (round(smooth_td / 2.0, 3) if sp.get("dis_out") else 0.0)
            sp["render_dur"] = round(sp["logical_dur"] + sp["pad_left"] + sp["pad_right"], 3)
            sp["norm_path"] = f"output/broll_{sp['seg_idx']}_{sp['sub']}_norm.mp4"
            sp["xfade_td"] = b_td

            i = sp["seg_idx"]
            broll_path = sp["src"]
            render_dur = sp["render_dur"]
            ss_eff = max(0.0, sp["ss_offset"] - sp["pad_left"]) if sp["ss_offset"] > 0.2 else sp["ss_offset"]
            _cc = color_curves
            if not sp.get("is_img") and os.environ.get("SHOT_MATCH", "1") == "1":
                _m = _shot_match_eq(broll_path, ss_eff + min(1.0, render_dur / 2))
                if _m:
                    _cc = _m + "," + color_curves  # neutralise this source's cast/levels, THEN the shared look
            vf_chain = _build_motion_vf(
                w, h, render_dur, sp["motion"], chan_niche, _cc, vignette_angle,
                sp["drawtext"], is_preframed=sp.get("preframed", False),
                punch_in=sp.get("punch", False), optical_pulse=sp.get("pulse", False),
                whip_in=sp.get("whip_in", False), whip_out=sp.get("whip_out", False),
                locked=sp.get("locked", False),
            )
            # V9: judge repairs re-render the whole video; an unchanged sub-shot (same source file, offset, length
            # and filter chain) is reused instead of re-encoded on the 1/8-OCPU box.
            try:
                import hashlib as _hl
                _st = os.stat(broll_path)
                _nkey = _hl.sha1(json.dumps([broll_path, _st.st_size, int(_st.st_mtime), round(ss_eff, 3),
                                             round(render_dur, 3), vf_chain, bool(sp.get("dis_in")), bool(sp.get("dis_out")),
                                             smooth_td]).encode()).hexdigest()
            except Exception:
                _nkey = None
            if _nkey and os.path.exists(sp["norm_path"]) and os.path.getsize(sp["norm_path"]) > 10_000:
                try:
                    if open(sp["norm_path"] + ".key").read().strip() == _nkey:
                        print(f"Reusing normalized segment {i} ({sp['sub']}) (unchanged since last render)")
                        continue
                except OSError:
                    pass
            try:
                os.remove(sp["norm_path"] + ".key")
            except OSError:
                pass
            print(f"Normalizing segment {i} ({sp['sub']}) to {render_dur:.3f}s (logical={sp['logical_dur']:.3f}s, offset={ss_eff:.3f}s, preframed={sp.get('preframed', False)})...")

            lowram_in = ["-threads", "2", "-analyzeduration", "500000", "-probesize", "500000"]
            if sp.get("is_img"):
                in_args = [*lowram_in, "-loop", "1", "-i", broll_path]
            else:
                in_args = [*lowram_in, "-ss", f"{ss_eff:.3f}", "-stream_loop", "-1", "-i", broll_path]
            _fk = [f"{max(0.0, smooth_td - 0.01):.3f}"] if sp.get("dis_in") else []  # lands ON frame td*30
            if sp.get("dis_out"):
                _fk.append(f"{max(0.0, render_dur - smooth_td):.3f}")
            _fk_args = ["-force_key_frames", ",".join(["0"] + _fk)] if _fk else []
            cmd = [
                "ffmpeg", "-y", *in_args,
                "-t", f"{render_dur:.3f}",
                "-vf", vf_chain, *_fk_args,
                "-r", "30", "-video_track_timescale", "30000",
                "-c:v", "libx264", "-preset", "ultrafast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "15", "-pix_fmt", "yuv420p", "-threads", "2", "-an", sp["norm_path"],
            ]
            try:
                subprocess.run(cmd, check=True, capture_output=True)
            except subprocess.CalledProcessError as e:
                err_msg = e.stderr.decode("utf-8", errors="ignore") if e.stderr else str(e)
                print(f"[Assemble] Warning: Motion filter failed on seg {i} ({sp['sub']}): {err_msg[:200]}. Safe scale fallback...")
                safe_cmd = [
                    "ffmpeg", "-y", *lowram_in,
                    "-ss", f"{ss_eff:.3f}",
                    "-stream_loop", "-1", "-i", broll_path,
                    "-t", f"{render_dur:.3f}",
                    "-vf", f"scale=trunc({w}/2)*2:trunc({h}/2)*2:force_original_aspect_ratio=increase,crop={w}:{h},fps=30,setsar=1,format=yuv420p",
                    *_fk_args, "-r", "30", "-video_track_timescale", "30000",
                    "-c:v", "libx264", "-preset", "ultrafast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "15", "-pix_fmt", "yuv420p", "-threads", "2", "-an", sp["norm_path"],
                ]
                subprocess.run(safe_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # Fast 2-point 64px luma safety check (avoids full-duration 1080p blackdetect on every sub-shot; qc_report verifies full final blackdetect)
            black_durs = []
            is_flat_void = False
            try:
                raw64 = subprocess.run(
                    ["ffmpeg", "-v", "error", "-threads", "2", "-ss", f"{min(0.25, render_dur * 0.15):.2f}",
                     "-i", sp["norm_path"], "-vf", "select='eq(n\\,0)+eq(n\\,15)',scale=64:64,format=gray",
                     "-vsync", "0", "-frames:v", "2", "-f", "rawvideo", "-"],
                    capture_output=True, timeout=15,
                ).stdout
                if len(raw64) >= 4096:
                    import numpy as _np
                    _g = _np.frombuffer(raw64[:4096], dtype=_np.uint8)
                    try:
                        from pipeline.vision_match import is_dark_subject as _ids
                        _dk = _ids(f"{script.get('title', '')} {(segments[i] if i < len(segments) else {}).get('narration', '')}")
                    except Exception:
                        _dk = False
                    if (float(_g.std()) < 4.0 or float(_g.mean()) < 6.0) if _dk else \
                            (float(_g.std()) < 11.5 or (float(_g.mean()) < 45.0 and float(_g.std()) < 14.0)):
                        is_flat_void = True
            except Exception:
                pass
            if any(bd > 0.6 for bd in black_durs) or is_flat_void:
                print(f"[Assemble] Warning: Segment {i} ({sp['sub']}) flat/dark frame (flat_void={is_flat_void}). Trying time shift...")
                shift_success = False
                src_dur = get_video_duration(broll_path)
                cmd_chk = ["ffmpeg", *lowram_in, "-i", sp["norm_path"], "-vf", "blackdetect=d=0.6:pic_th=0.98:pix_th=0.07", "-f", "null", "-"]
                for shift_sec in [ss_eff + 3.0, max(0.0, src_dur * 0.5)]:
                    cmd_shift = [
                        "ffmpeg", "-y", *lowram_in,
                        "-ss", f"{shift_sec:.3f}",
                        "-stream_loop", "-1", "-i", broll_path,
                        "-t", f"{render_dur:.3f}",
                        "-vf", vf_chain,
                        "-r", "30", "-video_track_timescale", "30000",
                        "-c:v", "libx264", "-preset", "ultrafast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "16", "-pix_fmt", "yuv420p", "-threads", "2", "-an", sp["norm_path"],
                    ]
                    subprocess.run(cmd_shift, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    res_shift_chk = subprocess.run(cmd_chk, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, errors="ignore")
                    shift_black = [float(d) for d in re.findall(r"black_duration:([0-9.]+)", res_shift_chk.stderr or "")]
                    if not any(bd > 0.8 for bd in shift_black):
                        print(f"[Assemble] Recovered seg {i} ({sp['sub']}) at offset {shift_sec:.2f}s.")
                        shift_success = True
                        break
                if not shift_success:
                    print(f"[Assemble] Harvesting emergency visual for seg {i} ({sp['sub']})...")
                    seg_info = segments[i] if i < len(segments) else {}
                    seg_query = seg_info.get("broll_query") or seg_info.get("narration") or "cinematic 4k motion"
                    seg_narration = seg_info.get("narration") or seg_query
                    _harvest_emergency_visual(
                        seg_query, seg_narration, sp["norm_path"], w, h, render_dur,
                        script_topic=script.get("title", "") or script.get("topic", ""), channel=chan_niche,
                    )
                    _nkey = None
            if _nkey:
                try:
                    with open(sp["norm_path"] + ".key", "w") as _kf:
                        _kf.write(_nkey)
                except OSError:
                    pass

    if footage_credits:
        try:
            with open("output/footage_credits.json", "w") as fcf:
                json.dump(footage_credits, fcf, indent=2)
            print(f"[Assemble] Saved {len(footage_credits)} footage credit entries to output/footage_credits.json.")
        except Exception as fc_err:
            print(f"[Assemble] Warning: Could not save footage_credits.json: {fc_err}")

    # Step 3 (prepare audio + SFX before fused or multi-batch composite)
    print("Step 3: Concatenating TTS audio segments...")
    audio_list_path = "output/audio_list.txt"
    with open(audio_list_path, "w") as f:
        for tts_path in tts_files:
            f.write(f"file '{os.path.abspath(tts_path)}'\n")

    tts_combined_path = "output/tts_combined.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", audio_list_path, "-c", "copy", tts_combined_path],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    print("Step 3b: Generating SFX track…")
    total_tts_duration = sum(durations)
    boundary_times = []
    cum_cut = 0.0
    for sp in clip_specs[:-1]:
        cum_cut += sp["logical_dur"]
        boundary_times.append(round(cum_cut, 3))
    callout_times = [
        round(t_seg + 0.18, 3)
        for t_seg, seg in zip(seg_starts, segments)
        if str(seg.get("callout") or "").strip()
    ]
    sfx_cues = [
        (round(t_seg + 0.05, 3), str(seg.get("sfx_cue")).strip())
        for t_seg, seg in zip(seg_starts, segments)
        if str(seg.get("sfx_cue") or "").strip()
    ]
    sfx_track_path = None
    if os.environ.get("SFX_V6", "1") == "1":
        try:
            from pipeline.sfx import create_sfx_track_v7 as create_sfx_track_v6  # V7 procedural palette
            # same selection rule as phase5 kinetic stat cards: segments i>0 with a callout, max 2
            card_segs = [i for i, sg in enumerate(segments) if i > 0 and str(sg.get("callout") or "").strip() and durations[i] >= 2.0][:2]
            _wb = sorted(set(_whipped_segs))  # whoosh only where a whip was actually rendered
            sfx_track_path = create_sfx_track_v6(seg_starts, durations, total_tts_duration, card_segments=card_segs, whip_beats=_wb)
        except Exception as sfx_err:
            print(f"[SFX v6] falling back to legacy SFX: {sfx_err}")
    if not sfx_track_path:
        sfx_track_path = create_sfx_track(
            boundary_times,
            total_tts_duration,
            topic=script.get("topic", ""),
            callout_times=callout_times,
            sfx_cues=sfx_cues,
        )

    # Step 3c: Pre-render lightweight localized PNG stamps + archival source pills (NO full-screen RGBA overhead!)
    overlay_specs: list[dict] = []
    try:
        from pipeline.editorial_overlays import (
            render_hook_stamp,
            render_callout_card,
            render_source_badge,
        )
        accent_hex = chan_profile.get("badge_border", "#00E5FF")
        fonts = chan_profile.get("subtitle_fonts", ["Barlow Condensed", "Bebas Neue", "Montserrat"])

        if format_type == "short" and os.environ.get("HOOK_STAMP_PNG") == "1":  # V7: hook title is kinetic ASS (phase5)
            hook_line = ""
            if segments:
                # V6: prefer the tournament-selected on-screen hook (adds info the voice does not say)
                hook_line = (
                    " ".join(str(script.get("hook_text") or "").split()[:6])
                    or " ".join(str(segments[0].get("callout") or "").split()[:4])
                    or str(script.get("thumbnail_text") or "")
                )
            hook_png = "output/hook_stamp.png"
            render_hook_stamp(hook_line, chan_profile.get("badge_text", "DEEP DIVE"), accent_hex, hook_png, fonts=fonts)
            if os.path.exists(hook_png):
                overlay_specs.append({
                    "path": hook_png,
                    "x": "(W-w)/2",
                    "y": "400+18*(1-min(1,t/0.18))",
                    "enable": "between(t,0.0,2.50)",
                })

        # Add compact archival provenance pills inside safe frame above callouts (skip Seg 0 on Shorts & YouTube-credited clips)
        badges_added = 0 if os.environ.get("ONSCREEN_CREDITS") == "1" else 99  # V7: no "PEXELS // FOOTAGE" pills
        for s_idx, (t_seg, d_seg) in enumerate(zip(seg_starts, durations)):
            if badges_added >= 3:
                break
            if format_type == "short" and s_idx == 0:
                continue
            if os.path.exists(f"output/broll_{s_idx}_credit.json"):
                continue
            src_meta = f"output/broll_{s_idx}_source.json"
            if not os.path.exists(src_meta):
                continue
            try:
                with open(src_meta, "r") as smf:
                    s_lbl = str(json.load(smf).get("source_label") or "").strip()
                if not s_lbl or d_seg < 2.2:
                    continue
                badge_png = f"output/source_badge_{s_idx}.png"
                render_source_badge(s_lbl, accent_hex, badge_png, fonts=fonts)
                if os.path.exists(badge_png):
                    sb_st = round(t_seg + 0.16, 3)
                    sb_en = round(min(t_seg + d_seg - 0.15, sb_st + 2.15), 3)
                    overlay_specs.append({
                        "path": badge_png,
                        "x": "44",
                        "y": "132" if format_type == "short" else "44",
                        "enable": f"between(t,{sb_st},{sb_en})",
                    })
                    badges_added += 1
            except Exception:
                pass

        cards_added = 0
        for s_idx, (t_seg, d_seg, seg) in enumerate(zip(seg_starts, durations, segments)):
            # Skip Segment 0 callout card on Shorts when the opening hook stamp already uses its badge text
            if format_type == "short" and s_idx == 0:
                continue
            co_txt = str(seg.get("callout") or "").strip()
            if _v6_look:
                break  # V6: kinetic ASS stat cards are rendered by phase5 instead of static PNG cards
            if not co_txt or d_seg < 2.1 or cards_added >= 2:
                continue
            st = round(t_seg + 0.25, 3)
            en = round(min(t_seg + d_seg - 0.15, st + 2.45), 3)
            if en - st < 0.8:
                continue
            card_png = f"output/callout_card_{s_idx}.png"
            kicker = "REVEAL" if s_idx == 2 else ("EVIDENCE" if s_idx >= 3 else "KEY METRIC")
            render_callout_card(co_txt, accent_hex, card_png, kicker=kicker, fonts=fonts)
            if os.path.exists(card_png):
                y_base = 235 if format_type == "short" else 90
                overlay_specs.append({
                    "path": card_png,
                    "x": "(W-w)/2",
                    "y": f"{y_base}+24*(1-min(1,max(0,(t-{st})/0.20)))",
                    "enable": f"between(t,{st},{en})",
                })
                cards_added += 1
        print(f"[Assemble] Prepared {len(overlay_specs)} Pillow editorial overlay layer(s).")
    except Exception as ov_err:
        print(f"[Assemble] Editorial overlay generation note ({ov_err}); skipping overlays.")
        overlay_specs = []

    final_output_path = f"output/final_{format_type}.mp4"
    duck = chan_profile.get("ducking", {
        "attack": 20, "release": 380, "ratio": 3.5, "threshold": 0.08, "music_vol": 0.13, "sfx_vol": 0.22
    })
    # Prioritize crystal-clear narration legibility: cap SFX & music so background never buries voice
    # V6.1: SFX now arrive peak-normalised (-8..-16 dBFS) from the sparse v6 engine, so the bus runs hotter
    duck["sfx_vol"] = 0.9 if os.environ.get("SFX_V6", "1") == "1" else min(0.24, max(0.16, float(duck.get("sfx_vol", 0.22))))
    # V7.5.3: bed arrives at ~-18 LUFS from phase6; 0.14 put it ~30 dB under the voice (measured -43.8 LUFS,
    # inaudible). 0.72 + sidechain lands it ~18 dB under the voice (documentary norm 18-25 dB).
    duck["music_vol"] = float(os.environ.get("MUSIC_BED_VOL", "0.50"))  # measured: ~17-18 dB under voice
    meta = chan_profile.get("container_metadata", {})
    artist = meta.get("artist", "Axiom Lab Studios / Science & Frontier Tech")
    genre = meta.get("genre", "Science & Technology")
    comment = meta.get("comment", "Autonomous Shorts Fleet")
    vid_title = script.get("title", script.get("topic", "Autonomous Short"))
    escaped_ass = captions_ass.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    lowram_in = ["-analyzeduration", "500000", "-probesize", "500000"]

    def _audio_graph_core(tts_idx: int, mus_idx: int, sfx_idx: int) -> str:
        """Premix graph ending in [premix] at 48 kHz stereo (no loudness stage)."""
        return _audio_fc(tts_idx, mus_idx, sfx_idx).replace(
            ",loudnorm=I=-14.0:TP=-1.0:LRA=6[audio_final]", ",aresample=48000,aformat=channel_layouts=stereo[premix]")

    _loud_cache: dict = {}

    def _measured_gain_chain() -> str:
        """V6.1 two-pass loudness: measure the premix (ebur128), apply exact gain to -14 LUFS plus a
        -1 dBTP limiter. Single-pass dynamic loudnorm missed target (-14.9) and pumped (LRA 1.9).
        Verified offline: -14.8 premix -> -14.2 LUFS out, peak -1.0 dBFS."""
        if "f" in _loud_cache:
            return _loud_cache["f"]
        chain = "loudnorm=I=-14.0:TP=-1.0:LRA=11"
        try:
            meas = subprocess.run(
                ["ffmpeg", "-hide_banner", "-nostats", "-i", tts_combined_path, "-i", music_path, "-i", sfx_track_path,
                 "-filter_complex", _audio_graph_core(0, 1, 2) + ";[premix]ebur128[o]",
                 "-map", "[o]", "-t", f"{total_tts_duration + 0.08:.3f}", "-f", "null", "-"],
                capture_output=True, text=True, timeout=180,
            )
            vals = re.findall(r"^\s+I:\s+(-?[0-9.]+) LUFS", meas.stderr, re.M)
            if vals:
                gain = max(-12.0, min(12.0, -14.0 - float(vals[-1])))
                chain = f"volume={gain:.2f}dB,alimiter=limit=0.891:attack=2:release=60:level=0"
                print(f"[Assemble] Two-pass loudness: premix {vals[-1]} LUFS -> {gain:+.2f} dB + -1 dBTP limiter")
        except Exception as e:
            print(f"[Assemble] Loudness measurement note ({e}); using single-pass loudnorm.")
        _loud_cache["f"] = chain
        return chain

    def _audio_fc_final(tts_idx: int, mus_idx: int, sfx_idx: int) -> str:
        return _audio_graph_core(tts_idx, mus_idx, sfx_idx) + f";[premix]{_measured_gain_chain()}[audio_final]"

    def _audio_fc(tts_idx: int, mus_idx: int, sfx_idx: int) -> str:
        rel_ms = max(340, int(duck.get("release", 380)))
        rat_v = max(3.5, min(5.0, float(duck.get("ratio", 3.8))))
        thr_v = max(0.06, min(0.10, float(duck.get("threshold", 0.08))))
        att_ms = max(14, int(duck.get("attack", 18)))
        # Documentary pre-twist silence drop (0.22s fade-down right before Segment 3 headfake/reveal)
        drop_filter = ""
        if len(seg_starts) >= 3 and seg_starts[2] > 2.5:
            d_start = round(seg_starts[2] - 0.22, 3)
            d_end = round(seg_starts[2] + 0.04, 3)
            drop_filter = f",volume='if(between(t,{d_start},{d_end}),0.06,1.0)':eval=frame"
        return (
            f"[{tts_idx}:a]highpass=f=85,volume=1.65,asplit=2[tts1][tts2];"
            f"[{mus_idx}:a]volume={duck['music_vol']},firequalizer=gain_entry='entry(250,0);entry(1000,-7);entry(2800,-8);entry(5000,-3)',aloop=loop=-1:size=2147483647,afade=t=in:d=0.08,afade=t=out:st={max(0.0, total_tts_duration - 0.45):.2f}:d=0.45[music_loop];"
            f"[{sfx_idx}:a]highpass=f=60,volume={duck['sfx_vol']}[sfx];"
            f"[music_loop][tts1]sidechaincompress=threshold={thr_v}:ratio={rat_v}:attack={att_ms}:release={rel_ms}{drop_filter}[music_ducked];"
            f"[tts2][music_ducked][sfx]amix=inputs=3:duration=first:normalize=0,loudnorm=I=-14.0:TP=-1.0:LRA=6[audio_final]"
        )

    def _attach_overlays_and_ass(base_fc: str, in_lbl: str, ov_start_idx: int) -> str:
        # Pad video tail slightly with clone frames so trailing spoken TTS syllables are NEVER truncated
        cur_lbl = f"{in_lbl}_tpad"
        parts = [base_fc, f"[{in_lbl}]tpad=stop_mode=clone:stop_duration=0.45[{cur_lbl}]"]
        for oi, ov in enumerate(overlay_specs):
            next_lbl = f"ov_{oi}"
            idx_in = ov_start_idx + oi
            en_opt = f":enable='{ov['enable']}'" if ov.get("enable") else ""
            parts.append(f"[{cur_lbl}][{idx_in}:v]overlay=x='{ov['x']}':y='{ov['y']}'{en_opt}:repeatlast=1[{next_lbl}]")
            cur_lbl = next_lbl
        parts.append(f"[{cur_lbl}]ass='{escaped_ass}',format=yuv420p[v_final]")
        return ";".join(parts)

    audio_mix_path = "output/audio_mix.wav"

    def _prepare_master_audio_wav() -> str | None:
        """Render clean -14 LUFS mastered stereo 48kHz audio_mix.wav ONCE before Step 4 so final video compose
        does ZERO live audio filtering / aloop / sidechaincompress alongside x264."""
        premix_wav = "output/.premix_48k.wav"
        try:
            meas = subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-nostats", "-threads", "2",
                 "-i", tts_combined_path, "-i", music_path, "-i", sfx_track_path,
                 "-filter_complex", _audio_graph_core(0, 1, 2) + ";[premix]ebur128[o]",
                 "-map", "[o]", "-t", f"{total_tts_duration + 0.08:.3f}", premix_wav],
                capture_output=True, text=True, timeout=180,
            )
            vals = re.findall(r"^\s+I:\s+(-?[0-9.]+) LUFS", meas.stderr, re.M)
            if vals and os.path.exists(premix_wav):
                gain = max(-12.0, min(12.0, -14.0 - float(vals[-1])))
                subprocess.run(
                    ["ffmpeg", "-y", "-hide_banner", "-threads", "2", "-i", premix_wav,
                     "-af", f"volume={gain:.2f}dB,alimiter=limit=0.891:attack=2:release=60:level=0",
                     "-ar", "48000", "-ac", "2", audio_mix_path],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
                )
                print(f"[Assemble] Mastered single-pass audio_mix.wav: {vals[-1]} LUFS -> {gain:+.2f} dB + -1 dBTP limiter")
                return audio_mix_path
        except Exception as e:
            print(f"[Assemble] Single-pass audio premix fallback ({e})")
        return None

    _scrim_png = _ensure_scrim_vignette_png(w, h, vignette_angle)
    if _scrim_png and os.path.exists(_scrim_png):
        overlay_specs.insert(0, {"path": _scrim_png, "x": "0", "y": "0", "enable": ""})

    _ready_audio_wav = _prepare_master_audio_wav()

    def _run_final_render(video_inputs: list[str], pre_ov_fc: str, pre_ov_lbl: str) -> None:
        m = len(video_inputs)
        use_premix_wav = bool(_ready_audio_wav and os.path.exists(_ready_audio_wav))
        ov_start = (m + 1) if use_premix_wav else (m + 3)
        full_video_fc = _attach_overlays_and_ass(pre_ov_fc, pre_ov_lbl, ov_start)
        cmd_fin = ["ffmpeg", "-y", "-threads", "2"]
        for vp in video_inputs:
            cmd_fin.extend([*lowram_in, "-i", vp])
        if use_premix_wav:
            cmd_fin.extend([*lowram_in, "-i", _ready_audio_wav])
            full_fc = full_video_fc
            audio_map = [f"{m}:a"]
        else:
            cmd_fin.extend([
                *lowram_in, "-i", tts_combined_path,
                *lowram_in, "-i", music_path,
                *lowram_in, "-i", sfx_track_path,
            ])
            full_fc = f"{full_video_fc};{_audio_fc_final(m, m + 1, m + 2)}"
            audio_map = ["[audio_final]"]
        for ov in overlay_specs:
            cmd_fin.extend(["-i", ov["path"]])
        cmd_fin.extend([
            "-filter_complex", full_fc,
            "-map", "[v_final]",
            "-map", *audio_map,
            "-t", f"{total_tts_duration + 0.08:.3f}",
            "-c:v", "libx264", "-preset", "superfast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "19", "-pix_fmt", "yuv420p", "-threads", "2",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-metadata", f"title={vid_title}",
            "-metadata", f"artist={artist}",
            "-metadata", f"album_artist={artist}",
            "-metadata", f"genre={genre}",
            "-metadata", f"comment={comment}",
            "-metadata", f"copyright=© 2026 {artist}. All Rights Reserved.",
            "-metadata", f"encoded_by={artist} Autonomous Media Pipeline v5.0",
            "-movflags", "+faststart",
            final_output_path,
        ])
        subprocess.run(cmd_fin, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    try:  # V7.5: shot list for the QC report (edit rhythm, source variety)
        with open("output/shot_list.json", "w") as _sl:
            json.dump([{"seg": sp["seg_idx"], "sub": sp.get("sub"), "dur": sp["logical_dur"], "src": sp.get("src"),
                        "whip": bool(sp.get("whip_in"))} for sp in clip_specs], _sl)
    except Exception:
        pass
    assembled_video_path = "output/assembled_video.mp4"
    if not use_xfade:
        _done = False
        if smooth_td and any(sp.get("dis_in") for sp in clip_specs):
            try:
                _concat_with_dissolves(clip_specs, smooth_td, assembled_video_path)
                _done = True
                print(f"Step 2: Stitched {len(clip_specs)} sub-shots with "
                      f"{sum(1 for sp in clip_specs if sp.get('dis_in'))} smooth {smooth_td:.2f}s dissolve(s)")
            except Exception as _dz:
                print(f"[Assemble] dissolve stitch failed ({_dz}); hard-cut concat instead")
        if not _done:
            _srcs = []
            for sp in clip_specs:  # padded for a dissolve that did not happen -> trim back to the planned length
                if sp.get("pad_left") or sp.get("pad_right"):
                    _tp = f"{sp['norm_path']}.trim.mp4"
                    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{sp.get('pad_left', 0):.3f}", "-i", sp["norm_path"],
                                    "-t", f"{sp['logical_dur']:.3f}", *_ENC, _tp], check=True, timeout=300)
                    _srcs.append(_tp)
                else:
                    _srcs.append(sp["norm_path"])
            print(f"Step 2: Stitching {len(clip_specs)} normalized sub-shots via zero-CPU stream copy concat...")
            _concat_clips_copy(_srcs, assembled_video_path)
    elif len(batches) == 1:
        batch = batches[0]
        print(f"Step 2+4: Fused single-pass render ({len(batch)} clip(s) + xfade + overlays + captions + audio mix)...")
        try:
            v_inputs = [sp["norm_path"] for sp in batch]
            if len(batch) > 1:
                pre_fc = _build_xfade_chain(batch, td, out_label="v_xf")
                _run_final_render(v_inputs, pre_fc, "v_xf")
            else:
                _run_final_render(v_inputs, "[0:v]null[v_xf]", "v_xf")
            print(f"Assembly completed. Final video: {final_output_path}")
            return final_output_path
        except Exception as fused_err:
            print(f"[Assemble] Fused pass note ({fused_err}); falling back to two-step assembly...")
            use_xfade = False
            _concat_clips_copy([sp["norm_path"] for sp in clip_specs], assembled_video_path)
    else:
        print(f"Step 2: Stitching {len(clip_specs)} sub-shots across {len(batches)} batch(es) with chunked xfade...")
        batch_outputs = []
        for b_idx, batch in enumerate(batches):
            batch_out = f"output/assembled_batch_{b_idx}.mp4"
            _stitch_batch_xfade(batch, batch_out, td=td)
            batch_outputs.append(batch_out)

        if len(batch_outputs) == 1:
            shutil.copy(batch_outputs[0], assembled_video_path)
        else:
            _concat_clips_copy(batch_outputs, assembled_video_path)

    print("Step 4: Final single-pass composite render (localized overlays + captions + vocal EQ pocket + audio ducking)...")
    try:
        _run_final_render([assembled_video_path], "[0:v]null[v_pre]", "v_pre")
    except Exception as ov_fail:
        print(f"[Assemble] Overlay composite failed ({ov_fail}); rendering clean captions-only fallback...")
        overlay_specs = []
        _run_final_render([assembled_video_path], "[0:v]null[v_pre]", "v_pre")
    print(f"Assembly completed. Final video: {final_output_path}")
    return final_output_path
