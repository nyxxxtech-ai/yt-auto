"""V7.5 deterministic per-element QC: every part of the Short is measured against a numeric spec.

The Judge AI looks at pictures; it cannot hear loudness, count shot lengths, read caption timing or check a
title against the house rules. This report does, with ffmpeg/ffprobe + the run's own artifacts (~10 s CPU).
HARD failures block publishing (run_generate exits 1); SOFT findings are logged and saved for review.
Output: output/qc_report.json.
"""
from __future__ import annotations

import json
import os
import re
import subprocess


def _probe(path: str) -> dict:
    try:
        return json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,r_frame_rate:format=duration",
             "-of", "json", path], timeout=60))
    except Exception:
        return {}


def _loudness_and_black(path: str, dur: float) -> tuple[float | None, float | None, float]:
    """Single-pass fused blackdetect + ebur128 measurement (-threads 2)."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-threads", "2", "-i", path,
             "-vf", "blackdetect=d=0.3:pix_th=0.08", "-af", "ebur128=peak=true", "-f", "null", "-"],
            capture_output=True, text=True, timeout=240,
        )
        err = r.stderr or ""
        tail = err[err.rfind("Summary:"):]
        i = re.search(r"I:\s+(-?[\d.]+) LUFS", tail)
        p = re.search(r"Peak:\s+(-?[\d.]+) dBFS", tail)
        tot = sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", err))
        return (float(i.group(1)) if i else None, float(p.group(1)) if p else None, tot / max(dur, 0.1))
    except Exception:
        return None, None, 0.0


def _loudness(path: str) -> tuple[float | None, float | None]:
    l, p, _ = _loudness_and_black(path, 1.0)
    return l, p


def _black_frac(path: str, dur: float) -> float:
    _, _, bf = _loudness_and_black(path, dur)
    return bf


def run(final_video: str, script: dict, thumbnail: str | None, fmt: str = "short") -> dict:
    hard, soft, m = [], [], {}
    pj = _probe(final_video)
    vs = [s for s in pj.get("streams", []) if s.get("codec_type") == "video"]
    aus = [s for s in pj.get("streams", []) if s.get("codec_type") == "audio"]
    dur = float((pj.get("format") or {}).get("duration") or 0)
    m["duration_s"] = round(dur, 2)
    # 1. container / picture
    if not vs or not aus:
        hard.append("missing video or audio stream")
    else:
        w, h = int(vs[0].get("width") or 0), int(vs[0].get("height") or 0)
        m["resolution"] = f"{w}x{h}"
        if fmt == "short" and (w, h) != (1080, 1920):
            hard.append(f"resolution {w}x{h} != 1080x1920")
    if fmt == "short" and not (12 <= dur <= 60):
        hard.append(f"duration {dur:.1f}s outside 12-60 s")
    lufs, peak, bf = _loudness_and_black(final_video, dur)
    m["black_frac"] = round(bf, 3)
    if bf > 0.05:
        hard.append(f"{bf:.0%} black frames")
    # 2. sound
    m["lufs"], m["peak_dbfs"] = lufs, peak
    if lufs is None:
        soft.append("loudness unmeasured")
    elif not (-16.0 <= lufs <= -12.0):
        hard.append(f"loudness {lufs} LUFS outside -16..-12")
    elif not (-15.0 <= lufs <= -13.0):
        soft.append(f"loudness {lufs} LUFS off -14 target")
    if peak is not None and peak > -0.3:
        hard.append(f"true peak {peak} dBFS clips")
    # 3. edit rhythm
    try:
        shots = json.load(open("output/shot_list.json"))
        lens = [float(s["dur"]) for s in shots]
        m["shots"] = len(lens)
        m["avg_shot_s"] = round(sum(lens) / max(1, len(lens)), 2)
        m["max_shot_s"] = round(max(lens), 2) if lens else 0
        if lens and max(lens) > 4.5:
            soft.append(f"longest shot {max(lens):.1f}s (> 4.5 s holds attention poorly)")
        if lens and m["avg_shot_s"] > 2.8:
            soft.append(f"average shot {m['avg_shot_s']}s (target <= 2.5 s)")
        srcs = [s.get("src") for s in shots]
        reuse = len(srcs) - len(set(srcs))
        m["distinct_sources"] = len(set(srcs))
    except Exception:
        soft.append("shot list unavailable")
    # 4. B-roll provenance
    import glob
    cards = [f for f in glob.glob("output/broll_*.jpg") if re.fullmatch(r"broll_\d+\.jpg", os.path.basename(f))]
    holds = 0
    for f in glob.glob("output/broll_*_winner.json"):
        try:
            if json.load(open(f)).get("source") == "HOLD":
                holds += 1
        except Exception:
            pass
    m["still_cards"], m["holds"] = len(cards), holds
    flags = glob.glob("output/broll_*_card.flag")
    if flags:
        hard.append(f"{len(flags)} placeholder text card(s) in the final cut")
    elif cards:
        soft.append(f"{len(cards)} still-photo segment(s)")
    if holds >= 2:
        soft.append(f"{holds} segments are holds from other segments")
    # 5. captions sync
    try:
        wt = json.load(open("output/word_timings.json"))
        n_words = sum(len(v) for v in wt.values()) if isinstance(wt, dict) else len(wt)
        m["aligned_words"] = n_words
    except Exception:
        soft.append("no whisper word timings (captions on fallback timing)")
    # 6. words: title / hook
    title = str(script.get("title") or "")
    m["title"] = title
    from pipeline.creative_director import HYPE_RE, _EMOJI_RE
    if not (12 <= len(title) <= 60):
        hard.append(f"title length {len(title)}")
    if HYPE_RE.search(title) or _EMOJI_RE.search(title):
        soft.append("title contains hype/emoji")
    segs = script.get("segments") or []
    hook = str((segs[0] if segs else {}).get("narration") or "")
    m["hook"] = hook
    if len(hook.split()) > 13:
        soft.append(f"hook {len(hook.split())} words (target 6-10)")
    try:  # V8.4: a phrase spoken twice reads as broken writing
        from pipeline.phase2_script import _any_repeat
        reps = [g for j in range(1, len(segs)) for i in range(j)
                for g in [_any_repeat(str(segs[i].get("narration", "")), str(segs[j].get("narration", "")))] if g]
        if reps:
            hard.append(f"script repeats phrase(s): {reps[:3]}")
    except Exception:
        pass
    if fmt == "short" and 0 < dur < 22:
        soft.append(f"short is only {dur:.1f}s (target 25-35 s)")
    fg = script.get("fact_gate")
    m["fact_gate"] = fg
    if fg == "fail":
        hard.append("final fact gate still finding false claims")
    elif fg in (None, "unchecked"):
        soft.append("final fact gate did not run")
    if any(s.get("verified") is False for s in segs):
        soft.append("fact-check rewrote at least one line")
    # 7. thumbnail
    if thumbnail and os.path.exists(thumbnail):
        sz = os.path.getsize(thumbnail)
        m["thumb_bytes"] = sz
        if sz >= 2_000_000:
            hard.append("thumbnail >= 2 MB (YouTube rejects)")
        try:
            from PIL import Image
            tw, th = Image.open(thumbnail).size
            m["thumb_size"] = f"{tw}x{th}"
            if fmt == "short" and th <= tw:
                soft.append("thumbnail not vertical")
        except Exception:
            pass
    else:
        soft.append("no custom thumbnail")
    # 8. credits
    try:
        fc = json.load(open("output/footage_credits.json"))
        nolic = [c for c in fc if not c.get("license") and "pexels" not in str(c.get("url", "")).lower()
                 and "pixabay" not in str(c.get("url", "")).lower()]
        m["credits"] = len(fc)
        if nolic:
            soft.append(f"{len(nolic)} credit(s) without licence text")
    except Exception:
        pass
    rep = {"pass": not hard, "hard": hard, "soft": soft, "metrics": m}
    try:
        with open("output/qc_report.json", "w") as f:
            json.dump(rep, f, indent=2)
    except Exception:
        pass
    print(f"[QC] {'PASS' if not hard else 'FAIL'} | " + ", ".join(f"{k}={v}" for k, v in m.items() if k not in ("title", "hook")))
    for x in hard:
        print(f"[QC] HARD: {x}")
    for x in soft:
        print(f"[QC] soft: {x}")
    return rep
