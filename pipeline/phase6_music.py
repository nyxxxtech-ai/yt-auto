"""
phase6_music.py — Procedural ambient background music generator.
Generates calm chord-pad loops with a soft shaker pulse using pure numpy.
No torch, no transformers, no model download, no OOM risk. Runs in <2s.

If a FREESOUND_API_KEY is set, tries Freesound CC0 ambient tracks first,
then falls back to the procedural generator on any failure.
"""
import json
import time
import os
import random
import re
import shutil
import subprocess
import tempfile
import numpy as np
import wave

SAMPLE_RATE = 44100
_NOTE_FREQS = {  # octave-4 reference frequencies
    "C": 261.63, "C#": 277.18, "D": 293.66, "D#": 311.13, "E": 329.63,
    "F": 349.23, "F#": 369.99, "G": 392.00, "G#": 415.30, "A": 440.00,
    "A#": 466.16, "B": 493.88,
}
# Calm/ambient 4-chord loops: (root, quality)
_PROGRESSIONS = [
    [("C", "maj"), ("A", "min"), ("F", "maj"), ("G", "maj")],
    [("A", "min"), ("F", "maj"), ("C", "maj"), ("G", "maj")],
    [("D", "min"), ("A#", "maj"), ("F", "maj"), ("C", "maj")],
    [("E", "min"), ("C", "maj"), ("G", "maj"), ("D", "maj")],
]


def _clean_music_query(topic: str) -> str:
    if ":" in topic:
        topic = topic.split(":")[0]
    
    clean = topic.strip().lower()
    intros = [
        "what most people don't know about",
        "what most people don't know about the",
        "the hidden truth about",
        "the hidden truth about the",
        "the secret of",
        "the secret of the",
        "the mystery of",
        "the mystery of the",
        "what you didn't know about",
        "what you didn't know about the",
        "scientists found something inside",
        "scientists found something inside the",
    ]
    for intro in intros:
        if clean.startswith(intro):
            clean = clean[len(intro):].strip()
            break
    return clean


def _adsr(n, attack, release):
    env = np.ones(n)
    a, r = min(attack, n // 2), min(release, n // 2)
    if a:
        env[:a] = np.linspace(0, 1, a)
    if r:
        env[-r:] = np.linspace(1, 0, r)
    return env


def _chord(root, quality, duration, base_octave=3):
    intervals = [0, 4, 7] if quality == "maj" else [0, 3, 7]
    root_freq = _NOTE_FREQS[root] / (2 ** (4 - base_octave))
    n = int(duration * SAMPLE_RATE)
    t = np.linspace(0, duration, n, endpoint=False)
    wave = sum(np.sin(2 * np.pi * root_freq * (2 ** (iv / 12)) * t) for iv in intervals)
    wave += 0.6 * np.sin(2 * np.pi * (root_freq / 2) * t)          # sub-bass, -1 octave
    return wave * _adsr(n, int(0.35 * SAMPLE_RATE), int(0.6 * SAMPLE_RATE))


def _shaker(n_samples, beat_samples):
    track = np.zeros(n_samples)
    tt = np.linspace(0, 0.05, int(0.05 * SAMPLE_RATE))
    hit = np.random.randn(len(tt)) * np.exp(-tt * 90) * 0.08
    for start in range(0, n_samples - len(hit), beat_samples):
        track[start:start + len(hit)] += hit
    return track


def _ticking_clock(n_samples, tick_interval_samples):
    track = np.zeros(n_samples)
    t_tick = np.linspace(0, 0.015, int(0.015 * SAMPLE_RATE))
    # A fast-decay sine hit (1500Hz) combined with short noise burst for a crisp clock click
    tick_sound = np.sin(2 * np.pi * 1500 * t_tick) * np.exp(-t_tick * 400) * 0.08
    tick_sound += np.random.randn(len(t_tick)) * np.exp(-t_tick * 500) * 0.02
    for start in range(0, n_samples - len(tick_sound), tick_interval_samples):
        track[start:start + len(tick_sound)] += tick_sound
    return track


_FREESOUND_MUSIC_DISABLED = False


# ── V9.35 music follows the VIDEO's emotional core, not just the channel: the script writer picks vocal_tone to
#    "match the emotional core of the topic"; a wonder piece about auroras got a track named "Sadness Tumble"
#    because every science video searched "cinematic ambient". ──
_TONE_MOOD = {
    "deep_curiosity": "wonder", "warm_storyteller": "wonder",
    "dramatic_whisper": "tension", "suspenseful_mystery": "tension", "dark_revelation": "tension",
    "energetic_storytelling": "drive", "bold_authority": "epic", "playful_wit": "playful",
}
_MOOD_FS = {
    "wonder": ["ethereal ambient", "inspiring ambient", "ambient piano"],
    "tension": ["cinematic tension", "suspense ambient", "dark ambient music"],
    "drive": ["cinematic pulse", "driving electronic", "documentary electronic"],
    "epic": ["epic cinematic", "orchestral cinematic", "cinematic build"],
    "playful": ["playful pizzicato", "quirky", "light hearted ambient"],
}
_MOOD_OV = {
    "wonder": ["ambient", "chillout", "ambient cinematic"],
    "tension": ["dark ambient", "soundtrack", "cinematic"],
    "drive": ["cinematic electronic", "electronica", "pulse"],
    "epic": ["epic orchestral", "filmscore", "orchestral"],
    "playful": ["downtempo", "lounge", "chillout"],
}
_MOOD_ANTI = {
    "wonder": re.compile(r"\b(sad|sadness|sorrow|grief|griev|tragic|tragedy|melanchol|horror|creepy|scary|funeral|"
                         r"lament|depress|despair|death|war)\w*", re.I),
    "tension": re.compile(r"\b(happy|cheerful|joy|uplifting|funny|comedy|cute|kids|lullaby|summer|party)\w*", re.I),
    "drive": re.compile(r"\b(sad|sadness|sleep|lullaby|meditation|funeral|lament)\w*", re.I),
    "epic": re.compile(r"\b(sad|sadness|sleep|lullaby|cute|funny|comedy)\w*", re.I),
    "playful": re.compile(r"\b(sad|sadness|horror|dark|tragic|tension|suspense|creepy|funeral|war)\w*", re.I),
}
_MOOD_FILE = os.path.join("cache_music", "moods.json")


def _music_mood() -> str:
    try:
        with open("output/script.json") as f:
            return _TONE_MOOD.get(str(json.load(f).get("vocal_tone") or ""), "")
    except Exception:
        return ""


def _mood_ok(mood: str, text: str) -> bool:
    rx = _MOOD_ANTI.get(mood)
    return not (rx and rx.search(str(text or "")))


def _cache_moods() -> dict:
    try:
        with open(_MOOD_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _remember_mood(fname: str, mood: str) -> None:
    if not mood:
        return
    try:
        d = _cache_moods()
        d[os.path.basename(fname)] = mood
        os.makedirs(os.path.dirname(_MOOD_FILE), exist_ok=True)
        with open(_MOOD_FILE, "w") as f:
            json.dump(d, f)
    except Exception:
        pass


def _fetch_freesound_music(topic: str, duration_seconds: int) -> str | None:
    """Try to download a CC0 ambient track from Freesound. Returns wav path or None."""
    global _FREESOUND_MUSIC_DISABLED
    if _FREESOUND_MUSIC_DISABLED:
        return None
    try:
        import requests
        from pipeline.config import FREESOUND_API_KEY
    except ImportError:
        return None
    if not FREESOUND_API_KEY:
        return None

    search_url = "https://freesound.org/apiv2/search/text/"
    
    channel_env = (os.environ.get("CHANNEL_NICHE") or "").lower()
    if not channel_env:
        try:
            from pipeline.config import CHANNEL_NICHE as _cn
            channel_env = _cn.lower()
        except Exception:
            channel_env = "science"

    is_natural = (channel_env == "nature")
    is_history = (channel_env == "history")
    is_engineering = (channel_env == "engineering")
    is_mystery = (channel_env == "mystery")
    is_science = (channel_env in ("science", "general", ""))

    clean_topic = _clean_music_query(topic)

    if "wedding" in topic.lower() or "marriage" in topic.lower() or "romantic" in topic.lower():
        queries = ["romantic ambient", "piano ambient"]
    elif is_history:
        queries = ["orchestral dark", "cinematic tension", "cinematic ambient"]
    elif is_engineering:
        queries = ["cinematic ambient", "ambient electronic music", "orchestral ambient"]
    elif is_natural:
        queries = ["ambient piano", "cinematic ambient", "orchestral ambient"]
    elif is_mystery:
        queries = ["dark ambient music", "cinematic tension", "suspense ambient"]
    else:
        queries = ["cinematic ambient", "ambient electronic music", "ambient piano"]

    _mood = _music_mood()
    if _mood:
        queries = _MOOD_FS[_mood] + [q for q in queries if q not in _MOOD_FS[_mood]][:1]
        print(f"[Music] mood '{_mood}' (from the script's vocal tone)")

    history_file = "music_history.json"
    recent_ids = set()
    if os.path.exists(history_file):
        try:
            with open(history_file, "r") as hf:
                recent_ids = set(json.load(hf)[-5:])
        except Exception:
            pass

    for query in queries:
        print(f"[Music] Searching Freesound for '{query}' ...")
        params = {
            "query": query,
            "filter": f'duration:[{max(20, duration_seconds - 5)} TO {max(90, duration_seconds * 6)}] license:"Creative Commons 0"',
            "fields": "id,name,duration,previews,avg_rating,num_ratings,num_downloads,tags",
            "sort": "rating_desc",
            "page_size": 30,
            "token": FREESOUND_API_KEY,
        }
        try:
            resp = requests.get(search_url, params=params, timeout=15)
            if resp.status_code in (401, 403):
                _FREESOUND_MUSIC_DISABLED = True
                print(f"[Music] Freesound returned HTTP {resp.status_code}; skipping Freesound for this run.")
                return None
            resp.raise_for_status()
            results = resp.json().get("results", [])
        except Exception as exc:
            msg = str(exc).replace(FREESOUND_API_KEY, "***")
            print(f"[Music] Freesound search failed: {msg}")
            continue

        if not results:
            print(f"[Music] No Freesound results for '{query}', trying next query...")
            continue

        bad_words = ("vocal", "sing", "speech", "talking", "christmas", "jingle", "wedding", "comedy", "ringtone")
        fresh_results = [
            r for r in results
            if f"freesound_{r.get('id')}.wav" not in recent_ids
            and not any(bw in str(r.get("name", "")).lower() for bw in bad_words)
            and _mood_ok(_mood, f"{r.get('name', '')} {' '.join(map(str, r.get('tags') or []))}")
        ]
        # V9: rank by listener evidence instead of a random pick (a random "synth pulse" hit was a 2-chord loop).
        # Loops / beats / sample-pack material are not music beds.
        _not_music = re.compile(r"\b(loop|bpm|beat|drum|kick|snare|hihat|chord|sample|test|preset|stem|fx|sfx|riser|hit|"
                                r"ambience|field[- ]?recording|birdsong|birds|rain|traffic|street|city|crowd|construction|"
                                r"morning|forest|wind|nature[- ]?sounds?|recording|soundscape of)\b", re.I)
        def _rank(r):
            import math
            return float(r.get("avg_rating") or 0) * math.log1p(float(r.get("num_downloads") or 0)) * \
                (1.0 if int(r.get("num_ratings") or 0) >= 3 else 0.5)
        results = [r for r in results if _mood_ok(_mood, f"{r.get('name', '')} {' '.join(map(str, r.get('tags') or []))}")]
        if not results:
            print(f"[Music] every '{query}' result contradicts the '{_mood}' mood; next query")
            continue
        musical = [r for r in (fresh_results or results)
                   if not _not_music.search(f"{r.get('name', '')} {' '.join(map(str, r.get('tags') or []))}")]
        ranked = sorted(musical or fresh_results or results, key=_rank, reverse=True)
        pick = random.choice(ranked[:3])
        print(f"[Music] Freesound pick: '{pick.get('name', '')}' rating={pick.get('avg_rating')} "
              f"downloads={pick.get('num_downloads')}")
        sound_id = pick.get("id")
        preview_url = pick.get("previews", {}).get("preview-hq-mp3")
        if not preview_url:
            print("[Music] Selected result has no HQ preview, skipping.")
            continue

        cache_dir = "cache_music"
        cache_path = os.path.join(cache_dir, f"freesound_{sound_id}.wav")
        _remember_mood(cache_path, _mood)
        if os.path.exists(cache_path) and os.path.getsize(cache_path) > 1000:
            print(f"[Music] Found cached Freesound track #{sound_id} → {cache_path}")
            return cache_path

        print(f"[Music] Downloading Freesound #{sound_id}: {pick['name']} ({pick['duration']:.1f}s)")
        tmpdir = tempfile.mkdtemp(prefix="freesound_")
        tmp_mp3 = os.path.join(tmpdir, "temp.mp3")
        tmp_wav = os.path.join(tmpdir, "temp.wav")
        try:
            dl = requests.get(preview_url, timeout=30)
            dl.raise_for_status()
            with open(tmp_mp3, "wb") as f:
                f.write(dl.content)

            subprocess.run(
                ["ffmpeg", "-y", "-i", tmp_mp3, "-ar", "44100", "-ac", "1", tmp_wav],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
            )
            print("[Music] Freesound track converted to wav successfully.")
            
            # Save to cache
            os.makedirs(cache_dir, exist_ok=True)
            shutil.copy(tmp_wav, cache_path)
            print(f"[Music] Cached Freesound track to {cache_path}")
            shutil.rmtree(tmpdir, ignore_errors=True)
            return cache_path
        except Exception as exc:
            print(f"[Music] Freesound download/convert failed: {exc}")
            continue

    return None


def _archive_audio(topic: str) -> str | None:
    try:
        import requests
        clean_topic = _clean_music_query(topic)
        r = requests.get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": f'({clean_topic} ambient) AND mediatype:audio AND licenseurl:"https://creativecommons.org/publicdomain/zero/1.0/"',
                "fl[]": "identifier",
                "rows": 5,
                "output": "json",
            },
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
        r.raise_for_status()
        docs = r.json().get("response", {}).get("docs", [])
        if not docs:
            return None
        pick = random.choice(docs[:3])
        identifier = pick["identifier"]
        # Fetch the actual file list for this item
        meta = requests.get(
            f"https://archive.org/metadata/{identifier}",
            timeout=15
        ).json()
        files = [f for f in meta.get("files", [])
                 if f.get("format", "").lower() in ("mp3", "ogg vorbis", "flac")]
        if not files:
            return None
        f = files[0]
        return f"https://archive.org/download/{identifier}/{f['name']}"
    except Exception as e:
        print(f"[Music] Archive audio failed: {e}")
        return None


NICHE_TRACK_METADATA = {
    "science": {
        "crypto.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Crypto.mp3", ["quantum", "computing", "ai", "paradox", "simulation", "algorithm", "silicon", "time", "ground floor", "black hole", "relativity", "micro-robot", "circuit"]),
        "the_complex.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/The%20Complex.mp3", ["cyber", "hacking", "digital", "neural", "electric", "futuristic", "particle", "laser", "physics", "spokes"]),
        "future_gladiator.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Future%20Gladiator.mp3", ["robot", "combat", "kinetic", "energy", "fusion", "breakthrough", "materials", "engine"]),
        "static_motion.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Static%20Motion.mp3", ["cosmic", "galaxy", "deep space", "nebula", "radiation", "universe", "astronomy", "saturn", "rings"]),
        "overriding_concern.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Overriding%20Concern.mp3", ["experiment", "nuclear", "chemistry", "mutation", "danger", "hazard", "reaction", "laboratory"]),
        "echoes_of_time.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Echoes%20of%20Time.mp3", ["spacetime", "ancient stars", "telescope", "gravitational", "light", "dimension", "infinite"]),
    },
    "nature": {
        "dark_fog.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Dark%20Fog.mp3", ["deep sea", "abyss", "bioluminescence", "squid", "shark", "anglerfish", "predator", "ocean", "trench"]),
        "thunder_dreams.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Thunder%20Dreams.mp3", ["apex", "colossal", "whale", "giant", "mammal", "elephant", "lethal", "water"]),
        "deep_noise.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Deep%20Noise.mp3", ["subterranean", "cave", "fungi", "strange", "unseen", "creature", "darkness", "blind"]),
        "long_note_two.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Long%20Note%20Two.mp3", ["immortal", "tardigrade", "regeneration", "frozen", "ancient", "microscopic", "bacteria", "fossil", "coelacanth"]),
        "spacial_harvest.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Spacial%20Harvest.mp3", ["parasite", "mimicry", "adaptation", "bizarre", "evolution", "strike", "mantis shrimp", "plasma"]),
        "shamanistic.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Shamanistic.mp3", ["jungle", "forest", "survival", "instinct", "hunt", "primal", "predator", "wild"]),
    },
    "history": {
        "five_armies.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Five%20Armies.mp3", ["battle", "legion", "siege", "empire", "cavalry", "army", "ancient", "rome", "spartan"]),
        "clash_defiant.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Clash%20Defiant.mp3", ["guerrilla", "traps", "declassified", "military", "deception", "ghost army", "wwii", "inflatable"]),
        "hitman.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Hitman.mp3", ["assassin", "spy", "ninja", "secret", "treaty", "poison", "shadow", "ambush", "fog"]),
        "prelude_and_action.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Prelude%20and%20Action.mp3", ["tactics", "maneuver", "artillery", "command", "warrior", "weapon", "rubber", "chemistry"]),
        "dangerous.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Dangerous.mp3", ["invasion", "blockade", "conquest", "doom", "ruthless", "warlord", "catastrophe"]),
        "volatile_reaction.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Volatile%20Reaction.mp3", ["gunpowder", "blitzkrieg", "revolution", "rebellion", "castle", "explosive", "charge"]),
    },
    "mystery": {
        "unseen_horrors.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Unseen%20Horrors.mp3", ["cold case", "vanished", "anomaly", "sighting", "creature", "cryptid", "forest", "cave", "patagonia", "baghdad battery"]),
        "metaphysik.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Metaphysik.mp3", ["ancient ruins", "radio", "signal", "cosmic", "radio burst", "bursts", "void", "space", "sun"]),
        "awkward_meeting.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Awkward%20Meeting.mp3", ["bunker", "classified", "ufo", "government", "files", "project", "conspiracy"]),
        "symmetry.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Symmetry.mp3", ["geometric", "richat", "structure", "sahara", "orbit", "megalith", "circle", "formation"]),
        "anxiety.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Anxiety.mp3", ["enigma", "lost", "bermuda", "chilling", "disturbing", "unsolved", "paradox"]),
        "evening_fall_-_harp.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Evening%20Fall%20-%20Harp.mp3", ["civilization", "sunken", "crypt", "tomb", "pyramid", "haunting", "legend"]),
    },
    "engineering": {
        "mechanolith.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Mechanolith.mp3", ["tunnel", "bridge", "excavator", "skyscraper", "structure", "akashi", "suspension", "earthquake"]),
        "industrial_cinematic.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Industrial%20Cinematic.mp3", ["subsea", "oil rig", "space elevator", "mega", "breakthrough", "concrete", "ocean", "rock"]),
        "heavy_interlude.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Heavy%20Interlude.mp3", ["crane", "cern", "particle", "collider", "reactor", "fusion", "quantum"]),
        "militaire_electronic.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Militaire%20Electronic.mp3", ["supersonic", "sr-71", "aircraft", "hypersonic", "submarine", "mach"]),
        "noise_attack.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Noise%20Attack.mp3", ["mach 10", "heat shield", "thruster", "rocket", "hyperloop", "speed", "self-repairing"]),
        "neolith.wav": ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/Neolith.mp3", ["dam", "three gorges", "panama", "colossal", "megastructure", "foundation", "living concrete"]),
    }
}



# ── V6: licence-compliant attribution + original Lyria score ───────────────────
def _write_music_credit(line: str) -> None:
    """CC-BY tracks (e.g. Kevin MacLeod / incompetech) REQUIRE this exact-style credit in the
    description. Until V6 no credit was written anywhere, so every upload was out of licence."""
    try:
        os.makedirs("output", exist_ok=True)
        with open("output/music_credit.json", "w") as cf:
            json.dump({"credit": line}, cf)
    except Exception:
        pass


def _incompetech_credit(url_or_name: str) -> str:
    import urllib.parse as _up
    base = _up.unquote(os.path.basename(url_or_name)).rsplit(".", 1)[0]
    title = base.replace("_", " ").title()
    return (f'"{title}" Kevin MacLeod (incompetech.com)\n'
            "Licensed under Creative Commons: By Attribution 4.0 License\n"
            "http://creativecommons.org/licenses/by/4.0/")


_LYRIA_DISABLED = False

_LYRIA_MOODS = {
    "science": "curious, precise, quietly awe-struck; felt piano ostinato, plucked synth arpeggio, soft cello pulse",
    "nature": "organic, warm, vast; marimba and kalimba patterns, airy strings, light hand percussion",
    "history": "grave, tense, cinematic; low strings ostinato, frame drum and taiko, distant brass swell",
    "mystery": "uneasy, investigative; detuned piano, sub drone, ticking percussion, sparse bowed metal",
    "engineering": "driving, industrial, confident; muted guitar chug, analog synth bass, metallic percussion",
    "business": "sleek, tense, clever; staccato strings, minimal electronic pulse, clean piano stabs",
}


def _lyria_music(topic: str, duration_seconds: int, niche: str, out_wav: str) -> bool:
    """Original instrumental cue per video via Gemini Lyria (no stock-library repetition, no Content ID
    collisions). Needs Lyria quota on the Gemini project (free tier returned 429 on 2026-11-30);
    fails soft and disables itself for the run on quota/permission errors."""
    global _LYRIA_DISABLED
    if _LYRIA_DISABLED or os.environ.get("MUSIC_ENGINE", "auto") not in ("auto", "lyria"):
        return False
    try:
        import base64 as _b64
        import requests
        keys = [k.strip() for k in (os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY") or "").split(",") if k.strip()]
        if not keys:
            return False
        bpm = random.choice([84, 90, 96, 104, 110])
        mood = _LYRIA_MOODS.get(niche, _LYRIA_MOODS["science"])
        prompt = (
            f"Instrumental documentary underscore, about {int(duration_seconds)} seconds, {bpm} BPM. Mood: {mood}. "
            f"Subject: {topic[:120]}. Starts immediately (no long intro), keeps a steady pulse, a brief 1-bar "
            "breakdown about a third of the way in, then builds to a confident resolved ending. Mid-range kept sparse "
            "so a narrator sits on top. No vocals, no lyrics, no EDM drops, no risers longer than one bar."
        )
        for model in [os.environ.get("LYRIA_MODEL", "lyria-3.5"), "lyria-3-clip-preview"]:
            for key in random.sample(keys, len(keys)):
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": key}, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=240,
                )
                if r.status_code in (403, 404):
                    break
                if r.status_code == 429:
                    continue
                if r.status_code != 200:
                    continue
                for part in r.json()["candidates"][0]["content"]["parts"]:
                    inl = part.get("inlineData")
                    if inl and str(inl.get("mimeType", "")).startswith("audio"):
                        raw = f"output/lyria_raw.{ 'mp3' if 'mpeg' in inl['mimeType'] else 'wav'}"
                        with open(raw, "wb") as f:
                            f.write(_b64.b64decode(inl["data"]))
                        subprocess.run(["ffmpeg", "-y", "-i", raw, "-ar", "44100", "-ac", "1", out_wav],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                        print(f"[Music] Original Lyria score generated ({model}, {bpm} BPM).")
                        return os.path.exists(out_wav) and os.path.getsize(out_wav) > 100_000
        print("[Music] Lyria unavailable (quota/permission). Falling back to library.")
    except Exception as e:
        print(f"[Music] Lyria note: {str(e)[:160]}")
    _LYRIA_DISABLED = True
    return False


_OV_MOODS = {
    "science": ["electronic ambient", "downtempo electronic", "synth", "electronica"],
    "nature": ["ambient cinematic", "chillout", "downtempo", "ambient"],
    "history": ["filmscore", "epic orchestral", "cinematic", "orchestral"],
    "engineering": ["cinematic electronic", "minimal electronic", "pulse", "soundtrack"],
    "business": ["minimal", "downtempo", "soundtrack", "piano minimal"],
}
_OV_GOOD_GENRES = {"electronic", "ambient", "downtempo", "chillout", "electronica", "filmscore", "soundtrack",
                   "cinematic", "orchestral", "classical", "neoclassical", "techno", "idm", "triphop", "hiphop",
                   "lounge", "newage", "synthpop", "house", "minimal", "instrumentalpop", "experimental"}


def _openverse_music(niche: str, recent: list) -> tuple[str, str, str] | None:
    """V7: fresh CC0 / CC-BY full-length tracks (Jamendo/ccMixter via Openverse, no API key).
    Never NC/ND licences (channels are monetized). Returns (local_path, credit_line, track_id)."""
    import random as _r
    import requests as _rq
    if os.environ.get("OPENVERSE_MUSIC", "1") != "1":
        return None
    moods = list(_OV_MOODS.get(niche, _OV_MOODS["science"]))
    _r.shuffle(moods)
    _mood = _music_mood()
    if _mood:  # V9.35: the video's mood leads, the channel's sound follows
        moods = list(_MOOD_OV[_mood]) + [m for m in moods if m not in _MOOD_OV[_mood]]
    cache_dir = "cache_music"
    os.makedirs(cache_dir, exist_ok=True)
    for q in moods[:3]:
        try:
            r = _rq.get("https://api.openverse.org/v1/audio/",
                        params={"q": q, "license": "by,cc0", "source": "jamendo,ccmixter",
                                "page_size": 20, "page": _r.randint(1, 2)},
                        headers={"User-Agent": "yt-auto-music/1.0"}, timeout=20)
            if r.status_code != 200:
                print(f"[Music] Openverse {r.status_code} for '{q}'")
                continue
            res = r.json().get("results", [])
        except Exception as e:
            print(f"[Music] Openverse error: {e}")
            continue
        good = []
        for t in res:
            tid = f"ov_{t.get('id')}"
            dur = (t.get("duration") or 0) / 1000.0
            genres = {str(g).lower().replace("-", "").replace(" ", "") for g in (t.get("genres") or [])}
            title = str(t.get("title") or "").lower()
            if tid in recent or not t.get("url") or not (55 <= dur <= 420):
                continue
            if str(t.get("license", "")).lower() not in ("by", "cc0"):
                continue
            if any(b in title for b in ("vocal", "song", "feat", "ft.", "amateur", "demo", "test", "karaoke", "rap ", "lyrics")):
                continue
            if not genres or not (genres & _OV_GOOD_GENRES) or genres & {"rock", "metal", "pop", "punk", "country", "folk", "reggae", "jazz", "blues", "singersongwriter",
                                                                          "dance", "house", "edm", "dubstep", "trance"}:
                continue
            _tags = {str((x or {}).get("name", "")).lower() for x in (t.get("tags") or []) if isinstance(x, dict)}
            if _tags & {"vocal", "vocals", "male", "female", "voice", "singer", "lyrics", "rap", "choir", "speech"}:
                continue  # V7.5.3: Jamendo marks vocals in TAGS, not titles
            if not _mood_ok(_mood, f"{title} {' '.join(_tags)}"):
                continue
            good.append(t)
        _r.shuffle(good)
        for t in good[:3]:
            tid = f"ov_{t.get('id')}"
            mp3 = os.path.join(cache_dir, f"{tid}.mp3")
            try:
                if not os.path.exists(mp3):
                    with _rq.get(t["url"], timeout=60, stream=True) as dl:
                        dl.raise_for_status()
                        with open(mp3 + ".part", "wb") as f:
                            for chunk in dl.iter_content(65536):
                                f.write(chunk)
                    os.replace(mp3 + ".part", mp3)  # a truncated download is never mistaken for a track
                wav = os.path.join(cache_dir, f"{tid}.wav")
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", mp3, "-t", "120", "-ac", "1", "-ar", "44100", wav],
                               check=True, timeout=120)
                os.remove(mp3)
                lic = "CC0" if str(t.get("license")).lower() == "cc0" else f"CC BY {t.get('license_version') or '4.0'}"
                credit = (f"Music: \"{t.get('title')}\" by {t.get('creator')} ({lic}) "
                          f"{t.get('foreign_landing_url') or ''}").strip()
                # keep the cache small: newest 12 Openverse tracks
                ov = sorted((f for f in os.listdir(cache_dir) if f.startswith("ov_")),
                            key=lambda f: os.path.getmtime(os.path.join(cache_dir, f)))
                for old in ov[:-12]:
                    try:
                        os.remove(os.path.join(cache_dir, old))
                    except OSError:
                        pass
                print(f"[Music] Openverse track: {t.get('title')} by {t.get('creator')} [{lic}] genres={t.get('genres')}")
                return wav, credit, tid
            except Exception as e:
                print(f"[Music] Openverse download failed: {e}")
    return None


def generate_music(topic: str, duration_seconds: int = 35) -> str:
    out_path = "output/music.wav"
    if os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
        print("Background music already exists, skipping generation.")
        return out_path

    # ── Priority 1: Live Freesound CC0 modern editorial stems (avoids stale 2012 Incompetech stock) ──
    cache_dir = "cache_music"
    os.makedirs(cache_dir, exist_ok=True)
    from pipeline.config import CHANNEL_NICHE as _CFG_NICHE
    niche = (os.environ.get("CHANNEL_NICHE") or _CFG_NICHE or "").lower()
    if not niche:
        top_lower = topic.lower()
        if any(w in top_lower for w in ["space", "science", "quantum", "crystal", "chemistry", "relativity", "ai", "physics", "telescope"]):
            niche = "science"
        elif any(w in top_lower for w in ["mystery", "unsolved", "secret", "cryptid", "anomaly", "enigma", "disappeared", "vanish"]):
            niche = "mystery"
        elif any(w in top_lower for w in ["history", "war", "ancient", "battle", "siege", "empire", "soldier", "army"]):
            niche = "history"
        elif any(w in top_lower for w in ["animal", "ocean", "nature", "species", "abyss", "squid", "shark", "predator", "biology"]):
            niche = "nature"
        elif any(w in top_lower for w in ["mega", "engine", "build", "bridge", "tunnel", "dam", "machinery", "aircraft", "structure"]):
            niche = "engineering"
        else:
            niche = "science"

    history_file = "music_history.json"
    recent_history = []
    if os.path.exists(history_file):
        try:
            with open(history_file, "r") as hf:
                recent_history = json.load(hf)
        except Exception:
            recent_history = []

    def _energy_offset(path: str) -> float:
        """V6.1: start the bed where the track has energy (skip slow intros / silence)."""
        try:
            import soundfile as _sf
            data, sr = _sf.read(path, always_2d=False)
            if getattr(data, "ndim", 1) > 1:
                data = data.mean(axis=1)
            win = int(sr * 0.5)
            n = len(data) // win
            if n < 8:
                return 0.0
            rms = np.sqrt(np.mean(data[: n * win].reshape(n, win) ** 2, axis=1))
            thr = 0.6 * float(np.percentile(rms, 90))
            limit = max(1, int(n * 0.35))
            for i in range(limit):
                if rms[i] >= thr:
                    return round(i * 0.5, 2)
            return round(limit * 0.5, 2)
        except Exception:
            return 0.0

    def _finalize_music_bed(src_wav: str, track_id: str) -> str:
        os.makedirs("output", exist_ok=True)
        norm_cache = os.path.join(cache_dir, f"norm_{re.sub(r'[^a-zA-Z0-9._-]', '_', track_id)}.wav")
        if os.path.exists(norm_cache) and os.path.getsize(norm_cache) > 50_000:
            shutil.copy(norm_cache, out_path)
        else:
            off = _energy_offset(src_wav)
            if off > 0:
                print(f"[Music] Skipping {off:.1f}s low-energy intro.")
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-threads", "2", "-ss", f"{off:.2f}", "-i", src_wav,
                     "-af", "loudnorm=I=-18:TP=-2.0:LRA=7", "-ar", "44100", "-ac", "1", out_path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                )
                try:
                    shutil.copy(out_path, norm_cache)
                except Exception:
                    pass
            except Exception:
                shutil.copy(src_wav, out_path)
        recent_history.append(track_id)
        try:
            with open(history_file, "w") as hf:
                json.dump(recent_history[-40:], hf)
        except Exception:
            pass
        return out_path

    # 0. V6: original per-video Lyria score (auto-enabled once the Gemini project has Lyria quota)
    _lyria_wav = "output/lyria_score.wav"
    if _lyria_music(topic, duration_seconds, niche, _lyria_wav):
        _write_music_credit("Original score generated for this video (Google Lyria).")
        return _finalize_music_bed(_lyria_wav, f"lyria_{int(time.time())}")

    # 0.5 V7: fresh licensed full-length track per video (no repeats; credit goes to description)
    _ov = _openverse_music(niche, recent_history)
    if _ov:
        _write_music_credit(_ov[1])
        return _finalize_music_bed(_ov[0], _ov[2])

    # 1a. Cached fresh Freesound stems (rotating non-repeating tracks)
    cached_fs = [
        f for f in os.listdir(cache_dir)
        if f.startswith("freesound_") and f.endswith(".wav") and os.path.getsize(os.path.join(cache_dir, f)) > 100000
    ]
    fresh_fs = [f for f in cached_fs if f not in recent_history[-3:]]
    _mood = _music_mood()
    if _mood:  # V9.35: a cached stem is only reused under a video of the same mood
        _cm = _cache_moods()
        fresh_fs = [f for f in fresh_fs if _cm.get(f) == _mood]
    if not fresh_fs or random.random() < 0.55:
        try:
            fs_wav = _fetch_freesound_music(topic, duration_seconds)
            if fs_wav and os.path.exists(fs_wav) and os.path.getsize(fs_wav) > 1000:
                tid = os.path.basename(fs_wav)
                print(f"[Music] Selected fresh Freesound CC0 stem -> {tid}")
                return _finalize_music_bed(fs_wav, tid)
        except Exception as exc:
            print(f"[Music] Freesound fetch failed ({exc})")
    if fresh_fs:
        chosen_fs = random.choice(fresh_fs)
        print(f"[Music] Selected rotating cached Freesound stem -> {chosen_fs}")
        return _finalize_music_bed(os.path.join(cache_dir, chosen_fs), chosen_fs)

    # ── Priority 2: Internet Archive Audio CC0 ────────────────────────────────
    try:
        print(f"[Music] Searching Internet Archive audio for '{topic}'...")
        arch_url = _archive_audio(topic)
        if arch_url:
            print(f"[Music] Downloading Internet Archive audio: {arch_url}")
            import requests
            import tempfile
            dl = requests.get(arch_url, timeout=40)
            dl.raise_for_status()
            with tempfile.TemporaryDirectory(prefix="archive_audio_") as tmpdir:
                ext = "mp3"
                if ".ogg" in arch_url.lower():
                    ext = "ogg"
                elif ".flac" in arch_url.lower():
                    ext = "flac"
                tmp_input = os.path.join(tmpdir, f"input.{ext}")
                tmp_wav = os.path.join(tmpdir, "output.wav")
                with open(tmp_input, "wb") as f:
                    f.write(dl.content)
                subprocess.run(
                    ["ffmpeg", "-y", "-i", tmp_input, "-ar", "44100", "-ac", "1", tmp_wav],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                )
                if os.path.exists(tmp_wav) and os.path.getsize(tmp_wav) > 1000:
                    print(f"[Music] Using Internet Archive Audio track -> {out_path}")
                    return _finalize_music_bed(tmp_wav, f"archive_{abs(hash(arch_url)) % 100000}")
    except Exception as exc:
        print(f"[Music] Internet Archive audio fallback failed ({exc})")

    # ── Priority 3: Curated niche fallback library ────────────────────────────
    niche_tracks = NICHE_TRACK_METADATA.get(niche, NICHE_TRACK_METADATA["science"])
    top_lower = topic.lower()
    scores = {}
    for track_file, (dl_url, kws) in niche_tracks.items():
        score = sum(3 for kw in kws if kw in top_lower)
        if track_file in recent_history[-3:]:
            score -= 6
        scores[track_file] = score

    sorted_tracks = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    best_track_name = sorted_tracks[0][0]
    best_url = niche_tracks[best_track_name][0]
    local_track_path = os.path.join(cache_dir, best_track_name)
    print(f"[Music] Fallback niche match for '{niche}': selected '{best_track_name}' (Score: {sorted_tracks[0][1]})")

    if not (os.path.exists(local_track_path) and os.path.getsize(local_track_path) > 100000):
        try:
            import urllib.request
            tmp_mp3 = f"/tmp/{best_track_name}.mp3"
            req = urllib.request.Request(best_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as resp, open(tmp_mp3, "wb") as f:
                f.write(resp.read())
            subprocess.run(
                ["ffmpeg", "-y", "-i", tmp_mp3, "-ar", "44100", "-ac", "1", local_track_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True
            )
            if os.path.exists(tmp_mp3): os.remove(tmp_mp3)
        except Exception as dl_err:
            print(f"[Music] CDN download failed for '{best_track_name}': {dl_err}.")

    if os.path.exists(local_track_path) and os.path.getsize(local_track_path) > 100000:
        print(f"[Music] Selected fallback track ({niche}): {best_track_name} -> {out_path}")
        if "incompetech.com" in best_url:
            _write_music_credit(_incompetech_credit(best_url))
        return _finalize_music_bed(local_track_path, best_track_name)

    local_wavs = [os.path.join(cache_dir, f) for f in os.listdir(cache_dir) if f.endswith(".wav") and os.path.getsize(os.path.join(cache_dir, f)) > 100000]
    if local_wavs:
        chosen = random.choice(local_wavs)
        print(f"[Music] Using cached wav fallback: {chosen}")
        _cname = os.path.basename(chosen)
        for _tracks in NICHE_TRACK_METADATA.values():
            if _cname in _tracks and "incompetech.com" in _tracks[_cname][0]:
                _write_music_credit(_incompetech_credit(_tracks[_cname][0]))
                break
        return _finalize_music_bed(chosen, _cname)

    # ── Fallback: procedural ambient generation ──────────────────────────────
    print(f"Generating procedural ambient background music ({duration_seconds}s)...")
    os.makedirs("output", exist_ok=True)

    from pipeline.config import get_channel_profile
    profile = get_channel_profile(niche)
    niche_progressions = profile.get("procedural_chords") or _PROGRESSIONS
    bpm = profile.get("music_bpm", 120)
    foley_type = profile.get("foley_type", "digital_tech")

    progression = random.choice(niche_progressions)
    chord_dur = 4.0
    loop = np.concatenate([_chord(r, q, chord_dur) for r, q in progression])
    reps = int(np.ceil(duration_seconds * SAMPLE_RATE / len(loop))) + 1
    track = np.tile(loop, reps)[: int(duration_seconds * SAMPLE_RATE)]

    # Dynamic rhythmic pulse customized per niche BPM
    tick_interval = int((60.0 / bpm) * SAMPLE_RATE)
    if foley_type == "organic_nature":
        pulse = _shaker(len(track), tick_interval)
    elif foley_type == "historical_warfare":
        pulse = _ticking_clock(len(track), tick_interval) * 0.95
    elif foley_type == "industrial_machinery":
        pulse = _ticking_clock(len(track), tick_interval) * 1.3
    else:
        pulse = _ticking_clock(len(track), tick_interval)

    track = track * 0.45 + pulse
    track = track / (np.max(np.abs(track)) + 1e-9) * 0.65
    track_int16 = (track * 32767).clip(-32768, 32767).astype(np.int16)
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(track_int16.tobytes())
    print(f"Procedural music saved ({progression} @ {bpm} BPM)")
    return out_path

