"""
sfx.py — Dynamic sound effects generator for yt-auto pipeline.
Generates whoosh (clip transitions) and snap (text pop-in) sounds.
Uses Freesound API with synthetic fallbacks.

All audio at 44100 Hz, mono, int16.
"""
import json
import os
import random
import wave
import numpy as np


def _smooth_noise(length: int, taps: int = 12) -> np.ndarray:
    """Warm band-limited noise (eliminates harsh raw white-noise static hiss)."""
    raw = np.random.randn(length)
    kernel = np.hanning(max(3, taps))
    kernel /= np.sum(kernel)
    return np.convolve(raw, kernel, mode="same")


def _synth_whoosh(sample_rate: int = 44100, duration: float = 0.34) -> np.ndarray:
    """Warm aerodynamic whoosh (log pitch glide + filtered air rush, zero harsh white noise)."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    freq = np.exp(np.linspace(np.log(2200), np.log(140), len(t)))
    phase = np.cumsum(2 * np.pi * freq / sample_rate)
    sweep = np.sin(phase)
    air = _smooth_noise(len(t), taps=18)
    signal = sweep * 0.45 + air * 0.55
    env = (1 - np.exp(-t * 140)) * np.exp(-t * 9.5)
    sfx = signal * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.65).astype(np.int16)


def _synth_digital_whoosh(sample_rate: int = 44100, duration: float = 0.38) -> np.ndarray:
    """Clean editorial digital air-wipe whoosh."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    freq = np.exp(np.linspace(np.log(1600), np.log(220), len(t)))
    phase = np.cumsum(2 * np.pi * freq / sample_rate)
    sig = np.sin(phase) * 0.55 + _smooth_noise(len(t), taps=16) * 0.45
    env = np.sin(np.pi * (t / duration)) ** 1.9
    sfx = sig * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.55).astype(np.int16)


def _synth_snap(sample_rate: int = 44100) -> np.ndarray:
    """Tactile editorial wooden UI tick / soft damped sub-thump (zero harsh white-noise snap)."""
    duration = 0.085
    t = np.linspace(0, duration, int(sample_rate * duration))
    body_freq = 160 * np.exp(-t * 32) + 58
    body = np.sin(np.cumsum(2 * np.pi * body_freq / sample_rate)) * np.exp(-t * 38)
    wood_tick = np.sin(2 * np.pi * 1450 * t) * np.exp(-t * 110) * 0.35
    sfx = body * 0.78 + wood_tick
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.52).astype(np.int16)


def _synth_impact(sample_rate: int = 44100, duration: float = 1.0) -> np.ndarray:
    """Standard synthetic boom fallback."""
    return _synth_niche_impact("general", sample_rate=sample_rate, duration=duration)


def _synth_nature_whoosh(sample_rate: int = 44100, duration: float = 0.42) -> np.ndarray:
    """Organic wind rush / rustle whoosh."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    noise = np.random.randn(len(t))
    env = np.sin(np.pi * (t / duration)) ** 2.2
    kernel = np.ones(15) / 15
    smooth_noise = np.convolve(noise, kernel, mode='same')
    sfx = smooth_noise * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.60).astype(np.int16)


def _synth_blade_whoosh(sample_rate: int = 44100, duration: float = 0.35) -> np.ndarray:
    """Historical warfare sword slice / arrow whoosh."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    freq = np.exp(np.linspace(np.log(2800), np.log(140), len(t)))
    sweep = np.sin(np.cumsum(2 * np.pi * freq / sample_rate))
    noise = np.random.randn(len(t)) * 0.25
    env = (1 - np.exp(-t * 180)) * np.exp(-t * 11)
    sfx = (sweep * 0.7 + noise * 0.3) * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.65).astype(np.int16)


def _synth_reverse_whoosh(sample_rate: int = 44100, duration: float = 0.48) -> np.ndarray:
    """Mystery eerie reverse-swell whoosh."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    freq = 150 + 1200 * (t / duration) ** 2
    sweep = np.sin(np.cumsum(2 * np.pi * freq / sample_rate))
    env = (t / duration) ** 2.5 * np.exp(-(1 - t / duration) * 4)
    sfx = (sweep + np.random.randn(len(t)) * 0.2) * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.58).astype(np.int16)


def _synth_hydraulic_whoosh(sample_rate: int = 44100, duration: float = 0.40) -> np.ndarray:
    """Engineering hydraulic piston hiss / pneumatic release whoosh."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    noise = np.random.randn(len(t))
    env = np.exp(-t * 7.5) * (1 - np.exp(-t * 300))
    sub = np.sin(2 * np.pi * 90 * t) * np.exp(-t * 15) * 0.4
    sfx = (noise * 0.7 + sub) * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.65).astype(np.int16)


def _synth_niche_impact(foley_type: str, sample_rate: int = 44100, duration: float = 1.0) -> np.ndarray:
    """Synthetic cinematic impact tailored to the channel's niche and soundscape."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    if foley_type == "digital_tech":
        # Quantum singularity drop: 240Hz down to 28Hz with data transient
        freq = 28 + 210 * np.exp(-t * 14)
        sig = np.sin(np.cumsum(2 * np.pi * freq / sample_rate)) * 0.8
        sig += np.random.randn(len(t)) * np.exp(-t * 50) * 0.2
        env = np.exp(-t * 3.2)
    elif foley_type == "organic_nature":
        # Deep seismic earth tremor: 60Hz down to 22Hz, soft organic attack
        freq = 22 + 40 * np.exp(-t * 6)
        sig = np.sin(np.cumsum(2 * np.pi * freq / sample_rate))
        env = (1 - np.exp(-t * 60)) * np.exp(-t * 2.8)
    elif foley_type == "historical_warfare":
        # Anvil / warhammer heavy bronze impact
        freq = 35 + 140 * np.exp(-t * 16)
        sub = np.sin(np.cumsum(2 * np.pi * freq / sample_rate))
        ring = np.sin(2 * np.pi * 540 * t) * np.exp(-t * 9) * 0.4
        sig = sub * 0.7 + ring + np.random.randn(len(t)) * np.exp(-t * 60) * 0.3
        env = np.exp(-t * 3.0)
    elif foley_type == "mystery_eerie":
        # Low eerie sub-thud with detuned interval
        f1 = 30 + 90 * np.exp(-t * 8)
        f2 = 45 + 135 * np.exp(-t * 8)
        sig = (np.sin(np.cumsum(2 * np.pi * f1 / sample_rate)) + 0.6 * np.sin(np.cumsum(2 * np.pi * f2 / sample_rate))) * 0.7
        sig += np.random.randn(len(t)) * np.exp(-t * 30) * 0.2
        env = np.exp(-t * 2.5)
    elif foley_type == "industrial_machinery":
        # Heavy pile driver mechanical crash
        freq = 32 + 180 * np.exp(-t * 18)
        sig = np.sin(np.cumsum(2 * np.pi * freq / sample_rate)) * 0.75
        metal_click = np.sin(2 * np.pi * 1200 * t) * np.exp(-t * 80) * 0.5
        sig += (np.random.randn(len(t)) * 0.4 + metal_click) * np.exp(-t * 40)
        env = np.exp(-t * 3.8)
    else:
        freq = 30 + 120 * np.exp(-t * 12)
        sig = np.sin(np.cumsum(2 * np.pi * freq / sample_rate)) * 0.75 + np.random.randn(len(t)) * np.exp(-t * 45) * 0.25
        env = np.exp(-t * 3.5)
    sfx = sig * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.85).astype(np.int16)


def _synth_shutter_tick(sample_rate: int = 44100, duration: float = 0.08) -> np.ndarray:
    """Crisp editorial mechanical camera shutter / cut micro-click."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    click = np.sin(2 * np.pi * 1650 * t) * np.exp(-t * 130) * 0.55
    thump = np.sin(2 * np.pi * 140 * t) * np.exp(-t * 95) * 0.45
    noise = np.random.randn(len(t)) * np.exp(-t * 160) * 0.35
    sfx = click + thump + noise
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.55).astype(np.int16)


def _synth_paper_brush(sample_rate: int = 44100, duration: float = 0.24) -> np.ndarray:
    """Subtle handmade documentary archival paper / card slide Foley."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    noise = np.random.randn(len(t))
    kernel = np.ones(9) / 9
    filtered = np.convolve(noise, kernel, mode="same")
    env = (1 - np.exp(-t * 45)) * np.exp(-t * 14)
    sfx = filtered * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.42).astype(np.int16)


def _synth_glass_blip(sample_rate: int = 44100, duration: float = 0.14) -> np.ndarray:
    """Refined crystal harmonic tick for Vox/Abram data callout cards."""
    t = np.linspace(0, duration, int(sample_rate * duration))
    s1 = np.sin(2 * np.pi * 1320 * t) * 0.65
    s2 = np.sin(2 * np.pi * 2640 * t) * 0.35
    env = (1 - np.exp(-t * 320)) * np.exp(-t * 28)
    sfx = (s1 + s2) * env
    sfx /= np.max(np.abs(sfx)) + 1e-9
    return (sfx * 32767 * 0.48).astype(np.int16)


_FREESOUND_DISABLED = False


def _fetch_freesound_sfx(query: str, max_duration: float = 2.0) -> str | None:
    """
    Search Freesound for a short transition/whoosh sound and download/cache it.
    Circuit-breaks on 401/403 without printing API tokens in exception logs.
    """
    global _FREESOUND_DISABLED
    if _FREESOUND_DISABLED:
        return None
    import requests
    try:
        from pipeline.config import FREESOUND_API_KEY
    except ImportError:
        return None
    if not FREESOUND_API_KEY:
        return None

    search_url = "https://freesound.org/apiv2/search/text/"
    params = {
        "query": query,
        "filter": f'duration:[0.1 TO {max_duration}] license:"Creative Commons 0"',
        "fields": "id,name,duration,previews",
        "page_size": 8,
        "token": FREESOUND_API_KEY,
    }
    try:
        resp = requests.get(search_url, params=params, timeout=10)
        if resp.status_code in (401, 403):
            _FREESOUND_DISABLED = True
            print(f"[SFX] Freesound returned HTTP {resp.status_code}; disabling Freesound lookups for this run.")
            return None
        resp.raise_for_status()
        results = resp.json().get("results", [])
    except Exception as exc:
        msg = str(exc).replace(FREESOUND_API_KEY, "***")
        print(f"[SFX] Freesound search failed: {msg}")
        return None

    if not results:
        return None

    bad_title_tokens = ("swallow", "vocal", "sing", "speech", "talk", "laugh", "psy", "trance", "edm", "song", "music loop")
    clean_results = [
        r for r in results
        if not any(bt in str(r.get("name", "")).lower() for bt in bad_title_tokens)
    ]
    pick = random.choice(clean_results or results)
    sound_id = pick.get("id")
    preview_url = pick.get("previews", {}).get("preview-hq-mp3")
    if not preview_url:
        return None

    cache_dir = "cache_sfx"
    cache_path = os.path.join(cache_dir, f"sfx_{sound_id}.wav")
    if os.path.exists(cache_path) and os.path.getsize(cache_path) > 1000:
        return cache_path

    print(f"[SFX] Downloading Freesound SFX #{sound_id}: {pick['name']}")
    import tempfile
    import shutil
    import subprocess
    tmpdir = tempfile.mkdtemp(prefix="freesound_sfx_")
    tmp_mp3 = os.path.join(tmpdir, "temp.mp3")
    tmp_wav = os.path.join(tmpdir, "temp.wav")
    try:
        dl = requests.get(preview_url, timeout=15)
        dl.raise_for_status()
        with open(tmp_mp3, "wb") as f:
            f.write(dl.content)

        subprocess.run(
            ["ffmpeg", "-y", "-i", tmp_mp3, "-ar", "44100", "-ac", "1", tmp_wav],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
        )
        os.makedirs(cache_dir, exist_ok=True)
        shutil.copy(tmp_wav, cache_path)
        return cache_path
    except Exception as exc:
        print(f"[SFX] Freesound SFX download/convert failed: {exc}")
        return None


def _read_wav_file(filepath: str) -> np.ndarray:
    with wave.open(filepath, 'rb') as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        n_frames = wf.getnframes()
        data = wf.readframes(n_frames)
        
        if sampwidth == 2:
            sig = np.frombuffer(data, dtype=np.int16)
        elif sampwidth == 1:
            sig = (np.frombuffer(data, dtype=np.uint8).astype(np.int16) - 128) * 256
        else:
            raise ValueError("Unsupported sample width")
            
        if n_channels > 1:
            sig = sig.reshape(-1, n_channels).mean(axis=1).astype(np.int16)
            
        return sig



def _fetch_cached_sfx(category: str) -> str | None:
    """Resolve curated studio-safe cached SFX or clean synth (never pulls comedic/gunshot/quiz web roulette)."""
    cache_dir = "cache_sfx"
    # Curated verified clean assets only (banned: gunshot sfx_833404, quiz ping sfx_644947, multi-whoosh sfx_60019)
    category_files = {
        "dramatic_boom": ["sfx_19284.wav", "sfx_19288.wav", "sfx_461943.wav"],
        "pop_ding": ["sfx_644944.wav", "sfx_644945.wav", "sfx_644946.wav"],
        "record_scratch": ["sfx_633719.wav", "sfx_824189.wav"],
        "success_chime": [],  # Use crisp synthesized crystal blip instead of quiz-show ding
        "transition_whoosh": ["sfx_59537.wav", "sfx_59538.wav", "sfx_59539.wav", "sfx_221361.wav", "sfx_392697.wav", "sfx_423930.wav"],
    }
    for c_file in category_files.get(category, []):
        p = os.path.join(cache_dir, c_file)
        if os.path.exists(p) and os.path.getsize(p) > 500:
            return p
    return None


def create_sfx_track(
    clip_boundary_times: list[float],
    total_duration: float,
    sample_rate: int = 44100,
    whoosh_volume: float = 0.30,
    topic: str = "",
    callout_times: list[float] | None = None,
    sfx_cues: list[tuple[float, str]] | None = None,
) -> str:
    """
    Build a single WAV track that contains:
    - Sub-bass impact at t=0
    - Pre-cut aerodynamic transition whoosh (-0.14s) across each clip/xfade boundary
    - Crisp stat_snap SFX synced to Editorial Callout Badge entrances
    - Narrative twist_glitch / success chime cues aligned to script beats
    """
    os.makedirs("output", exist_ok=True)

    total_samples = int(total_duration * sample_rate)
    track = np.zeros(total_samples, dtype=np.float64)

    from pipeline.config import get_channel_profile, CHANNEL_NICHE
    channel_niche = (os.environ.get("CHANNEL_NICHE") or CHANNEL_NICHE or "science").lower()
    profile = get_channel_profile(channel_niche)
    foley_type = profile.get("foley_type", "digital_tech")

    # 1. Load sound effects
    boom_sig = None
    boom_path = _fetch_cached_sfx("dramatic_boom")
    if boom_path:
        try:
            boom_sig = _read_wav_file(boom_path)
        except Exception:
            pass
    if boom_sig is None:
        boom_sig = _synth_niche_impact(foley_type, sample_rate)

    pop_sig = None
    pop_path = _fetch_cached_sfx("pop_ding")
    if pop_path:
        try:
            pop_sig = _read_wav_file(pop_path)
        except Exception:
            pass
    if pop_sig is None:
        pop_sig = _synth_snap(sample_rate)

    scratch_sig = None
    scratch_path = _fetch_cached_sfx("record_scratch")
    if scratch_path:
        try:
            scratch_sig = _read_wav_file(scratch_path)
        except Exception:
            pass
    if scratch_sig is None:
        scratch_sig = _synth_digital_whoosh(sample_rate, duration=0.3)

    chime_sig = None
    chime_path = _fetch_cached_sfx("success_chime")
    if chime_path:
        try:
            chime_sig = _read_wav_file(chime_path)
        except Exception:
            pass
    if chime_sig is None:
        chime_sig = _synth_snap(sample_rate)

    def _mix_sig(sig: np.ndarray, start_sec: float, gain: float, target_rms: float = 0.16):
        start = max(0, int(start_sec * sample_rate))
        end = min(total_samples, start + len(sig))
        length = end - start
        if length > 0:
            s_float = sig[:length].astype(np.float64) / 32767.0
            cur_rms = float(np.sqrt(np.mean(s_float ** 2))) + 1e-9
            norm_mult = min(5.5, target_rms / cur_rms)
            normalized = np.tanh(s_float * norm_mult)
            track[start:end] += normalized * gain

    # Place subtle sub-bass impact/boom right at hook onset (t=0.02)
    _mix_sig(boom_sig, 0.02, 0.58)

    segment_times = [0.0] + clip_boundary_times + [total_duration]

    def _niche_whoosh():
        if foley_type == "digital_tech":
            return _synth_digital_whoosh(sample_rate)
        elif foley_type in ("organic_nature", "nature_wildlife"):
            return _synth_nature_whoosh(sample_rate)
        elif foley_type == "historical_warfare":
            return _synth_blade_whoosh(sample_rate)
        elif foley_type == "mystery_eerie":
            return _synth_reverse_whoosh(sample_rate)
        elif foley_type == "industrial_machinery":
            return _synth_hydraulic_whoosh(sample_rate)
        return _synth_whoosh(sample_rate)

    # Pre-cut whooshes at visual cut boundaries (peaks across cut, zero unrelated mining/vocal clips)
    whoosh_pool = []
    cache_dir = "cache_sfx"
    whoosh_filenames = ["sfx_59537.wav", "sfx_59538.wav", "sfx_59539.wav", "sfx_221361.wav", "sfx_392697.wav", "sfx_423930.wav"]
    for wf in whoosh_filenames:
        wp = os.path.join(cache_dir, wf)
        if os.path.exists(wp):
            try:
                whoosh_pool.append(_read_wav_file(wp))
            except Exception:
                pass
    # Pure synthesized niche-calibrated air/paper/shutter Foley when cache_sfx absent (zero random quiz/cartoon pulls)

    shutter_sig = _synth_shutter_tick(sample_rate)
    paper_sig = _synth_paper_brush(sample_rate)
    blip_sig = _synth_glass_blip(sample_rate)

    for idx_b, t_sec in enumerate(clip_boundary_times):
        # Alternate organic micro-Foley: main segment transitions get airy whoosh/paper; intra-segment Shot B gets tactile shutter click
        if idx_b % 2 == 0:
            w_sig = random.choice(whoosh_pool) if whoosh_pool else _niche_whoosh()
            gain = whoosh_volume * 0.86
            _mix_sig(w_sig, t_sec - 0.13, gain)
            _mix_sig(paper_sig, t_sec - 0.04, 0.22)
        else:
            _mix_sig(shutter_sig, t_sec - 0.02, 0.28)

    # Tactile glass tick synced cleanly to Editorial Callout Badge appearances
    if callout_times:
        for ct in callout_times:
            _mix_sig(blip_sig, ct, 0.34)
    elif len(segment_times) >= 3:
        _mix_sig(blip_sig, (segment_times[1] + segment_times[2]) / 2.0, 0.28)

    # Narrative beat cues (glitch twist & revelation chime)
    if sfx_cues:
        for t_cue, cue_name in sfx_cues:
            if cue_name == "twist_glitch" and t_cue > 0.5:
                _mix_sig(scratch_sig, t_cue, 0.32)
            elif cue_name == "chime" and t_cue > 0.5:
                _mix_sig(chime_sig, t_cue, 0.40)
            elif cue_name == "sub_boom" and t_cue > 1.0:
                _mix_sig(boom_sig, t_cue, 0.48)
    else:
        if len(segment_times) >= 4:
            _mix_sig(scratch_sig, segment_times[2], 0.30)
        if len(segment_times) >= 3:
            _mix_sig(chime_sig, segment_times[-2], 0.40)

    track_int16 = np.clip(track * 32767, -32768, 32767).astype(np.int16)
    out_path = "output/sfx_track.wav"
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(track_int16.tobytes())
    print("[SFX] Pre-cut Foley, callout snaps & narrative cues track created.")
    return out_path



# ── V6.1 sound design: audited CC0 library, peak-aligned, sparse and motivated ──────────────
# Critic finding: the old cache was mislabelled ("whoosh" = sub-bass hums / game sounds, "boom" =
# cartoon pop at t=0 on every video, "twist" = xylophone) and ~10 SFX fired per 36s via tanh clipping.
SFX_V6_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "sfx_v6")


def _v6_library() -> dict:
    lib: dict = {}
    try:
        with open(os.path.join(SFX_V6_DIR, "manifest.json"), "r") as mf:
            for m in json.load(mf):
                p = os.path.join(SFX_V6_DIR, m["file"])
                if os.path.exists(p):
                    lib.setdefault(m["category"], []).append(dict(m, path=p))
    except Exception as e:
        print(f"[SFX v6] manifest unavailable: {e}")
    return lib


def create_sfx_track_v6(seg_starts: list, seg_durations: list, total_duration: float,
                        card_segments: list | None = None, sample_rate: int = 44100) -> str:
    """At most ~5 motivated events: whooshes on segment cuts (peak on the cut), riser->impact into
    the reveal (segment 3), tick + low hit on kinetic stat cards. Linear peak normalisation."""
    lib = _v6_library()
    if not lib.get("whoosh"):
        raise RuntimeError("SFX v6 library missing")
    total = int(total_duration * sample_rate) + sample_rate
    track = np.zeros(total, dtype=np.float64)
    used: set = set()

    def pick(cat):
        pool = [m for m in lib.get(cat, []) if m["file"] not in used] or lib.get(cat, [])
        if not pool:
            return None
        m = random.choice(pool)
        used.add(m["file"])
        return m

    def place(m, t_peak: float, gain_db: float):
        if not m:
            return
        try:
            sig = _read_wav_file(m["path"]).astype(np.float64) / 32767.0
        except Exception:
            return
        pk = float(np.max(np.abs(sig))) + 1e-9
        sig = sig / pk * (10 ** (gain_db / 20.0))          # linear: peak -> gain_db dBFS, no clipping
        start = int((t_peak - m.get("peak_ms", 0) / 1000.0) * sample_rate)
        if start < 0:
            sig = sig[-start:]
            start = 0
        end = min(total, start + len(sig))
        if end > start:
            track[start:end] += sig[: end - start]

    events = 0
    reveal_t = seg_starts[2] if len(seg_starts) >= 4 else None
    # 1) Whooshes on segment cuts (skip the reveal cut; it gets riser+impact). Max 3.
    for t_cut in seg_starts[1:]:
        if reveal_t is not None and abs(t_cut - reveal_t) < 0.05:
            continue
        if events >= 3:
            break
        place(pick("whoosh"), t_cut - float(os.environ.get("PRELAP_SECONDS", "0.15")), -9.0)  # on the pre-lapped picture cut
        events += 1
    # 2) Riser that peaks on the reveal cut, impact landing on it.
    if reveal_t is not None and reveal_t > 1.5:
        place(pick("riser"), reveal_t - 0.02, -14.0)
        place(pick("impact"), reveal_t, -8.0)
    # 3) Stat cards (same timing as phase5 stat_card_events: t_in = seg+0.25, count-up then lands)
    for si in (card_segments or [])[:2]:
        if si >= len(seg_starts):
            continue
        t_in = seg_starts[si] + 0.25
        t1 = seg_starts[si] + min(seg_durations[si] - 0.15, 2.7)
        t_land = t_in + 0.12 + min(0.6, (t1 - t_in) * 0.35)
        place(pick("tick"), t_in, -16.0)
        if reveal_t is None or abs(t_land - reveal_t) > 1.0:
            place(pick("impact"), t_land, -15.0)

    peak = float(np.max(np.abs(track))) or 1.0
    if peak > 0.89:
        track *= 0.89 / peak
    out_path = "output/sfx_track.wav"
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes((track[: int(total_duration * sample_rate)] * 32767).astype(np.int16).tobytes())
    print(f"[SFX v6] {events} cut whoosh(es), reveal riser+impact={'yes' if reveal_t else 'no'}, "
          f"{len(card_segments or [])} card cue(s); files: {sorted(used)}")
    return out_path


# ── V7: procedural, coherent sound design ───────────────────────────────────────────────
# The V6 CC0 library mixed "Metallic Horror Riser", "Crazy impact" and phone camera shutters:
# random timbres that fought each other and the music. V7 synthesises ONE family of sounds per
# video (air whoosh, sub boom, soft tick) with small random variation, and only places them on
# motivated edit events: the two whip-pan cuts, the reveal cut and kinetic stat cards.

def _v7_biquad_bp(x, fc_arr, q, sr):
    """Time-varying band-pass (RBJ cookbook), vectorized coefficient setup."""
    w0 = (2.0 * np.pi / sr) * fc_arr
    alpha = np.sin(w0) / (2.0 * q)
    inv_a0 = 1.0 / (1.0 + alpha)
    b0_arr = (alpha * inv_a0).tolist()
    a1_arr = (-2.0 * np.cos(w0) * inv_a0).tolist()
    a2_arr = ((1.0 - alpha) * inv_a0).tolist()
    x_list = x.tolist()
    n_len = len(x_list)
    y_list = [0.0] * n_len
    x1 = x2 = y1 = y2 = 0.0
    for n in range(n_len):
        xn = x_list[n]
        b0 = b0_arr[n]
        yn = b0 * (xn - x2) - a1_arr[n] * y1 - a2_arr[n] * y2
        x2, x1 = x1, xn
        y2, y1 = y1, yn
        y_list[n] = yn
    return np.asarray(y_list, dtype=np.float64)


def _v7_whoosh(sr, rng, dur=None):
    dur = dur or rng.uniform(0.55, 0.75)
    n = int(dur * sr)
    t = np.linspace(0, 1, n)
    peak = rng.uniform(0.62, 0.72)                         # whoosh peaks on the cut, then tails
    env = np.where(t < peak, (t / peak) ** 2.2, np.exp(-(t - peak) / (1 - peak) * 4.0))
    f_lo, f_hi = rng.uniform(350, 500), rng.uniform(2200, 3200)
    fc = np.where(t < peak, f_lo + (f_hi - f_lo) * (t / peak) ** 1.5,
                  f_hi - (f_hi - f_lo) * 0.6 * ((t - peak) / (1 - peak)))
    noise = rng.standard_normal(n)
    air = _v7_biquad_bp(noise, fc, 1.1, sr)
    body = _v7_biquad_bp(rng.standard_normal(n), fc * 0.35, 0.8, sr) * 0.6
    sig = (air + body) * env
    return sig, int(peak * n)


def _v7_boom(sr, rng):
    dur = 1.8
    n = int(dur * sr)
    tt = np.arange(n) / sr
    f0, f1 = rng.uniform(62, 72), rng.uniform(34, 40)
    freq = f1 + (f0 - f1) * np.exp(-tt / 0.18)
    phase = 2 * np.pi * np.cumsum(freq) / sr
    sub = np.sin(phase) * np.exp(-tt / rng.uniform(0.32, 0.42))
    click_n = int(0.006 * sr)
    click = np.zeros(n)
    click[:click_n] = rng.standard_normal(click_n) * np.linspace(1, 0, click_n) * 0.35
    sig = np.tanh((sub + click) * 1.6) / np.tanh(1.6)
    return sig, int(0.004 * sr)


def _v7_tick(sr, rng):
    n = int(0.09 * sr)
    tt = np.arange(n) / sr
    ping = np.sin(2 * np.pi * rng.uniform(1700, 2100) * tt) * np.exp(-tt / 0.018)
    burst = _v7_biquad_bp(rng.standard_normal(n), np.full(n, 3800.0), 2.0, sr) * np.exp(-tt / 0.004)
    return 0.55 * ping + burst, 0


def create_sfx_track_v7(seg_starts: list, seg_durations: list, total_duration: float,
                        card_segments: list | None = None, sample_rate: int = 44100,
                        whip_beats: list | None = None) -> str:
    rng = np.random.default_rng()
    total = int(total_duration * sample_rate) + sample_rate
    track = np.zeros(total, dtype=np.float64)
    prelap = float(os.environ.get("PRELAP_SECONDS", "0.15"))
    log = []

    def place(sig_peak, t_peak, gain_db):
        sig, pk_idx = sig_peak
        sig = sig / (float(np.max(np.abs(sig))) + 1e-9) * (10 ** (gain_db / 20.0))
        fo = min(len(sig) // 4, int(0.06 * sample_rate))
        if fo > 0:
            sig = sig.copy()
            sig[-fo:] *= np.linspace(1.0, 0.0, fo) ** 2  # release fade: no truncation click
        start = int(t_peak * sample_rate) - pk_idx
        if start < 0:
            sig, start = sig[-start:], 0
        end = min(total, start + len(sig))
        if end > start:
            track[start:end] += sig[: end - start]

    # whip cuts = boundaries into beats 2 and 4 (same rule as phase7 WHIP_TRANSITIONS)
    if os.environ.get("WHIP_TRANSITIONS", "1") == "1":
        for si in (whip_beats if whip_beats is not None else [1, 3]):
            if si < len(seg_starts):
                place(_v7_whoosh(sample_rate, rng), seg_starts[si] - prelap, -17.0)
                log.append(f"whoosh@{seg_starts[si] - prelap:.2f}")
    if len(seg_starts) >= 4 and seg_starts[2] > 1.5:
        place(_v7_boom(sample_rate, rng), seg_starts[2] - prelap, -9.0)
        log.append(f"boom@{seg_starts[2] - prelap:.2f}")
    for si in (card_segments or [])[:2]:
        if si < len(seg_starts):
            place(_v7_tick(sample_rate, rng), seg_starts[si] + 0.25, -21.0)
            log.append(f"tick@{seg_starts[si] + 0.25:.2f}")

    # gentle fades so nothing clicks; normalise only if summed peaks exceed -1 dBFS
    peak = float(np.max(np.abs(track))) or 1.0
    if peak > 0.89:
        track *= 0.89 / peak
    out_path = "output/sfx_track.wav"
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes((track[: int(total_duration * sample_rate)] * 32767).astype(np.int16).tobytes())
    print(f"[SFX v7] procedural palette: {', '.join(log) or 'none'}")
    return out_path
