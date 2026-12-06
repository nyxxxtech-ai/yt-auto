import os
import random
import json
import wave
import subprocess

from pipeline.config import GEMINI_VOICES, KOKORO_VOICES, get_channel_profile
try:
    from pipeline.config import DEFAULT_GEMINI_VOICE, DEFAULT_EDGE_VOICE, DEFAULT_KOKORO_VOICE, VOICE_RATE
except ImportError:
    DEFAULT_GEMINI_VOICE = None
    DEFAULT_EDGE_VOICE = None
    DEFAULT_KOKORO_VOICE = None
    VOICE_RATE = 1.0
from pipeline.gemini import GeminiClient

STATE_PATH = "voice_state.json"

def pick_voice(pool: list[str], state_key: str) -> str:
    state = {}
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r") as f:
                state = json.load(f)
        except Exception:
            pass
    last = state.get(state_key)
    choice = random.choice([v for v in pool if v != last] or pool)
    state[state_key] = choice
    try:
        with open(STATE_PATH, "w") as f:
            json.dump(state, f)
    except Exception as e:
        print(f"Warning: Failed to write voice state: {e}")
    return choice

def get_wav_duration(filepath: str) -> float:
    with wave.open(filepath, 'rb') as f:
        frames = f.getnframes()
        rate = f.getframerate()
        return frames / float(rate)

def split_combined_audio(combined_path: str, segments: list[dict]):
    import subprocess
    # First, try word alignment: local faster-whisper if installed, else Gemini audio word
    # timestamps (zero local RAM — required on the 1 GB Oracle runner, which has no faster-whisper).
    try:
        from pipeline.word_align import whisper_words as _ww, align as _align
        script_words = []
        seg_word_counts = []
        for seg in segments:
            words = seg["narration"].split()
            script_words.extend(words)
            seg_word_counts.append(len(words))
        try:
            asr = _ww(combined_path, " ".join(script_words))
            if not asr:
                from pipeline.gemini import GeminiClient
                print("[TTS] Local whisper unavailable; using Gemini word timestamps for take splitting (imprecise)...")
                for w in GeminiClient().transcribe_word_timestamps(combined_path, " ".join(script_words)) or []:
                    w_text = str(w.get("text") or w.get("word") or "").strip()
                    if w_text and w.get("start") is not None and w.get("end") is not None:
                        asr.append({"text": w_text, "start": float(w["start"]), "end": float(w["end"])})
            _tot = get_wav_duration(combined_path)
            aligned_words = _align(script_words, asr, _tot)
            if not aligned_words:
                # V7.2 ladder: prompt-free whisper (an initial_prompt can derail decoding), then Gemini
                print(f"[TTS] Alignment weak ({len(asr)} ASR words); retrying whisper without prompt...")
                asr = _ww(combined_path, "")
                aligned_words = _align(script_words, asr, _tot)
            if not aligned_words:
                try:
                    from pipeline.gemini import GeminiClient
                    g = [{"text": str(w.get("text") or w.get("word") or ""), "start": float(w["start"]), "end": float(w["end"])}
                         for w in (GeminiClient().transcribe_word_timestamps(combined_path, " ".join(script_words)) or [])
                         if w.get("start") is not None and w.get("end") is not None]
                    aligned_words = _align(script_words, g, _tot)
                    if aligned_words:
                        print("[TTS] Aligned with Gemini timestamps (less precise).")
                except Exception as _ge:
                    print(f"[TTS] Gemini timestamp fallback failed: {_ge}")
        finally:
            try:
                from pipeline.word_align import release as _rel
                _rel()
                import gc as _gc, ctypes as _ct
                _gc.collect()
                _ct.CDLL("libc.so.6").malloc_trim(0)
            except Exception:
                pass
        if not aligned_words:
            raise RuntimeError("word alignment found too few anchors")
        print(f"[TTS] Aligned {len(aligned_words)} script words to {len(asr)} ASR words.")
        if len(aligned_words) == len(script_words):
            word_offset = 0
            total_duration = get_wav_duration(combined_path)
            
            # 1. Gather raw word starts/ends for each segment
            seg_bounds = []
            for i, seg in enumerate(segments):
                num_words = seg_word_counts[i]
                seg_words = aligned_words[word_offset : word_offset + num_words]
                word_offset += num_words
                
                if seg_words:
                    seg_bounds.append((seg_words[0]["start"], seg_words[-1]["end"]))
                else:
                    # fallback if segment is empty
                    seg_bounds.append((total_duration, total_duration))
                    
            # 2. Calculate continuous slice boundaries (midpoints during silences)
            slice_starts = []
            slice_ends = []
            
            for i in range(len(segments)):
                if i == 0:
                    start_time = 0.0
                else:
                    # Midpoint between previous segment's end and this segment's start
                    # Prevents cutting off trailing reverb/breath and preserves natural gaps
                    start_time = (seg_bounds[i-1][1] + seg_bounds[i][0]) / 2.0
                    
                if i == len(segments) - 1:
                    end_time = total_duration
                else:
                    end_time = (seg_bounds[i][1] + seg_bounds[i+1][0]) / 2.0
                    
                slice_starts.append(start_time)
                slice_ends.append(end_time)
            
            # 3. Perform slicing with soundfile (sample-accurate, zero FFmpeg bugs)
            import soundfile as sf
            data, sr = sf.read(combined_path)
            total_samples = len(data)

            _timings = {}
            for i, seg in enumerate(segments):
                start_time = slice_starts[i]
                end_time = slice_ends[i]
                
                start_sample = max(0, int(start_time * sr))
                end_sample = min(total_samples, int(end_time * sr))
                if end_sample <= start_sample + int(0.2 * sr):
                    end_sample = min(total_samples, start_sample + int(0.5 * sr))
                    
                out_path = f"output/tts_segment_{seg['id']}.wav"
                _wo = sum(seg_word_counts[:i])
                _timings[str(seg['id'])] = [
                    {"word": w["word"], "start": round(w["start"] - start_sample / sr, 3), "end": round(w["end"] - start_sample / sr, 3)}
                    for w in aligned_words[_wo:_wo + seg_word_counts[i]]
                ]
                print(f"[TTS] Slicing Segment {seg['id']}: {start_time:.3f}s -> {end_time:.3f}s ({end_sample - start_sample} samples)")
                sf.write(out_path, data[start_sample:end_sample], sr)
            with open("output/word_timings.json", "w") as _f:
                json.dump(_timings, _f)
            return
    except Exception as e:
        print(f"[TTS] Word alignment split failed: {e}. Falling back to proportional split.")
        
    # Proportional split fallback
    import soundfile as sf
    data, sr = sf.read(combined_path)
    total_samples = len(data)
    total_duration = len(data) / sr
    weights = [len(seg["narration"]) for seg in segments]
    total_weight = sum(weights) if sum(weights) > 0 else 1
    
    current_time = 0.0
    for i, seg in enumerate(segments):
        duration = total_duration * (weights[i] / total_weight)
        end_time = current_time + duration
        if i == len(segments) - 1:
            end_time = total_duration
            
        start_sample = max(0, int(current_time * sr))
        end_sample = min(total_samples, int(end_time * sr))
        if end_sample <= start_sample + int(0.2 * sr):
            end_sample = min(total_samples, start_sample + int(0.5 * sr))
            
        out_path = f"output/tts_segment_{seg['id']}.wav"
        print(f"[TTS] Proportional slicing Segment {seg['id']}: {current_time:.3f}s -> {end_time:.3f}s ({end_sample - start_sample} samples)")
        sf.write(out_path, data[start_sample:end_sample], sr)
        current_time = end_time

def generate_audio(script: dict) -> list[str]:
    """
    Generates TTS for each segment individually using a SINGLE consistent voice.
    This guarantees 100% sentence-level audio accuracy, prevents words from getting
    cut off or bleeding across segments, and ensures B-roll transitions synchronize
    exactly with the narration.
    """
    gemini_client = GeminiClient()
    os.makedirs("output", exist_ok=True)
    try:
        os.remove("output/word_timings.json")  # stale timings from a previous take must never drive captions
    except OSError:
        pass

    channel_niche = script.get("channel") or os.environ.get("CHANNEL_NICHE", "science")
    profile = get_channel_profile(channel_niche)

    # ── Diverse Voice Selection (Randomly rotates across all voices per video to prevent static pattern) ──
    explicit_voice = os.environ.get("GEMINI_VOICE_OVERRIDE") or script.get("voice")
    # V7.5.3: one recognisable host voice per channel (rotating voices per video broke channel identity and
    # re-voiced resumed runs). Rotation only if CHANNEL_VOICE_ROTATE=1.
    if explicit_voice:
        gemini_voice = explicit_voice
    elif os.environ.get("CHANNEL_VOICE_ROTATE") == "1":
        gemini_voice = pick_voice(GEMINI_VOICES, "gemini")
    else:
        gemini_voice = os.environ.get("GEMINI_VOICE_ID") or profile.get("channel_voice") or {
            "science": "Iapetus", "nature": "Sulafat", "history": "Charon", "engineering": "Alnilam",
            "business": "Kore", "mystery": "Algenib"}.get(channel_niche, profile.get("gemini_voice") or "Charon")
    script["voice"] = gemini_voice

    try:
        from pipeline.config import EDGE_VOICES
        edge_pool = EDGE_VOICES
    except ImportError:
        edge_pool = ["en-US-GuyNeural", "en-US-AndrewNeural", "en-US-ChristopherNeural", "en-US-EricNeural", "en-US-BrianNeural", "en-US-AvaNeural", "en-US-EmmaNeural", "en-US-SteffanNeural"]
    edge_voice = pick_voice(edge_pool, "edge")

    kokoro_voice = pick_voice(KOKORO_VOICES, "kokoro")

    segments = script["segments"]

    # Keep natural un-stretched synthesis (no robotic FFmpeg atempo warble); tighten via internal silence removal
    cadence_speed = 1.00
    edge_rate_pct = 6 if len(segments) < 10 else 3
    vocal_tone = script.get("vocal_tone") or random.choice(["energetic_storytelling", "suspenseful_mystery", "dark_revelation", "bold_authority"])

    print(f"[TTS] Channel [{channel_niche.upper()}] | Voice: '{gemini_voice}' (Kokoro: '{kokoro_voice}') | Cadence: {cadence_speed:.2f}x | Tone: '{vocal_tone}'")
    audio_files = []

    # Detect language for gTTS fallback
    has_gurmukhi = any(any(0x0A00 <= ord(c) <= 0x0A7F for c in seg.get("narration", "")) for seg in segments)
    fallback_lang = 'pa' if has_gurmukhi else (os.environ.get("LANGUAGE", "en")[:2].lower())

    # Pass 1: Pure Gemini Neural TTS for ALL segments (never downgrade whole video to lower-quality TTS)
    def _write_pcm_or_wav(audio_bytes: bytes, mime_type: str, out_p: str) -> None:
        if audio_bytes.startswith(b"RIFF") or "wav" in mime_type.lower():
            with open(out_p, "wb") as wf:
                wf.write(audio_bytes)
        else:
            with wave.open(out_p, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(audio_bytes)

    gemini_success = True
    gemini_audio_data = {}

    # ── V6 Single-Take Performance ──────────────────────────────────────────────
    # Synthesising each sentence separately resets intonation every 5s (the #1 "AI voice" tell:
    # identical pitch contour per line, no carried energy between beats). Shorts are now voiced
    # as ONE continuous take, then split on Whisper word boundaries so B-roll cuts still land
    # exactly on sentence starts. Per-segment synthesis remains the automatic fallback.
    single_take_done = False
    if os.environ.get("SINGLE_TAKE_TTS", "1") == "1" and 2 <= len(segments) < 10:
        try:
            take_text = " ".join(
                str(s.get("tts_text") or s.get("narration") or "").strip() for s in segments
            ).strip()
            total_words = sum(len(str(s.get("narration") or "").split()) for s in segments)
            max_take_s = max(14.0, total_words * 0.52 + 4.0)
            take_style = script.get("voice_style") or None
            audio_bytes, mime_type = gemini_client.generate_tts(
                take_text,
                voice=gemini_voice,
                vocal_tone=vocal_tone,
                style=take_style,
                max_seconds_override=max_take_s,
            )
            take_path = "output/tts_full_take.wav"
            _write_pcm_or_wav(audio_bytes, mime_type, take_path)
            take_dur = get_wav_duration(take_path)
            min_take_s = total_words * 0.22  # catches truncated/garbled takes
            if take_dur < min_take_s:
                raise RuntimeError(f"single take too short ({take_dur:.1f}s for {total_words} words)")
            # Shorts sweet spot ≈ 2.7–3.0 words/s; trim a slow take gently (≤12%, below audible warble)
            wps = total_words / max(0.1, take_dur)
            if wps < 2.55:
                ratio = min(1.12, 2.75 / wps)
                tight_take = "output/tts_full_take_tight.wav"
                subprocess.run(
                    ["ffmpeg", "-y", "-threads", "2", "-i", take_path, "-af", f"atempo={ratio:.3f}", "-ac", "1", "-ar", "24000", tight_take],
                    capture_output=True, check=True,
                )
                if os.path.exists(tight_take) and os.path.getsize(tight_take) > 1500:
                    os.replace(tight_take, take_path)
                    print(f"[TTS] Single take {wps:.2f} w/s -> tempo x{ratio:.2f}")
            split_combined_audio(take_path, segments)
            if all(os.path.exists(f"output/tts_segment_{s['id']}.wav") for s in segments):
                single_take_done = True
                print(f"[TTS] Single-take performance: {take_dur:.1f}s, {total_words} words, split into {len(segments)} beats.")
        except Exception as st_err:
            print(f"[TTS] Single-take unavailable ({str(st_err)[:180]}); falling back to per-segment synthesis.")

    for idx_seg, seg in enumerate(segments if not single_take_done else []):
        seg_id = seg["id"]
        text = seg["narration"]
        prev_text = segments[idx_seg - 1]["narration"] if idx_seg > 0 else None
        next_text = segments[idx_seg + 1]["narration"] if idx_seg < len(segments) - 1 else None

        try:
            audio_bytes, mime_type = gemini_client.generate_tts(
                str(seg.get("tts_text") or text),
                voice=gemini_voice,
                vocal_tone=vocal_tone,
                style=script.get("voice_style") or None,
                voiceover_plan=script.get("voiceover_plan"),
                prev_text=prev_text,
                next_text=next_text,
                segment_num=seg_id,
                total_segments=len(segments)
            )
            gemini_audio_data[seg_id] = (audio_bytes, mime_type)
        except Exception as e:
            print(f"[TTS] Gemini TTS failed for segment {seg_id}: {e}.")
            if os.environ.get("ALLOW_LOW_QUALITY_TTS", "0") == "1":
                gemini_success = False
                break
            raise RuntimeError(f"Gemini Neural TTS unavailable for segment {seg_id} (low-quality fallback disabled): {e}") from e

    if not single_take_done and gemini_success and len(gemini_audio_data) == len(segments):
        for seg in segments:
            seg_id = seg["id"]
            out_path = f"output/tts_segment_{seg_id}.wav"
            audio_bytes, mime_type = gemini_audio_data[seg_id]
            _write_pcm_or_wav(audio_bytes, mime_type, out_path)
            print(f"[TTS] Segment {seg_id} generated via Gemini TTS ({gemini_voice}).")
            w_cnt = len(seg.get("narration", "").split())
            is_long_seg = len(segments) >= 10
            max_seg_s = max(11.0, w_cnt * 0.62 + 2.8) if is_long_seg else min(12.2, max(6.4, w_cnt * 0.56 + 2.2))
            actual_s = get_wav_duration(out_path)
            if actual_s > max_seg_s:
                # Preserve Gemini Neural voice quality: gently tighten cadence instead of switching engines
                ratio = min(1.18, max(1.04, actual_s / max_seg_s))
                print(f"[TTS] Segment {seg_id} running slow ({actual_s:.1f}s > {max_seg_s:.1f}s). Tightening Gemini pacing (atempo={ratio:.2f})...")
                tight_path = f"output/temp_tight_{seg_id}.wav"
                try:
                    subprocess.run(
                        ["ffmpeg", "-y", "-threads", "2", "-i", out_path, "-af", f"atempo={ratio:.3f}", "-ac", "1", "-ar", "24000", tight_path],
                        capture_output=True, check=True,
                    )
                    if os.path.exists(tight_path) and os.path.getsize(tight_path) > 1500:
                        import shutil as _sh
                        _sh.move(tight_path, out_path)
                except Exception as t_err:
                    print(f"[TTS] Pacing tighten note for seg {seg_id}: {t_err}")

    if not single_take_done and (not gemini_success or len(gemini_audio_data) != len(segments)):
        if os.environ.get("ALLOW_LOW_QUALITY_TTS", "0") != "1":
            raise RuntimeError("Gemini Neural TTS required (Edge-TTS/lower-quality fallbacks disabled).")
        # Pass 2: Local Kokoro CPU Neural TTS (explicit opt-in only via ALLOW_LOW_QUALITY_TTS=1)
        kokoro_success = False
        try:
            from kokoro import KPipeline
            import soundfile as sf
            print(f"[TTS] Synthesizing ALL {len(segments)} segments via local Kokoro CPU ({kokoro_voice})...")
            kpipe = KPipeline(lang_code='a')
            for seg in segments:
                seg_id = seg["id"]
                out_path = f"output/tts_segment_{seg_id}.wav"
                chunks = [audio for _, _, audio in kpipe(seg["narration"], voice=kokoro_voice, speed=1.0)]
                if not chunks:
                    raise RuntimeError("Empty Kokoro audio output")
                import numpy as np
                combined = np.concatenate(chunks)
                sf.write(out_path, combined, 24000)
                print(f"[TTS] Segment {seg_id} generated via Kokoro ({kokoro_voice}).")
            kokoro_success = True
        except Exception as e_kokoro:
            print(f"[TTS] Kokoro fallback unavailable ({e_kokoro}). Trying Edge-TTS...")

        # Pass 3: High-Quality Edge-TTS Neural Voice for ENTIRE video
        edge_success = False
        if not kokoro_success:
            rate_str = f"+{edge_rate_pct}%"
            print(f"[TTS] Synthesizing ALL {len(segments)} segments with Edge-TTS ({edge_voice} @ {rate_str}) for 100% uniform voice consistency...")
            edge_success = True
            try:
                import asyncio
                import edge_tts

                for seg in segments:
                    seg_id = seg["id"]
                    out_path = f"output/tts_segment_{seg_id}.wav"
                    temp_mp3 = f"output/temp_tts_{seg_id}.mp3"
                    text = seg["narration"]

                    async def _run_edge(t=text, p=temp_mp3, ev=edge_voice, rs=rate_str):
                        comm = edge_tts.Communicate(t, voice=ev, rate=rs, pitch="+0Hz")
                        await comm.save(p)

                    asyncio.run(_run_edge())

                    subprocess.run(
                        ["ffmpeg", "-y", "-threads", "2", "-i", temp_mp3, "-ac", "1", "-ar", "24000", out_path],
                        capture_output=True, check=True
                    )
                    if os.path.exists(temp_mp3):
                        os.remove(temp_mp3)
                    print(f"[TTS] Segment {seg_id} generated via Edge-TTS ({edge_voice}).")
            except Exception as e_edge:
                print(f"[TTS] Edge-TTS full fallback failed: {e_edge}. Falling back to gTTS for all segments.")
                edge_success = False

        if not kokoro_success and not edge_success:
            # Pass 4: Fallback to gTTS for ENTIRE video
            try:
                from gtts import gTTS
                for seg in segments:
                    seg_id = seg["id"]
                    out_path = f"output/tts_segment_{seg_id}.wav"
                    temp_mp3 = f"output/temp_tts_{seg_id}.mp3"
                    tts = gTTS(text=seg["narration"], lang=fallback_lang)
                    tts.save(temp_mp3)
                    subprocess.run(
                        ["ffmpeg", "-y", "-threads", "2", "-i", temp_mp3, "-ac", "1", "-ar", "24000", out_path],
                        capture_output=True, check=True
                    )
                    if os.path.exists(temp_mp3):
                        os.remove(temp_mp3)
                    print(f"[TTS] Segment {seg_id} generated via gTTS ({fallback_lang}).")
            except Exception as g_err:
                print(f"[TTS] gTTS full fallback failed: {g_err}")

    # Pass 5: Trim dead silence gaps, apply Broadcast Vocal EQ/Compression, Cadence Speed & crisp 0.05s breath pad
    import shutil
    for idx_seg, seg in enumerate(segments):
        seg_id = seg["id"]
        out_path = f"output/tts_segment_{seg_id}.wav"

        # Emergency guarantee: Ensure out_path always exists
        if not os.path.exists(out_path) or os.path.getsize(out_path) < 1000:
            print(f"[TTS] CRITICAL: All TTS methods failed for segment {seg_id}. Generating safety WAV.")
            target_dur = float(seg.get("duration_target", 5.0))
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", str(target_dur), out_path],
                capture_output=True, check=True
            )

        if os.path.exists(out_path) and os.path.getsize(out_path) > 2000:
            try:
                mastered_path = f"output/temp_master_{seg_id}.wav"
                # Use web-verified reverse-trim with start_silence padding so trailing consonants NEVER clip off
                af_parts = [
                    "silenceremove=start_periods=1:start_duration=0.020:start_threshold=-50dB:start_silence=0.05",
                    "areverse",
                    "silenceremove=start_periods=1:start_duration=0.025:start_threshold=-50dB:start_silence=0.14",
                    "areverse",
                    "highpass=f=78",
                    "equalizer=f=170:width_type=h:width=110:g=1.6",
                    "equalizer=f=330:width_type=h:width=155:g=-2.2",
                    "equalizer=f=3150:width_type=h:width=1450:g=2.6",
                    "deesser=i=0.35:m=0.5:f=0.5:s=o",
                    "acompressor=threshold=-18dB:ratio=2.2:attack=10:release=140",
                    "afade=t=in:st=0:d=0.010",
                    "apad=pad_dur=0.08",
                ]
                subprocess.run(
                    ["ffmpeg", "-y", "-threads", "2", "-i", out_path, "-af", ",".join(af_parts), "-ac", "1", "-ar", "24000", mastered_path],
                    capture_output=True, check=True
                )
                if os.path.exists(mastered_path) and os.path.getsize(mastered_path) > 1500:
                    shutil.move(mastered_path, out_path)
            except Exception as m_err:
                print(f"[TTS] Warning: Voice mastering fallback for segment {seg_id}: {m_err}")

        audio_files.append(out_path)

    return audio_files
