import os
import json
import re
import soundfile as sf
import subprocess
from typing import List, Dict, Any

from pipeline.config import get_channel_profile


def resolve_installed_font(candidates: List[str], default_font: str = "DejaVu Sans") -> str:
    """Finds the best available font from candidates on this system."""
    try:
        out = subprocess.check_output(["fc-list", ":", "family"], text=True, stderr=subprocess.DEVNULL)
        installed = {f.strip().lower() for line in out.splitlines() for f in line.split(",")}
        for c in candidates:
            if c.strip().lower() in installed:
                return c.strip()
    except Exception:
        pass
    return candidates[0] if candidates else default_font


POWER_WORDS = {
    "TRUTH", "SECRET", "SHOCKING", "DANGEROUS", "CRITICAL", "BRUTAL", "SURPRISING",
    "REVEALED", "WARNING", "CAUTION", "ACCIDENT", "CRASH", "SAFE", "SAFETY",
    "IMPOSSIBLE", "MYSTERY", "KILL", "DIED", "ALIVE", "DEATH", "BANNED", "ZERO",
    "PROVEN", "HIDDEN", "DESTROYED", "BREAKTHROUGH", "DISCOVERY", "UNCOVERED",
    "LIE", "LIES", "TWICE", "EXPLODED", "BRAINS", "SUPERPOWER", "HOT", "ANOMALY",
    "MONSTER", "WEAPON", "MILLION", "BILLION", "TRILLION", "ANCIENT", "EXTINCT",
    "NEVER", "EVERY", "INSTANTLY", "DEADLY", "FREEZES", "MELTS", "SNAPS", "GHOST"
}

ALERT_WORDS = {
    "DANGER", "DANGEROUS", "DEADLY", "FATAL", "KILL", "DIED", "DEATH", "BANNED",
    "ZERO", "CRASH", "COLLAPSE", "CRITICAL", "WARNING", "CAUTION", "DESTROYED",
    "EXPLODED", "MELTS", "SNAPS", "LIE", "LIES", "TRAP", "NEVER", "BRUTAL"
}

PROOF_WORDS = {
    "PROVEN", "BREAKTHROUGH", "DISCOVERY", "UNCOVERED", "REVEALED", "ALIVE",
    "SOLVED", "SHIELD", "SECRET", "TRUTH", "VERIFIED", "SAFE", "SAFETY"
}


def fmt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def align_words(script_words: List[str], whisper_words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    aligned = []
    ns = len(script_words)
    nw = len(whisper_words)
    if ns == 0 or nw == 0:
        return []

    w_idx = 0
    for s_idx, s_word in enumerate(script_words):
        best_w_idx = w_idx
        best_score = 0
        for candidate_idx in range(max(0, w_idx - 4), min(nw, w_idx + 15)):
            w_word = whisper_words[candidate_idx]["text"].strip(".,!?\"'()").upper()
            s_word_clean = s_word.strip(".,!?\"'()").upper()
            if w_word == s_word_clean:
                score = 3
            elif w_word and s_word_clean and (w_word in s_word_clean or s_word_clean in w_word):
                score = 2
            else:
                score = 0
            if score > best_score:
                best_score = score
                best_w_idx = candidate_idx
        if best_score > 0:
            w_idx = best_w_idx
        clamped_w_idx = min(max(0, w_idx), nw - 1)
        st = float(whisper_words[clamped_w_idx]["start"])
        en = float(whisper_words[clamped_w_idx]["end"])
        aligned.append({
            "word": s_word,
            "start": st,
            "end": max(st + 0.08, en),
        })
        w_idx = clamped_w_idx + 1
    return aligned


def _vad_syllable_timing(audio_path: str, script_words: List[str], duration: float) -> List[Dict[str, Any]]:
    """
    Speech-activity-anchored fallback when cloud/local STT is unavailable.
    Uses a zero-RAM 25ms RMS energy envelope on the WAV waveform so captions
    track real spoken islands instead of linearly illuminating across silent pauses.
    """
    if not script_words:
        return []
    weights = [
        max(2.0, float(len(re.sub(r"[^a-zA-Z0-9]", "", w))))
        + (1.2 if w.endswith((".", "!", "?", ",")) else 0.0)
        for w in script_words
    ]
    total_w = sum(weights) or 1.0

    try:
        import numpy as np
        data, sr = sf.read(audio_path, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        win = max(1, int(sr * 0.025))
        n_win = max(1, len(data) // win)
        trimmed = data[: n_win * win].reshape(n_win, win)
        rms = np.sqrt(np.mean(trimmed ** 2, axis=1) + 1e-12)
        thr = max(0.012, float(np.percentile(rms, 85)) * 0.14)
        active = rms > thr

        # Merge short gaps < 0.12s (5 windows) so rapid consonants stay continuous
        active_indices = np.where(active)[0]
        if len(active_indices) >= 2:
            segments: List[tuple[int, int]] = []
            s0 = int(active_indices[0])
            p0 = s0
            for idx in active_indices[1:]:
                if int(idx) - p0 > 5:
                    segments.append((s0, p0 + 1))
                    s0 = int(idx)
                p0 = int(idx)
            segments.append((s0, p0 + 1))

            # Map fractional cumulative weights proportionally inside total voiced time
            win_dur = win / float(sr)
            voiced_spans = [(st * win_dur, min(duration, en * win_dur)) for st, en in segments]
            voiced_total = sum(max(0.04, en - st) for st, en in voiced_spans)
            if voiced_total > duration * 0.28:
                def _voiced_to_wall(v_pos: float) -> float:
                    acc = 0.0
                    for st, en in voiced_spans:
                        span_d = max(0.04, en - st)
                        if v_pos <= acc + span_d:
                            return st + (v_pos - acc)
                        acc += span_d
                    return voiced_spans[-1][1]

                out = []
                cum_w = 0.0
                for word, wt in zip(script_words, weights):
                    st_t = _voiced_to_wall(voiced_total * (cum_w / total_w))
                    cum_w += wt
                    en_t = _voiced_to_wall(voiced_total * (cum_w / total_w))
                    out.append({"word": word, "start": st_t, "end": max(st_t + 0.07, en_t)})
                return out
    except Exception:
        pass

    cur = 0.0
    out = []
    for word, wt in zip(script_words, weights):
        wdur = duration * (wt / total_w)
        out.append({"word": word, "start": cur, "end": cur + wdur})
        cur += wdur
    return out


def _groq_whisper_timestamps(audio_path: str) -> List[Dict[str, Any]]:
    """Optional <0.4s cloud Whisper-v3-Turbo word timestamps via GROQ_API_KEY (0 MB local RAM)."""
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key or not os.path.exists(audio_path):
        return []
    try:
        import requests
        with open(audio_path, "rb") as af:
            resp = requests.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (os.path.basename(audio_path), af, "audio/wav")},
                data={
                    "model": "whisper-large-v3-turbo",
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "word",
                },
                timeout=15,
            )
        if resp.status_code != 200:
            return []
        words = resp.json().get("words") or []
        return [
            {"text": str(w.get("word", "")).strip(), "start": float(w.get("start", 0)), "end": float(w.get("end", 0))}
            for w in words
            if str(w.get("word", "")).strip()
        ]
    except Exception:
        return []


def _fit_font_size(chunk_text: str, base_size: int, max_chars: int = 16) -> int:
    """Prevent awkward line wrapping on long scientific/technical phrases."""
    n = len(chunk_text)
    if n <= max_chars:
        return base_size
    scaled = int(base_size * (max_chars / n) * 1.08)
    return max(int(base_size * 0.58), min(base_size, scaled))


def _hex_bgr_from_ass(ass_color: str, fallback: str = "&H00FFE500&") -> str:
    return ass_color if ass_color and ass_color.startswith("&H") else fallback


def generate_captions(audio_files: List[str], script: Dict[str, Any], format_type: str = "short") -> str:
    niche = (script.get("channel") or os.environ.get("CHANNEL_NICHE", "science")).lower()
    preset = get_channel_profile(niche)
    try:
        from pipeline.look_engine import ensure_look as _el
        look = _el(script, script.get("channel") or os.environ.get("CHANNEL_NICHE", "science")) if format_type == "short" else None
    except Exception:
        look = script.get("look") if format_type == "short" else None
    if look:
        from pipeline.look_engine import apply_look_to_profile, active_word_tags, idle_word_tags, stat_card_events, mg_styles, hex_to_ass, doc_word_tags
        preset = apply_look_to_profile(preset, look)
        cap_style = look.get("caption_style", "pop")
        print(f"[Captions] V6 look: palette={look['palette']['id']} caption_style={cap_style}")

    _doc = bool(look) and cap_style == "documentary"
    font_name = resolve_installed_font((["Inter SemiBold", "Inter", "Montserrat"] if _doc else [])
                                       + preset.get("subtitle_fonts", ["Bebas Neue"]))
    font_size_short = 108  # V6: larger for phone legibility
    if "cinzel" in font_name.lower():
        font_size_short = 92
    elif "barlow" in font_name.lower():
        font_size_short = 102

    if format_type == "short":
        play_res_x = 1080
        play_res_y = 1920
        font_size = font_size_short
        # V6: caption centre at y~1220 keeps it clear of the Shorts title/channel/actions UI
        margin_v = max(700, int(preset.get("margin_v", 700)))
        max_chunk_words = 4 if _doc else 2
        max_chunk_chars = 22 if _doc else 14
        if _doc:
            font_size = 84
        callout_y = 265
        callout_fs = 38
    else:
        play_res_x = 1920
        play_res_y = 1080
        font_size = 66
        margin_v = 135
        max_chunk_words = 5
        max_chunk_chars = 28
        callout_y = 115
        callout_fs = 34

    pos_x = play_res_x // 2
    pos_y = play_res_y - margin_v

    ass_events = []
    time_offset = 0.0
    prev_event_end = 0.0

    gemini_client = None
    if os.environ.get("PREFER_LOCAL_WHISPER") != "1":
        try:
            from pipeline.gemini import GeminiClient
            gemini_client = GeminiClient()
        except Exception:
            gemini_client = None

    whisper_model = None

    def _get_whisper_model():
        nonlocal whisper_model
        if whisper_model is not None:
            return whisper_model
        try:
            from faster_whisper import WhisperModel
            model_sz = os.environ.get("WHISPER_MODEL", "tiny.en")
            print(f"[Captions] Loading lightweight faster-whisper '{model_sz}' (int8)...")
            whisper_model = WhisperModel(model_sz, device="cpu", compute_type="int8", cpu_threads=1, num_workers=1)
        except Exception as err:
            print(f"[Captions] faster-whisper unavailable ({err}); using phoneme-weighted timing fallback.")
            whisper_model = False
        return whisper_model

    # V9.52 Vox-style highlighter: a marker bar wipes in behind the ONE word that carries the idea (payoff lines),
    # timed to the moment it is spoken. Max 2 per video, never on a line that already has a stat card.
    _hl_plan = {}
    try:
        if look and os.environ.get("HIGHLIGHTER", "1") == "1":
            from collections import Counter as _Ctr
            _idea_cnt = _Ctr(w.lower() for w in re.findall(r"[A-Za-z]{4,}", f"{script.get('idea', '')} {' '.join(map(str, script.get('spine') or []))}"))
            _idea_w = set(_idea_cnt)
            _stop = {"which", "their", "there", "these", "those", "about", "while", "would", "could", "every", "other",
                     "because", "through", "really", "where", "after", "before", "under", "above", "into", "that", "this",
                     "than", "with", "from", "they", "them", "your", "have", "when", "what", "just", "only", "even",
                     "more", "most", "very", "much", "some", "then", "also", "part", "parts"}
            _segs = script.get("segments") or []
            for _si in sorted(range(1, len(_segs)), key=lambda k: -k):  # payoff / closing lines first
                if len(_hl_plan) >= 2:
                    break
                if str(_segs[_si].get("callout") or "").strip():
                    continue
                _ws = [w.strip(".,!?\"'()").lower() for w in str(_segs[_si].get("narration") or "").split()]
                _c = [w for w in _ws if len(w) >= 4 and w in _idea_w and w not in _stop and not re.search(r"\d", w)]
                if _c:  # the word the idea keeps coming back to (its centre), then the longer one
                    _hl_plan[_si] = max(_c, key=lambda w: (_idea_cnt[w], len(w)))
            if _hl_plan:
                print(f"[Captions] highlighter words: {_hl_plan}")
    except Exception as _hle:
        print(f"[Captions] highlighter plan skipped: {_hle}")
        _hl_plan = {}
    _hl_done = set()
    _word_timings = {}
    try:
        _wt_path = "output/word_timings.json"
        # phase3 deletes this file before every new TTS take, so existence == same take (wav mtimes
        # change later in post-processing, so an mtime check wrongly discarded fresh timings)
        if os.path.exists(_wt_path):
            with open(_wt_path) as _f:
                _word_timings = json.load(_f)
            print(f"[Captions] Using take-level word timings for {len(_word_timings)} segments.")
    except Exception as _e:
        print(f"[Captions] word_timings.json unreadable: {_e}")

    segment_spans = []
    for i, (audio_path, seg) in enumerate(zip(audio_files, script.get("segments", []))):
        if not os.path.exists(audio_path):
            raise FileNotFoundError(f"Missing Gemini TTS segment audio required for captions: {audio_path}")

        duration = 5.0
        try:
            data, sr = sf.read(audio_path)
            duration = len(data) / sr
        except Exception as sf_err:
            try:
                res = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
                    capture_output=True, text=True, check=True
                )
                duration = float(res.stdout.strip())
            except Exception:
                print(f"Warning: Could not read duration for {audio_path} ({sf_err}). Defaulting to 5.0s.")

        script_words = seg["narration"].split()
        aligned_words = []
        # documentary key words: the performance markup's CAPS emphasis + numbers (max 2 per line)
        _keys = set()
        if _doc:
            _caps = [w.strip(".,!?\"'()") for w in str(seg.get("tts_text") or "").split()
                     if len(w.strip(".,!?\"'()")) >= 3 and w.strip(".,!?\"'()").isupper()]
            _nums = [w.strip(".,!?\"'()").upper() for w in script_words if re.search(r"\d", w)]
            _keys = set((_nums + _caps)[:2])

        # Primary 0: exact timings produced when the single take was split (local whisper + difflib).
        _wt = _word_timings.get(str(seg.get("id")))
        if _wt and len(_wt) == len(script_words):
            aligned_words = [dict(w) for w in _wt]
        elif script_words:
            # Primary 0b: local faster-whisper on this segment (precise, ~40 ms), robust aligner
            try:
                from pipeline.word_align import whisper_words as _ww, align as _al
                aligned_words = _al(script_words, _ww(audio_path, seg["narration"]), duration)
            except Exception as _e:
                print(f"[Captions] local align note seg {i}: {_e}")

        # Primary 1a: Optional Groq Whisper-Large-v3-Turbo (<0.4s millisecond precision)
        if not aligned_words and script_words and os.environ.get("GROQ_API_KEY"):
            g_words = _groq_whisper_timestamps(audio_path)
            if len(g_words) >= max(2, int(len(script_words) * 0.45)):
                cand = align_words(script_words, g_words)
                if cand and cand[-1]["end"] <= duration + 0.6:
                    aligned_words = cand

        # Primary 1b: Cloud Gemini Flash Lite audio word timestamps (0 MB local RAM)
        if not aligned_words and gemini_client is not None and script_words:
            cloud_words = gemini_client.transcribe_word_timestamps(audio_path, seg["narration"])
            if len(cloud_words) >= max(2, int(len(script_words) * 0.45)):
                cand = align_words(script_words, cloud_words)
                if cand and cand[-1]["end"] <= duration + 0.6:
                    aligned_words = cand

        # Secondary: Lightweight local tiny.en faster-whisper
        if not aligned_words and script_words:
            wm = _get_whisper_model()
            if wm:
                try:
                    segments_out, _ = wm.transcribe(audio_path, word_timestamps=True, beam_size=1)
                    whisper_words = []
                    for whisper_seg in segments_out:
                        if whisper_seg.words:
                            for word_info in whisper_seg.words:
                                w_text = word_info.word.strip()
                                if w_text:
                                    whisper_words.append({"text": w_text, "start": word_info.start, "end": word_info.end})
                    aligned_words = align_words(script_words, whisper_words)
                except Exception as seg_err:
                    print(f"[Captions] Local whisper note seg {i}: {seg_err}")

        # Tertiary: Speech-activity VAD envelope + syllable timing (zero silence illumination)
        if not aligned_words and script_words:
            aligned_words = _vad_syllable_timing(audio_path, script_words, duration)

        # Clamp strictly monotonic within [0, duration]
        last_t = 0.0
        for w in aligned_words:
            w_st = max(last_t, min(duration - 0.08, float(w["start"])))
            w_en = max(w_st + 0.08, min(duration, float(w["end"])))
            # V7.2 caption lead: text lands ~70 ms before the syllable (eye leads ear), never before 0
            _lead = float(os.environ.get("CAPTION_LEAD_S", "0.07"))
            w["start"] = max(0.0, time_offset + w_st - _lead)
            w["end"] = time_offset + w_en
            last_t = w_en

        # Group into crisp 1-line clusters (<= max_chunk_words and <= max_chunk_chars)
        chunks = []
        cur_chunk = []
        cur_chars = 0
        for w in aligned_words:
            wlen = len(w["word"]) + (1 if cur_chunk else 0)
            if cur_chunk and (len(cur_chunk) >= max_chunk_words or (cur_chars + wlen) > max_chunk_chars + 4):
                chunks.append(cur_chunk)
                cur_chunk = [w]
                cur_chars = len(w["word"])
            else:
                cur_chunk.append(w)
                cur_chars += wlen
                if w["word"].endswith((".", "!", "?", ";")):
                    chunks.append(cur_chunk)
                    cur_chunk = []
                    cur_chars = 0
        if cur_chunk:
            chunks.append(cur_chunk)

        for ch_i, chunk in enumerate(chunks):
            raw_phrase = " ".join((item["word"] if _doc else item["word"].upper()) for item in chunk)
            eff_fs = _fit_font_size(raw_phrase, font_size, max_chars=max_chunk_chars)
            fs_tag = f"\\fs{eff_fs}" if eff_fs != font_size else ""
            pos_tag = f"{{\\an5\\pos({pos_x},{pos_y}){fs_tag}}}"
            _hw = _hl_plan.get(i)
            if _doc and _hw and i not in _hl_done:
                _hit = next((it for it in chunk if it["word"].strip(".,!?\"'()").lower() == _hw), None)
                if _hit is not None:
                    _hl_done.add(i)
                    _h0 = max(0.0, float(_hit["start"]) - 0.04)
                    _h1 = (float(chunks[ch_i + 1][0]["start"]) if ch_i + 1 < len(chunks) and chunks[ch_i + 1]
                           else float(chunk[-1]["end"]) + 0.25)
                    if _h1 - _h0 > 0.35:
                        _hd = int((_h1 - _h0) * 1000)
                        _body = " ".join((f"{{\\3a&H50&}}{it['word']}{{\\3a&HFF&}}"
                                          if it["word"].strip(".,!?\"'()").lower() == _hw else it["word"]) for it in chunk)
                        ass_events.append(
                            f"Dialogue: 0,{fmt_time(_h0)},{fmt_time(_h1)},HL,,0,0,0,,"
                            f"{{\\an5\\pos({pos_x},{pos_y}){fs_tag}\\1a&HFF&\\3a&HFF&\\4a&HFF&"
                            f"\\clip(0,{pos_y - 220},0,{pos_y + 220})\\t(0,220,0.6,\\clip(0,{pos_y - 220},{play_res_x},{pos_y + 220}))"
                            f"\\t({max(0, _hd - 160)},{_hd},\\alpha&HFF&)}}{_body}")

            for act_idx, act_word in enumerate(chunk):
                start_t = max(act_word["start"], prev_event_end)
                # V6 FIX: hold each word until the NEXT word starts (gaps between words used to blank the
                # caption ~60% of frames = visible flicker). Long pauses (>0.6s) still release after 0.2s.
                if act_idx + 1 < len(chunk):
                    nxt = chunk[act_idx + 1]["start"]
                elif ch_i + 1 < len(chunks) and chunks[ch_i + 1]:
                    nxt = chunks[ch_i + 1][0]["start"]
                else:
                    nxt = act_word["end"] + 0.25
                gap = nxt - act_word["end"]
                end_t = max(start_t + 0.14, nxt if gap < 0.6 else act_word["end"] + 0.2)
                prev_event_end = end_t

                dur_ms = int((end_t - start_t) * 1000)
                pop_ms = min(65, max(25, int(dur_ms * 0.35)))
                settle_ms = min(140, max(60, dur_ms))

                line_parts = []
                for idx, item in enumerate(chunk):
                    raw_w = item["word"].upper()
                    clean_w = raw_w.strip(".,!?\"'()")
                    is_power = (clean_w in POWER_WORDS) or bool(re.search(r"\d", clean_w))

                    if _doc:
                        _st = "now" if idx == act_idx else ("said" if idx < act_idx else "next")
                        _is_hl = _hl_plan.get(i) == clean_w.lower()
                        line_parts.append(doc_word_tags(look, clean_w in _keys and not _is_hl, _st) + f"{item['word']}{{\\r}}")
                        continue
                    if look:
                        if idx == act_idx:
                            part = active_word_tags(cap_style, look, dur_ms, is_power or clean_w in ALERT_WORDS) + f"{raw_w}{{\\r}}"
                        else:
                            part = idle_word_tags(cap_style, look, idx < act_idx) + f"{raw_w}{{\\r}}"
                        line_parts.append(part)
                        continue
                    if idx == act_idx:
                        if clean_w in ALERT_WORDS:
                            highlight_c = "&H004444EF&"  # Coral crimson (#EF4444 in ASS BGR)
                            pop_scale = 118
                        elif clean_w in PROOF_WORDS:
                            highlight_c = "&H0081B910&"  # Emerald proof (#10B981 in ASS BGR)
                            pop_scale = 116
                        elif is_power:
                            highlight_c = preset["c_power"]
                            pop_scale = 118
                        else:
                            highlight_c = preset["c_active"]
                            pop_scale = 112
                        part = (
                            f"{{\\c{highlight_c}\\alpha&H00&\\fscx95\\fscy95"
                            f"\\t(0,{pop_ms},0.9,\\fscx{pop_scale}\\fscy{pop_scale})"
                            f"\\t({pop_ms},{settle_ms},0.8,\\fscx100\\fscy100)}}"
                            f"{raw_w}{{\\r}}"
                        )
                    else:
                        dim_alpha = "\\alpha&H22&" if idx < act_idx else "\\alpha&H12&"
                        part = f"{{\\c{preset['c_base']}{dim_alpha}\\fscx100\\fscy100}}{raw_w}{{\\r}}"
                    line_parts.append(part)

                full_text = " ".join(line_parts)
                ass_events.append(f"Dialogue: 1,{fmt_time(start_t)},{fmt_time(end_t)},Default,,0,0,0,,{pos_tag}{full_text}")

        # V6 kinetic stat cards (ASS motion graphics) replace static PNG callout cards when a look is active
        if look and i > 0 and str(seg.get("callout") or "").strip() and duration >= 2.0:
            n_cards = sum(1 for e in ass_events if ",MG,," in e and "\\p1" in e)  # ",MG,DG," = data glyphs
            if n_cards < 3:  # V9.20: up to 3 number cards in a 25-35 s short
                kicker = ""  # V7: generic "KEY FACT"/"THE TWIST" labels read as template filler
                from pipeline.look_engine import edit_signature as _es2, annotation_events as _ann
                _sg = _es2(script)
                _anchor = None
                try:  # only annotate when we KNOW where the subject is on screen (YouTube moment planner)
                    _wj = json.load(open(f"output/broll_{i}_winner.json"))
                    if _wj.get("subject_canvas"):
                        _ax, _ay = _wj["subject_canvas"]
                        # phase7 scales B-roll 1.22x about the centre and lifts it ~80 px
                        _ax = play_res_x / 2 + (_ax - play_res_x / 2) * 1.22
                        _ay = play_res_y / 2 + (_ay - play_res_y / 2) * 1.22 - 80
                        if 140 < _ax < play_res_x - 140 and 520 < _ay < play_res_y - 760:  # clear of hook + captions
                            _anchor = (int(_ax), int(_ay))
                except Exception:
                    pass
                if _anchor and _sg.get("callout_style") == "annotation" and not re.search(r"\d", str(seg.get("callout"))):
                    _side = 1 if _anchor[0] < play_res_x / 2 else -1  # leader points into open space
                    ass_events.extend(_ann(seg.get("callout"), time_offset + 0.3,
                                           time_offset + min(duration - 0.15, 2.1), look,  # short: real subjects move
                                           res=(play_res_x, play_res_y), anchor=_anchor, side=_side))
                elif re.search(r"\d", str(seg.get("callout"))) or len(str(seg.get("callout")).split()) >= 2:
                    # V9.13: a stat card must carry a number or a 2+ word claim; a lone word ("LOCKED") is filler
                    # V9.24: dodge the subject: card band y~480-660; subject there -> the free band below the
                    # (already gone) hook title
                    _cy = 600
                    if _anchor and 440 < _anchor[1] < 860:
                        _cy = 380
                    # V9.41 motion synced to the voice (the core rule of Vox-style explainers): the card lands as
                    # the narrator SAYS its number, not 0.25 s into the line
                    _c0, _c1 = time_offset + 0.25, time_offset + min(duration - 0.15, 2.7)
                    try:
                        _num = re.search(r"\d[\d,.]*", str(seg.get("callout")))
                        _nw = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven",
                               "8": "eight", "9": "nine", "10": "ten", "12": "twelve", "20": "twenty", "100": "hundred",
                               "1000": "thousand"}
                        if _num:
                            _d = _num.group(0).replace(",", "").rstrip(".")
                            for _w in aligned_words or []:
                                _t = re.sub(r"[^a-z0-9.]", "", str(_w.get("word", "")).lower())
                                if _t and (_t.replace(",", "").startswith(_d) or _t == _nw.get(_d, "#")):
                                    _ts = float(_w["start"])
                                    if time_offset <= _ts < time_offset + duration - 1.0:
                                        _c0 = max(time_offset + 0.1, _ts - 0.12)
                                        _c1 = min(time_offset + duration - 0.15, _c0 + 2.45)
                                    break
                    except Exception:
                        pass
                    ass_events.extend(stat_card_events(
                        seg.get("callout"), kicker, _c0, _c1, look,
                        res=(play_res_x, play_res_y), y=_cy,
                    ))
                    if os.environ.get("DATA_GLYPHS", "1") == "1":  # V9.35: bar / true-scale bars / stopwatch ring
                        try:
                            from pipeline.look_engine import data_glyph_events as _dg
                            ass_events.extend(_dg(seg.get("callout"), _c0, _c1, look,
                                                  res=(play_res_x, play_res_y), y=_cy))
                        except Exception as _dge:
                            print(f"[Captions] data glyph skipped: {_dge}")
        segment_spans.append((time_offset, time_offset + duration))
        time_offset += duration
        print(f"Segment {seg.get('id', i)} duration: {duration:.2f}s, Cumulative offset: {time_offset:.2f}s")

    try:
        from pipeline.word_align import release as _wrel
        _wrel()  # never keep ~250 MB of whisper resident through music + assembly
    except Exception:
        pass
    total_dur = max(1.0, time_offset)
    # V7 kinetic hook title (replaces the PNG pill+headline stamp): words rise in with a blur-to-sharp
    # stagger in the upper third, the key word takes the accent, and the lockup wipes out at ~2.6s.
    hook_txt = re.sub(r"[{}\\]", "", str(script.get("hook_text") or "")).strip()
    if look and format_type == "short" and hook_txt:
        _p = look["palette"]
        _paper, _ink, _acc = hex_to_ass(_p["paper"]), hex_to_ass(_p["ink"]), hex_to_ass(_p["accent"])
        hw = hook_txt.upper().split()[:7]
        # V9.17: wrap by WIDTH, not word count. "WATER'S MOMENTARY" at 112 px is ~1190 px > 1080: libass wrapped it
        # itself and the extra row landed on top of line 2. Greedy lines of <= 13 caps at 112 px (Inter Bold ~74 px
        # per cap), font shrinks for long words, \q2 forbids libass auto-wrap, at most 3 lines.
        _cap = 13
        lines, cur = [], []
        for wd in hw:
            if cur and len(" ".join(cur + [wd])) > _cap:
                lines.append(cur)
                cur = [wd]
            else:
                cur.append(wd)
        if cur:
            lines.append(cur)
        if len(lines) > 3:  # too long for 3 lines: two balanced lines at a smaller size
            half = (len(hw) + 1) // 2
            lines = [hw[:half], hw[half:]]
        _longest = max(len(" ".join(x)) for x in lines)
        _fs = 112 if _longest <= _cap else max(60, int(112 * _cap / _longest))
        key = max(range(len(hw)), key=lambda k: (bool(re.search(r"\d", hw[k])), len(hw[k].strip(".,!?"))))
        t_end = min(2.6, segment_spans[0][1] if segment_spans else 2.6)
        from pipeline.look_engine import edit_signature as _esig
        _sig = _esig(script)
        y0, lh = _sig["hook_y"], int(_fs * 1.2)
        _anim = _sig["hook_anim"]
        k = 0
        for li, ln in enumerate(lines):
            parts = []
            for wi, wd in enumerate(ln):
                d0 = 40 + k * 70
                col = _acc if k == key else _paper
                if _anim == "type":      # hard type-on, word by word
                    d0 = 30 + k * 110
                    tag = f"\\alpha&HFF&\\c{col}\\t({d0},{d0 + 1},\\alpha&H00&)"
                elif _anim == "slam":    # oversize -> settle, quick
                    tag = f"\\alpha&HFF&\\c{col}\\fscx150\\fscy150\\t({d0},{d0 + 140},0.6,\\alpha&H00&\\fscx100\\fscy100)"
                else:                    # rise: blur-to-sharp, vertical settle
                    tag = f"\\alpha&HFF&\\c{col}\\blur6\\fscy70\\t({d0},{d0 + 220},0.5,\\alpha&H00&\\blur0\\fscy100)"
                parts.append(f"{{{tag}}}{wd}")
                k += 1
            dur_ms = int(t_end * 1000)
            ev = (f"Dialogue: 8,{fmt_time(0.0)},{fmt_time(t_end)},MG,,0,0,0,,"
                  f"{{\\q2\\an8\\pos({play_res_x // 2},{y0 + li * lh})\\fs{_fs}\\bord7\\shad2\\3c{_ink}"
                  f"\\clip(0,0,{play_res_x},{play_res_y})"
                  f"\\t({dur_ms - 200},{dur_ms},0.6,\\clip({play_res_x},0,{play_res_x},{play_res_y}))}}" + " ".join(parts))
            ass_events.append(ev)

    # Progress bar only on request (V7: reads as a retention gimmick on a premium channel)
    if os.environ.get("PROGRESS_BAR") == "1":
        accent_bar_c = _hex_bgr_from_ass(preset.get("c_active", "&H00FFE500&"))
        bar_y = (play_res_y - margin_v + 115) if format_type == "short" else (play_res_y - 12)
        bar_x0 = 150 if format_type == "short" else 0
        bar_max_w = (play_res_x - 300) if format_type == "short" else play_res_x
        ass_events.append(
            f"Dialogue: 1,{fmt_time(0.0)},{fmt_time(total_dur)},Bar,,0,0,0,,"
            f"{{\\an7\\pos({bar_x0},{bar_y})\\p1\\c&H00FFFFFF&\\alpha&HC8&}}m 0 0 l {bar_max_w} 0 {bar_max_w} 6 0 6{{\\p0}}"
        )
        # V6: one continuously growing bar (animated \\clip) instead of 30 visible 1.2s jumps
        dur_ms_total = int(total_dur * 1000)
        ass_events.append(
            f"Dialogue: 2,{fmt_time(0.0)},{fmt_time(total_dur)},Bar,,0,0,0,,"
            f"{{\\an7\\pos({bar_x0},{bar_y})\\p1\\c{accent_bar_c}\\alpha&H20&"
            f"\\clip({bar_x0},{bar_y - 2},{bar_x0},{bar_y + 8})\\t(0,{dur_ms_total},\\clip({bar_x0},{bar_y - 2},{bar_x0 + bar_max_w},{bar_y + 8}))}}"
            f"m 0 0 l {bar_max_w} 0 {bar_max_w} 6 0 6{{\\p0}}"
        )

    outline_color = preset.get("outline_color", "&H00100505&")
    shadow_color = preset.get("shadow_color", "&H80000000&")
    outline_w = min(7, int(preset.get("outline_w", 7)))
    shadow_d = min(3, int(preset.get("shadow_d", 2)))
    _bold = "-1"
    if _doc:  # soft halo comes from per-word tags; the base style stays light
        outline_w, shadow_d, outline_color, _bold = 4, 0, "&H70000000&", "0"

    mg_style_block = ("\n".join(mg_styles(font_name, look)) + "\n") if look else ""
    try:  # V9.52 highlighter colour: the palette's warm second accent (never a stock AI neon)
        from pipeline.look_engine import hex_to_ass as _h2a
        _hl_col = _h2a(((look or {}).get("palette") or {}).get("accent2") or "#F2B544")
    except Exception:
        _hl_col = "&H0044B5F2&"
    ass_header = f"""[Script Info]
Title: 2026 Kinetic Documentary Typography ({niche.capitalize()})
ScriptType: v4.00+
PlayResX: {play_res_x}
PlayResY: {play_res_y}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},{preset['c_base']},&H000000FF,{outline_color},{shadow_color},{_bold},0,0,0,100,100,0,0,1,{outline_w},{shadow_d},5,30,30,0,1
Style: HL,{font_name},{font_size},{preset['c_base']},&H000000FF,{_hl_col},{_hl_col},{_bold},0,0,0,100,100,0,0,3,9,0,5,30,30,0,1
Style: Callout,{font_name},{callout_fs},&H00FFFFFF&,&H000000FF,{preset['c_active']},&HD8080A10&,-1,0,0,0,100,100,2,0,3,2,0,5,30,30,0,1
Style: Bar,Arial,12,{preset['c_active']},&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
{mg_style_block}
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    os.makedirs("output", exist_ok=True)
    ass_path = "output/captions.ass"
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass_header)
        f.write("\n".join(ass_events))
        f.write("\n")

    print(f"Generated Enhanced Documentary ASS captions ({niche}, zero-RAM alignment) saved to {ass_path}")
    return ass_path
