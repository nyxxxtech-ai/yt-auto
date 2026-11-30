"""Precise word alignment of the known script against ASR word timestamps.

Gemini audio "timestamps" drift by 0.3-1.5 s and the old greedy matcher re-used the previous
ASR index on every miss, so one mismatch shifted every later caption. This module:
  * runs local faster-whisper (base.en int8, ~140 MB RSS) once on the full take,
  * aligns script tokens to ASR tokens with difflib (global, order-preserving),
  * linearly interpolates unmatched script words between matched anchors.
Result: per-word start/end usually within ~40 ms of the audio.
"""
from __future__ import annotations

import difflib
import os
import re

_NUM = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five",
        "6": "six", "7": "seven", "8": "eight", "9": "nine", "10": "ten"}


def _norm(w: str) -> str:
    w = re.sub(r"<[^>]+>", "", str(w)).lower()
    w = re.sub(r"[^a-z0-9%]", "", w)
    return _NUM.get(w, w)


_MODEL = None


def whisper_words(audio_path: str, prompt: str = "") -> list[dict]:
    """Local faster-whisper word timestamps; [] if unavailable."""
    global _MODEL
    try:
        from faster_whisper import WhisperModel
    except Exception as e:
        print(f"[Align] faster-whisper unavailable: {e}")
        return []
    try:
        if _MODEL is None:
            name = os.environ.get("ALIGN_WHISPER_MODEL", "base.en")
            print(f"[Align] Loading faster-whisper '{name}' int8...")
            _MODEL = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=2, num_workers=1)
        import subprocess
        import numpy as np
        pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", audio_path, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                             capture_output=True, check=True, timeout=120).stdout
        audio = np.frombuffer(pcm, dtype=np.float32)  # bypasses PyAV (server's av lacks metadata_errors kwarg)
        segs, _ = _MODEL.transcribe(audio, word_timestamps=True, beam_size=1, language="en",
                                    initial_prompt=(prompt[:600] or None), condition_on_previous_text=False)
        out = []
        for s in segs:
            for w in (s.words or []):
                t = w.word.strip()
                if t:
                    out.append({"text": t, "start": float(w.start), "end": float(w.end)})
        return out
    except Exception as e:
        print(f"[Align] whisper failed: {e}")
        return []


def align(script_words: list[str], asr: list[dict], total: float | None = None) -> list[dict]:
    """Map every script word to a time span. Returns [] if too few anchors (<40%)."""
    if not script_words or not asr:
        return []
    a = [_norm(w) for w in script_words]
    b = [_norm(w["text"]) for w in asr]
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    times: list[tuple[float, float] | None] = [None] * len(a)
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            w = asr[blk.b + k]
            times[blk.a + k] = (w["start"], w["end"])
    # fuzzy pass for near-misses inside replace opcodes ("photons'" vs "photons", "1000" vs "thousand")
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace" and (i2 - i1) == (j2 - j1):
            for k in range(i2 - i1):
                w = asr[j1 + k]
                times[i1 + k] = (w["start"], w["end"])
    anchors = sum(1 for t in times if t)
    if anchors < max(2, int(0.4 * len(a))):
        return []
    end_cap = total if total is not None else asr[-1]["end"] + 0.3
    # interpolate gaps
    i = 0
    n = len(times)
    while i < n:
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < n and times[j] is None:
            j += 1
        left = times[i - 1][1] if i > 0 else (times[j][0] - 0.3 * (j - i) if j < n else 0.0)
        right = times[j][0] if j < n else min(end_cap, left + 0.32 * (j - i))
        left = max(0.0, left)
        right = max(left + 0.06 * (j - i), right)
        step = (right - left) / (j - i)
        for k in range(i, j):
            st = left + step * (k - i)
            times[k] = (st, st + step * 0.92)
        i = j
    out, last = [], 0.0
    for w, (st, en) in zip(script_words, times):
        st = max(last, st)
        en = max(st + 0.06, en)
        out.append({"word": w, "start": st, "end": en})
        last = st + 0.02
    return out


def release() -> None:
    """Free the whisper model (~250 MB) once the take is aligned; captions reuse saved timings."""
    global _MODEL
    _MODEL = None
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass
