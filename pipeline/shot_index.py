"""V9 shot index: plan B-roll from REAL SHOTS, not single frozen frames.

A contact-sheet tile is one instant; the cut that follows it lasts seconds. Every footage failure we saw came from
that blind spot (rocket-on-pad keyframe inside a 1-second montage glimpse, look-alike timelapse frames, burned-in
text appearing a second later). This module:

  1. segment()  - splits each source into scene-true shots. Encoders drop an I-frame at most hard cuts, so the
                  keyframes we already decode are the cut candidates (free). Off-rhythm keyframes with a visual
                  change are exact cuts; on-rhythm ones with a big change are resolved by a precise ffmpeg scene
                  scan of that one GOP only (time-budgeted, highest-CLIP moments first). Unresolved = the shot
                  ends at its last safe keyframe. Shots < SHOT_MIN_S are dropped (montage glimpses).
  2. windows    - long continuous shots become ~SHOT_MAX_WIN_S windows (timelapses, slow motion).
  3. strip()    - each window is shown to the storyboard model as a 3-frame filmstrip (start / middle / end) with
                  its usable length, so it sees motion, stability and text before choosing.
  4. refine()   - for the few chosen shots only, the model WATCHES a small 360p proxy of the window (native video
                  input) and returns exact in/out seconds plus subject x at in and out (for a smart pan).
Everything degrades: no CLIP -> uniform priority; scan budget spent -> conservative shot ends; video call fails
-> windows are used as-is (phase 4 still inspects and scene-trims every cut).
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import time

MIN_WIN_S = float(os.environ.get("SHOT_MIN_S", "2.0"))
MAX_WIN_S = float(os.environ.get("SHOT_MAX_WIN_S", "8.0"))
SCAN_BUDGET_S = float(os.environ.get("SHOT_SCAN_BUDGET_S", "18"))      # wall clock, per source
SEEK_BUDGET = int(os.environ.get("SHOT_STRIP_SEEKS", "4"))              # extra frame grabs, per source
FINE_BUDGET_S = float(os.environ.get("SHOT_FINE_BUDGET_S", "75"))       # proxy encodes, per scout


def _codec(path: str) -> str:
    try:
        return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                               "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20).stdout.strip().lower()
    except Exception:
        return ""


def _keyframes_av(path: str, lo: float, hi: float, cap: int) -> list[tuple[float, bytes]] | None:
    """V10: keyframe-only decode for VP9/VP8/AV1 (Wikimedia WebM). ffmpeg ignores '-skip_frame nokey' for these
    decoders (measured: a 60 s VP9 clip wrote all 1500 frames), so a long Commons source cost a FULL decode on the
    1/8 OCPU: 302 s for nothing, 467 s for one source (12-02). Demux packets, decode only the keyframe packets we
    keep (evenly spaced, at most cap): ~9x faster, constant memory. None -> caller uses the ffmpeg path."""
    try:
        import av
    except Exception:
        return None
    out: list = []
    t_end = time.monotonic() + float(os.environ.get("KF_AV_BUDGET_S", "150"))
    spacing = max(0.0, (hi - lo) / max(1, cap))
    last = -1e9
    try:
        with av.open(path) as c:
            st = c.streams.video[0]
            st.thread_type = "NONE"
            tb = st.time_base
            for pk in c.demux(st):
                if pk.pts is None or not pk.is_keyframe:
                    continue
                t = float(pk.pts * tb)
                if t < lo or t > hi or t - last < spacing:
                    continue
                if time.monotonic() > t_end:
                    print(f"[ShotIndex] keyframe budget spent at {t:.0f}s of {hi:.0f}s ({len(out)} kept)")
                    break
                try:
                    frs = st.codec_context.decode(pk)
                except Exception:
                    continue
                if not frs:
                    continue
                im = frs[0].to_image()
                w, h = im.size
                im = im.resize((320, max(2, int(round(320 * h / w / 2)) * 2)))
                b = io.BytesIO()
                im.save(b, "JPEG", quality=85)
                out.append((t, b.getvalue()))
                last = t
    except Exception as e:
        print(f"[ShotIndex] keyframe decode (av) failed: {str(e)[:100]}")
        return out or None
    return out


def all_keyframes(path: str, duration: float, cap: int = 400) -> list[tuple[float, bytes]]:
    """Every codec keyframe (time, 320 px JPEG), intro/outro trimmed. Same decode cost as the old sampler."""
    if _codec(path) in ("vp9", "vp8", "av1"):
        _cap = min(cap, int(os.environ.get("KF_CAP", "42")), max(24, int(duration / 1.5)))
        _t = time.monotonic()
        r = _keyframes_av(path, duration * 0.03, duration * 0.95, _cap)
        if r:
            print(f"[ShotIndex] {len(r)} keyframes (keyframe-only decode) in {time.monotonic() - _t:.0f}s")
            return r
    tmpd = path + "_kfall"
    os.makedirs(tmpd, exist_ok=True)
    try:
        r = subprocess.run(["ffmpeg", "-v", "info", "-threads", "2", "-skip_frame", "nokey", "-i", path,
                            "-vf", "scale=320:-2,showinfo", "-fps_mode", "vfr", "-q:v", "4",
                            os.path.join(tmpd, "k_%04d.jpg")], capture_output=True, text=True, timeout=180)
        times = [float(m) for m in re.findall(r"pts_time:(-?[\d.]+)", r.stderr)]
        files = sorted(f for f in os.listdir(tmpd) if f.endswith(".jpg"))
        lo, hi = duration * 0.03, duration * 0.95
        out = []
        for t, f in zip(times, files):
            if lo <= t <= hi:
                with open(os.path.join(tmpd, f), "rb") as fh:
                    out.append((t, fh.read()))
        out.sort(key=lambda x: x[0])
        # V9.35: VP9/WebM sources (Wikimedia) can carry 4 keyframes per second; 400 CLIP passes on this CPU took
        # 99 s for ONE source. ~1.3 keyframes/s is ample for shot boundaries (sub-0.75 s shots are montage anyway).
        # V9.42: one keyframe per ~1.5 s, at most 150 per source. A Wikimedia source still sent 400 keyframes through
        # CLIP (356 s of an 882 s storyboard). Shots < MIN_WIN_S (3 s) are discarded anyway and the exact in/out come
        # from the native-video fine pass + ffmpeg scene bounds, so this finds the same usable shots.
        cap = min(cap, int(os.environ.get("KF_CAP", "42")), max(24, int(duration / 1.5)))
        if len(out) > cap:
            step = len(out) / cap
            out = [out[int(i * step)] for i in range(cap)]
        return out
    except Exception:
        return []
    finally:
        subprocess.run(["rm", "-rf", tmpd])


def _feat(b: bytes):
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(b)).convert("RGB")
    g = np.asarray(im.convert("L").resize((32, 32)), dtype=float)
    hsv = np.asarray(im.convert("HSV").resize((64, 64)))
    h = np.concatenate([np.histogram(hsv[..., c], bins=16, range=(0, 255))[0] for c in range(3)]).astype(float)
    return g, h / max(1.0, h.sum())


def _dist(a, b) -> tuple[float, float]:
    import numpy as np
    return float(np.mean(np.abs(a[0] - b[0]))), float(0.5 * np.abs(a[1] - b[1]).sum())


def _scan(path: str, a: float, b: float) -> list[float]:
    """Exact hard cuts in (a, b+0.25] (the +0.25 catches a cut sitting exactly on the closing keyframe)."""
    ln = max(0.3, b - a + 0.25)
    try:
        r = subprocess.run(["ffmpeg", "-v", "info", "-nostats", "-skip_loop_filter", "all", "-ss", f"{a:.2f}", "-i", path,
                            "-t", f"{ln:.2f}", "-vf", "setpts=PTS-STARTPTS,scale=96:-2,select='gt(scene,0.35)',showinfo",
                            "-an", "-f", "null", "-"], capture_output=True, text=True, timeout=120)
        return [a + float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stderr) if 0.05 < float(x) < ln]
    except Exception:
        return []


SEM_SAME = float(os.environ.get("SHOT_SEM_SAME", "0.88"))   # CLIP cosine: same shot, things moving
SEM_DIFF = float(os.environ.get("SHOT_SEM_DIFF", "0.55"))   # CLIP cosine: different scene, no scan needed
SEM_CUT = float(os.environ.get("SHOT_SEM_CUT", "0.75"))     # scan found no hard cut but content changed: dissolve


def segment(path: str, duration: float, kfs: list[tuple[float, bytes]], prio: list[float] | None = None,
            emb=None) -> list[dict]:
    """Scene-true windows [{start, end, seg, kf:[idx...]}] in time order. emb = L2-normalised CLIP embeddings of
    the keyframes (optional): calibrated on real sources, continuous motion stays >= 0.90 cosine while dissolves
    and cuts the scene filter misses fall to 0.4-0.6 (pixel/histogram diffs cannot tell those apart)."""
    n = len(kfs)
    lo, hi = duration * 0.03, duration * 0.95
    if n == 0:
        return []
    if n == 1:
        segs = [(max(lo, kfs[0][0]), hi)]
    else:
        F = [_feat(b) for _, b in kfs]
        gaps = sorted(kfs[i][0] - kfs[i - 1][0] for i in range(1, n))
        gop = gaps[int(0.8 * (len(gaps) - 1))]
        edge = [("same", [])] * n  # edge[i] = what happens between keyframe i-1 and i
        for i in range(1, n):
            g, h = _dist(F[i - 1], F[i])
            if g < 12 and h < 0.18:
                edge[i] = ("same", [])
            elif kfs[i][0] - kfs[i - 1][0] < 0.85 * gop:
                edge[i] = ("cut", [kfs[i][0]])          # encoder-inserted (off-rhythm) I-frame = hard cut
            else:
                edge[i] = ("soft", [])                  # big change across a full GOP: motion or a cut
            if emb is not None and edge[i][0] == "soft":
                cos = float(emb[i - 1] @ emb[i])
                if cos >= SEM_SAME:
                    edge[i] = ("same", [])              # same content moving: no scan needed
                elif cos < SEM_DIFF:
                    edge[i] = ("hard", [])              # clearly another scene: boundary, no scan needed
        order = sorted(range(n), key=lambda i: -(prio[i] if prio and i < len(prio) else 0.0))
        t_end = time.monotonic() + SCAN_BUDGET_S
        scanned = set()
        for i in order:
            if time.monotonic() > t_end:
                break
            for e in range(max(1, i - 1), min(n, i + 4)):   # around the best moments: 1 GOP back, 3 forward
                if e in scanned or time.monotonic() > t_end:
                    continue
                kind = edge[e][0]
                if kind == "soft":
                    c = _scan(path, kfs[e - 1][0], kfs[e][0])
                    if c:
                        edge[e] = ("cut", c,
                                   _changed(path, max(c) + 0.15, kfs[e], F[e], emb[e] if emb is not None else None),
                                   _changed(path, min(c) - 0.2, kfs[e - 1], F[e - 1],
                                            emb[e - 1] if emb is not None else None))
                    elif emb is not None and (float(emb[e - 1] @ emb[e]) < SEM_CUT
                                              or _dist(F[e - 1], F[e])[1] >= 0.35):
                        # no hard cut, but meaning or colour changed: a dissolve (rocket on pad -> lunar rover
                        # scored 0.81 cosine yet its colour histogram moved 0.38; real motion stays < 0.35
                        # unless CLIP already called it the same shot at >= SEM_SAME)
                        edge[e] = ("hard", [])
                    else:
                        edge[e] = ("same", [])
                    scanned.add(e)
                elif kind == "cut" and kfs[e][0] - kfs[e - 1][0] > 0.6:
                    # an off-rhythm I-frame proves a cut AT t_e, not that the gap before it holds no other cut
                    c = _scan(path, kfs[e - 1][0], kfs[e][0])
                    extra = [x for x in c if x < kfs[e][0] - 0.2]
                    edge[e] = ("cut", sorted(set([kfs[e][0]] + extra)))
                    scanned.add(e)
        segs, cur = [], max(lo, kfs[0][0])
        for i in range(1, n):
            kind, cuts = edge[i][0], edge[i][1]
            if kind == "same":
                continue
            if kind == "cut":
                head_bad = len(edge[i]) > 3 and edge[i][3]
                for j, c in enumerate(sorted(cuts)):
                    # head_bad: just before the first cut it is no longer keyframe i-1's scene (a dissolve
                    # happened earlier): trust only up to that keyframe
                    end = (kfs[i - 1][0] + 0.1) if (j == 0 and head_bad) else (c - 0.05)
                    if end > cur:
                        segs.append((cur, end))
                    cur = c + 0.05
                if len(edge[i]) > 2 and edge[i][2]:
                    cur = kfs[i][0]  # what follows the cut is not what keyframe i shows: drop that stretch
            else:  # unresolved: only footage up to the last safe keyframe is trusted
                segs.append((cur, kfs[i - 1][0] + 0.1))
                cur = kfs[i][0]
        segs.append((cur, hi))
    wins = []
    for si, (a, b) in enumerate(segs):
        if b - a < MIN_WIN_S:
            continue
        if b - a <= MAX_WIN_S * 1.5:
            parts = [(a, b)]
        else:  # long continuous shot (timelapse / slow motion): fixed windows, look-alikes removed later
            k = int((b - a) // MAX_WIN_S)
            parts = [(a + j * MAX_WIN_S, min(b, a + (j + 1) * MAX_WIN_S)) for j in range(k)]
            if b - parts[-1][1] >= MIN_WIN_S:
                parts.append((parts[-1][1], b))
        for (wa, wb) in parts:
            wins.append({"start": round(wa, 2), "end": round(wb, 2), "seg": si,
                         "kf": [i for i, (t, _) in enumerate(kfs) if wa - 0.01 <= t <= wb]})
    return wins


def _changed(path: str, t: float, kf: tuple, feat_kf, emb_kf) -> bool:
    """Is the frame at t a different scene from keyframe kf (colour histogram >= 0.35 or CLIP < SEM_CUT)? Used
    right after and right before a found cut: dissolves the scene filter cannot see live there."""
    if abs(kf[0] - t) <= 0.45:
        return False
    b = _grab(path, t)
    if not b:
        return True
    try:
        if _dist(_feat(b), feat_kf)[1] >= 0.35:
            return True
        if emb_kf is not None:
            from pipeline import clip_rank
            e = clip_rank.embed_images([b])
            if e is not None and float(e[0] @ emb_kf) < SEM_CUT:
                return True
    except Exception:
        return True
    return False


def _grab(path: str, t: float) -> bytes | None:
    try:
        b = subprocess.run(["ffmpeg", "-v", "error", "-threads", "2", "-ss", f"{max(0.0, t):.2f}", "-i", path, "-frames:v", "1",
                            "-vf", "scale=320:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                           capture_output=True, timeout=25).stdout
        return b or None
    except Exception:
        return None


def strip_frames(path: str, win: dict, kfs: list[tuple[float, bytes]], seeks: list[int]) -> list[bytes]:
    """Start / middle / end of the window: keyframes when the window has them, else <= 1 extra grab."""
    ks = [kfs[i] for i in win["kf"]]
    if len(ks) >= 3:
        pick = [ks[0], ks[len(ks) // 2], ks[-1]]
        return [b for _, b in pick]
    frames = [b for _, b in ks[:2]]
    if seeks[0] > 0:
        b = _grab(path, win["end"] - 0.4)
        seeks[0] -= 1
        if b:
            frames.append(b)
    if not frames:
        b = _grab(path, win["start"] + 0.3)
        if b:
            frames.append(b)
    return frames


def strip_sheet(tiles: list[tuple[str, float, list[bytes]]]) -> bytes:
    """Rows of 2 filmstrips; each strip = up to 3 frames of ONE shot + yellow 'V2-S07  6.4s' label."""
    from PIL import Image, ImageDraw
    fw = 192
    rows = []
    for lab, dur, frames in tiles:
        ims = [Image.open(io.BytesIO(b)).convert("RGB") for b in frames[:3]]
        ims = [im.resize((fw, max(1, int(im.height * fw / im.width)))) for im in ims]
        fh = max(im.height for im in ims)
        strip = Image.new("RGB", (fw * 3 + 8, fh + 24), (0, 0, 0))
        for j, im in enumerate(ims):
            strip.paste(im, (j * (fw + 4), 24))
        d = ImageDraw.Draw(strip)
        d.text((4, 5), f"{lab}   {dur:.1f}s", fill=(255, 255, 0))
        rows.append(strip)
    cols = 2
    sw = max(s.width for s in rows)
    sh = max(s.height for s in rows)
    sheet = Image.new("RGB", (cols * (sw + 10), ((len(rows) + cols - 1) // cols) * (sh + 10)), (0, 0, 0))
    for k, s in enumerate(rows):
        sheet.paste(s, ((k % cols) * (sw + 10), (k // cols) * (sh + 10)))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=82)
    return buf.getvalue()


def _proxy(path: str, a: float, b: float) -> bytes | None:
    """Tiny 360p / 6 fps / silent proxy of a window for the model to watch (~100-300 KB)."""
    out = f"{path}_px_{int(a * 100)}.mp4"
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-threads", "2", "-ss", f"{a:.2f}", "-i", path, "-t", f"{max(0.5, b - a):.2f}",
                        "-vf", "fps=6,scale=-2:360", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
                        "-pix_fmt", "yuv420p", out], check=True, timeout=90)
        with open(out, "rb") as f:
            return f.read()
    except Exception:
        return None
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


def _overlay_box(v):
    try:
        x0, y0, x1, y1 = (max(0.0, min(1.0, float(z))) for z in list(v)[:4])
    except (TypeError, ValueError):
        return None
    if x1 - x0 < 0.005 or y1 - y0 < 0.005:
        return None
    return x0, y0, x1, y1


def _overlay_visible(ov: tuple, sh: dict, m: dict) -> str:
    """V10: '' if the burned-in mark stays outside what the viewer sees, else why it is visible. Mirrors the cut in
    yt_moments (scale to 1.12x the 1920 canvas height, crop 1080 wide at x = (iw-1080)*sx, panned sx0 -> sx1).
    12-02/03: 'watermark top right' rejections cost whole topics although a 9:16 crop never showed the corner."""
    W, H = int(m.get("width") or 0), int(m.get("height") or 0)
    if not sh.get("_crop_view") or not (W > H > 0):
        return "in a full-frame shot"
    frac = min(1.0, 1080.0 * H / (W * 1920.0 * 1.12))
    lo, hi = sorted((float(sh.get("sx0", 0.5)), float(sh.get("sx1", sh.get("sx0", 0.5)))))
    wx0, wx1 = (1 - frac) * lo, (1 - frac) * hi + frac
    yk = (1 - 1 / 1.12) / 2
    mg = float(os.environ.get("OVERLAY_MARGIN", "0.03"))
    x0, y0, x1, y1 = ov
    if x0 < wx1 + mg and x1 > wx0 - mg and y0 < 1 - yk + mg and y1 > yk - mg:
        return f"inside the vertical crop (mark x {x0:.2f}-{x1:.2f}, view x {wx0:.2f}-{wx1:.2f})"
    return ""


def refine(shots: list[dict], metas: dict, subject: str, hook_first: bool = False) -> int:
    """Native-video fine pass on the chosen shots: exact in/out + subject x at in/out. Mutates shots in place
    (adds in/out/sx0/sx1, or bad=True). Returns how many shots were refined. Never raises."""
    if os.environ.get("SHOT_FINE_PASS", "1") != "1" or not shots:
        return 0
    try:
        from pipeline.config import GEMINI_API_BASE, GEMINI_FLASH
        from pipeline.gemini import VISION_MODELS, _post_with_rotation
    except Exception:
        return 0
    parts, clips, t_end = [], [], time.monotonic() + FINE_BUDGET_S
    for k, sh in enumerate(shots, 1):
        if time.monotonic() > t_end:
            break
        m = metas.get(sh["id"]) or {}
        a, b = float(sh.get("start", sh["t"])), float(sh.get("end", sh["t"] + 6))
        b = min(b, a + 10.0)
        px = _proxy(m.get("path", ""), a, b) if m.get("path") else None
        if not px:
            continue
        clips.append((f"C{k}", sh, a, b))
        _W, _H = int(m.get("width") or 0), int(m.get("height") or 0)
        sh["_crop_view"] = _W > _H > 0 and _H >= int(os.environ.get("FOOTAGE_FIT_BELOW_H", "1000"))
        _hk = (" THIS IS THE OPENING HOOK SHOT: the window must START inside the action, at most 0.3 s before its "
               "most striking moment (impact, burst, strike, peak motion), never on a calm lead-in; viewers swipe "
               "away in under 2 s.") if (hook_first and k == 1) else ""
        parts.append({"text": f"CLIP C{k} ({b - a:.1f} s, VIEW: {'vertical crop' if sh['_crop_view'] else 'full frame'})."
                              f" Planned to show: {sh.get('shows', '')}.{_hk}"})
        parts.append({"inlineData": {"mimeType": "video/mp4", "data": base64.b64encode(px).decode()}})
    if not clips:
        return 0
    prompt = (
        f"You are the picture editor of a premium documentary Short about {subject}. Watch each clip. For each, find "
        "the best CONTINUOUS window to use: subject clearly visible and in focus, the action at its most striking, "
        "no hard cut or transition inside the window, no burned-in text/subtitles/logos/watermarks, no presenter "
        "talking to camera, no black/white flash frames. Prefer the longest such window up to the full clip.\n"
        "Times are seconds from the START of that clip (decimals allowed). subject_x_in / subject_x_out = horizontal "
        "centre (0..1) of the main subject at the window's first and last moment (for a vertical 9:16 crop).\n"
        "VIEW = what the viewer will see. 'vertical crop': the vertical video shows ONLY a strip about 28% of the frame "
        "width that follows the subject, so a logo/watermark/text that stays in the outer left or right part of the "
        "frame is cropped away: do NOT reject the clip for it, report it in overlay. 'full frame': the whole frame is "
        "visible, so any burned-in logo/watermark/text inside the window -> ok=false.\n"
        "overlay = [x0, y0, x1, y1] (0..1) box around any burned-in logo/watermark/text visible inside the chosen "
        "window, else null.\n"
        "ok=false if no usable window of at least 2.5 s exists, or the clip does not show what was planned.\n"
        "shows = what the chosen window LITERALLY shows, as you watched it (<= 16 words: colours, objects, action; "
        "e.g. 'colourful swirling bubble film under a dark sky', never a guess).\n"
        'Return ONLY JSON: {"clips": [{"clip": "C1", "ok": true, "in": 0.6, "out": 6.2, "subject_x_in": 0.45, '
        '"subject_x_out": 0.55, "shows": "", "overlay": null, "issue": ""}]}')
    payload = {"contents": [{"parts": [{"text": prompt}] + parts}],
               "generationConfig": {"temperature": 0.1, "maxOutputTokens": 4096, "responseMimeType": "application/json",
                                    "thinkingConfig": {"thinkingBudget": 512}}}
    obj = {}
    from pipeline.gemini import rotate_models as _rmv
    _call_end = time.monotonic() + float(os.environ.get("SHOT_FINE_CALL_BUDGET_S", "240"))
    for model in [m for m in _rmv([GEMINI_FLASH]) if m in VISION_MODELS or m == GEMINI_FLASH]:  # V9.44 health-ordered
        if time.monotonic() > _call_end:
            # V10.13: 12-03 Pele run - '503 high demand' on every model turned one watch into 653 s. The watch only
            # REFINES (exact in/out, subject x); without it the shots stay as planned, never rejected.
            print(f"[ShotIndex] fine pass budget spent (Gemini overloaded); {len(clips)} shot(s) keep their planned windows")
            break
        try:
            r = _post_with_rotation(f"{GEMINI_API_BASE}/models/{model}:generateContent?key={{key}}", payload, timeout=150)
            if r is None or r.status_code != 200:
                continue
            out = r.json()["candidates"][0]["content"].get("parts", [])
            txt = "".join(p.get("text", "") for p in out if not p.get("thought"))
            i0 = txt.find("{")
            if i0 >= 0:
                obj, _ = json.JSONDecoder().raw_decode(txt[i0:])
                break
        except Exception as e:
            print(f"[ShotIndex] fine pass {model} failed: {str(e)[:120]}")
    done = 0
    by = {str(c.get("clip")): c for c in (obj.get("clips") or []) if isinstance(c, dict)} if isinstance(obj, dict) else {}
    for lab, sh, a, b in clips:
        c = by.get(lab)
        if not c:
            continue
        if c.get("ok") is False:
            sh["bad"] = str(c.get("issue") or "fine pass: no usable window")[:120]
            print(f"[ShotIndex] {sh.get('tile')} rejected on watch: {sh['bad']}")
            continue
        try:
            i_, o_ = max(0.0, float(c.get("in", 0))), min(b - a, float(c.get("out", b - a)))
        except (TypeError, ValueError):
            continue
        if o_ - i_ < 2.4:
            continue
        sh["in"], sh["out"] = round(a + i_, 2), round(a + o_, 2)
        _sw = re.sub(r"\s+", " ", str(c.get("shows") or "")).strip()
        if 3 <= len(_sw.split()) <= 24:  # V9.27: the WATCHED description replaces the 3-still guess (show-tell uses it)
            sh["shows_storyboard"] = sh.get("shows", "")
            sh["shows"] = _sw[:160]
        for k_, src in (("sx0", "subject_x_in"), ("sx1", "subject_x_out")):
            try:
                sh[k_] = max(0.0, min(1.0, float(c.get(src))))
            except (TypeError, ValueError):
                sh[k_] = sh.get("subject_x", 0.5)
        _ov = _overlay_box(c.get("overlay"))
        if _ov:
            _why = _overlay_visible(_ov, sh, metas.get(sh["id"]) or {})
            if _why:
                sh["bad"], sh["overlay_in_crop"] = f"burned-in logo/text {_why}", True
                print(f"[ShotIndex] {sh.get('tile')} rejected on watch: {sh['bad']}")
                sh.pop("in", None), sh.pop("out", None)
                continue
            print(f"[ShotIndex] {sh.get('tile')}: overlay at x {_ov[0]:.2f}-{_ov[2]:.2f} stays outside the vertical crop (kept)")
        done += 1
        print(f"[ShotIndex] {sh.get('tile')} watched: use {sh['in']:.1f}-{sh['out']:.1f}s "
              f"(x {sh['sx0']:.2f}->{sh['sx1']:.2f})")
    return done
