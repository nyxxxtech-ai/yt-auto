"""
Creative Director (V6) — anti-template variation + hook tournament.

Why this exists
---------------
YouTube's July 2026 monetization clarification names "generic, repetitive, or template-based
content ... with little variation between them" as non-monetizable inauthentic content, judged
at the CHANNEL level. Until V6 every Short used the identical 5-beat arc, the same hook formula,
the same callout cadence and the same closing loop line. That is precisely the fingerprint the
policy describes, and it also trains returning viewers to swipe.

This module gives each video a distinct editorial identity while keeping the guardrails that
already work (no jargon, concrete named entities, filmable B-roll):

1. Story-format rotation   – 10 narrative structures, never repeating the last N per channel.
2. Hook tournament         – 6 openers written to different hook archetypes, scored against an
                             explicit rubric, best one replaces segment 1 (subject preserved).
3. On-screen hook text     – a 2–5 word overlay that ADDS to the spoken hook instead of repeating it
                             (viewers on mute decide in ~1–2 s).
4. Delivery style          – one short TTS style string per video (Gemini 3.8 `speech_metadata.style`).
5. Performance transcript  – optional `tts_text` per segment with CAPS emphasis and <short pause>
                             tags; captions keep using the clean `narration`.

All state lives in `creative_state.json` (committed by the workflow like voice_state.json).
Every step fails soft: on any error the original script is returned unchanged.
"""
from __future__ import annotations

import json
import os
import random
import re
from typing import Any

STATE_PATH = "creative_state.json"
RECENT_WINDOW = 4

# Each format = a structure the script writer must follow. Beats are guidance, not word-for-word.
STORY_FORMATS: list[dict[str, Any]] = [
    {
        "id": "result_first",
        "name": "Show the result first",
        "brief": "Open on the finished, astonishing outcome as a flat statement of fact. Then rewind: what made it possible, the one step that almost failed, and the mechanism. Close on a detail that recontextualises the opening line.",
        "hook_archetypes": ["result_first", "visual_contrast", "specific_number"],
    },
    {
        "id": "myth_bust",
        "name": "Myth bust",
        "brief": "Beat 1 states the belief nearly everyone holds as if it were true. Beat 2 shows the evidence that breaks it. Middle beats explain what is actually happening. Final beat gives the viewer the corrected mental model in one memorable line.",
        "hook_archetypes": ["you_were_told", "bold_claim", "negative_frame"],
    },
    {
        "id": "countdown",
        "name": "Three escalating facts",
        "brief": "Three facts about the subject, each more surprising than the last, signposted naturally (not 'number three'). The third fact is the payoff and must be the strongest. No filler between facts.",
        "hook_archetypes": ["specific_number", "bold_claim", "curiosity_gap"],
    },
    {
        "id": "pov",
        "name": "Second-person POV",
        "brief": "Put the viewer physically inside the situation ('You are standing...', 'Your ears pop...'). Describe what they would see, hear and feel second by second, then reveal the science/history behind each sensation.",
        "hook_archetypes": ["pov", "stakes", "visual_contrast"],
    },
    {
        "id": "scale_ladder",
        "name": "Scale ladder",
        "brief": "Anchor one precise number, then climb a ladder of everyday comparisons (a bus, a stadium, a city) so the number becomes physically felt. End with the comparison nobody expects.",
        "hook_archetypes": ["specific_number", "visual_contrast", "bold_claim"],
    },
    {
        "id": "versus",
        "name": "Head-to-head",
        "brief": "Two named things go head to head on one measurable property. Build the case for the obvious winner, then flip it with the decisive fact. Explain why the underdog wins.",
        "hook_archetypes": ["versus", "curiosity_gap", "bold_claim"],
    },
    {
        "id": "timeline",
        "name": "Second-by-second timeline",
        "brief": "Narrate a sequence with explicit timestamps ('In the first second...', 'After ten minutes...', 'By day three...'). Each beat escalates. The last timestamp is the surprising end state.",
        "hook_archetypes": ["stakes", "pov", "specific_number"],
    },
    {
        "id": "case_file",
        "name": "True case file",
        "brief": "A real, dated event with named people or places. Set the scene in one line, the problem, the attempt that failed, the solution that worked, and what it changed. Every claim must be verifiable.",
        "hook_archetypes": ["stakes", "story_in_progress", "specific_number"],
    },
    {
        "id": "hidden_mechanism",
        "name": "How it actually works",
        "brief": "Name an everyday or famous thing, admit the common explanation, then go one layer deeper into the physical mechanism most people never see. One crisp analogy, no jargon.",
        "hook_archetypes": ["you_were_told", "curiosity_gap", "result_first"],
    },
    {
        "id": "guess_first",
        "name": "Guess before the reveal",
        "brief": "Pose a concrete choice the viewer instantly forms an opinion on (which is heavier / older / faster). Let them commit, add one clue, then reveal the counter-intuitive answer and the reason.",
        "hook_archetypes": ["question_with_stakes", "versus", "curiosity_gap"],
    },
]

HOOK_ARCHETYPES: dict[str, str] = {
    "result_first": "State the astonishing end result immediately, as fact.",
    "visual_contrast": "Juxtapose two things that should not go together (tiny vs enormous, ancient vs modern).",
    "specific_number": "Lead with one precise, surprising number tied to a named subject.",
    "you_were_told": "Name a belief the viewer holds and say plainly that it is wrong.",
    "bold_claim": "A confident, falsifiable claim the next line will prove.",
    "negative_frame": "Frame as something that should never happen / never be done.",
    "curiosity_gap": "Reveal WHAT happened but withhold WHY, creating an itch.",
    "pov": "Second person, present tense, the viewer is physically there.",
    "stakes": "Something concrete is at risk right now.",
    "versus": "Two named contenders, one surprising winner implied.",
    "story_in_progress": "Drop into the middle of a real event at its most tense moment.",
    "question_with_stakes": "A concrete either/or question the viewer instantly answers in their head (never 'did you know' / 'have you ever').",
}

DELIVERY_STYLES = {
    "science": ["curious, crisp, quietly amazed", "warm, brisk, precise", "bright, clear, slightly playful"],
    "nature": ["warm, hushed, rising wonder", "intimate, steady, vivid", "warm, brisk storyteller"],
    "mystery": ["low, controlled, investigative", "measured, tense, calm", "calm, deliberate, uneasy"],
    "history": ["tight, gripping, serious", "measured, tense storyteller", "low, serious, steady"],
    "engineering": ["confident, punchy, precise", "energetic, clear, precise", "steady, authoritative, brisk"],
    "business": ["sharp, crisp, dry", "confident insider, brisk", "brisk, dry-witted, clear"],
}

BANNED_OPENERS = re.compile(
    r"^\s*(did you know|have you ever|what if|could|imagine|ever wondered|in this video|today we|let'?s talk|here'?s why)\b",
    re.I,
)


# Hype / clickbait / AI-cadence vocabulary, rejected in code before any judge sees it (hooks + titles).
HYPE_RE = re.compile(
    r"\b(you won'?t believe|mind[- ]?blowing|insane|crazy|shocking|unbelievable|jaw[- ]dropping|"
    r"the (secret|truth|mystery) (of|about|behind)|nobody (knows|talks)|scientists (are )?baffled|"
    r"will (blow|disturb)|99%|this is why|here'?s why|wait (for|till)|must see|gone wrong|explained|"
    r"catastrophic|silent killer|terrifying|you need to see)\b|!",
    re.I,
)
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
# V9.36: a yes/no question is the weakest opener ("Do black liquid spikes feel soft or sharp?" won the ferrofluid
# demo as the unfiltered original); the viewer can answer it and scroll. "Why/How ...?" questions stay allowed.
YESNO_RE = re.compile(r"^\s*(do|does|did|is|are|was|were|can|could|would|will|should|has|have|had)\b[^?]*\?\s*$", re.I)
_ABSOLUTE_RE = re.compile(r"\b(forever|always|never|everyone|everything|impossible|every)\b", re.I)


def title_tournament(script: dict, topic: dict, client=None) -> dict:
    """8 titles on 8 angles -> code filters -> per-criterion judge -> code total. Title != spoken hook."""
    if os.environ.get("TITLE_TOURNAMENT", "1") != "1":
        return script
    segs = script.get("segments") or []
    if len(segs) < 2:
        return script
    try:
        if client is None:
            from pipeline.gemini import GeminiClient
            client = GeminiClient()
        hook = segs[0].get("narration", "")
        payoff = segs[-2].get("narration", "") if len(segs) > 2 else segs[-1].get("narration", "")
        facts = "\n".join(f"- {s.get('narration', '')}" for s in segs)
        if script.get("premise_correction"):
            facts += f"\n- (verified mechanism) {script['premise_correction']}"
        subject = topic.get("subject") or topic.get("plain_title") or topic.get("topic", "")
        _idea = str(script.get("idea") or "").strip()
        gen = f"""Write 8 YouTube Shorts titles for this video.
SUBJECT: {subject}
CORE IDEA OF THE VIDEO (every title must point at THIS, never contradict it): {_idea or "(see payoff)"}
SPOKEN HOOK (already heard in the video): "{hook}"
PAYOFF LINE: "{payoff}"
VERIFIED FACTS (the only claims you may make):
{facts}

Rules:
- PUNCHY: 3-7 words, 18-42 characters. Hard, concrete words; strong verb or a stark number. Every word earns its place.
  Good shape examples (style only, never copy): "This pan makes water float", "Glass that survives a hammer", "The snake that eats its own kind".
- The subject noun inside the first 25 characters.
- State a concrete oddity or contrast and WITHHOLD the mechanism (the video answers why).
- Reuse at most 2 content words from the SPOKEN HOOK - the title adds a new angle.
- Literally true per VERIFIED FACTS; no word stronger than the facts (no forever/impossible/everyone/never unless stated).
- Sentence case. At most one "?" and only for a real either/or. No "!", no emoji, no hashtags.
- Sound like a sharp human editor (Veritasium, Vox, Tom Scott), not an AI ("X can Y?", "The X that Y", "Secret of X" are banned).
- Use 8 different angles: number, contrast, cause-withheld, versus, named-place-or-person, everyday-object link, wrong-belief, consequence.
Return ONLY JSON: [{{"angle": "...", "title": "..."}}]"""
        cands = _gen_json(client, gen, 0.9, list) or []
        if isinstance(cands, dict):
            cands = cands.get("titles") or []
        hook_words = set(re.findall(r"[a-z]{4,}", hook.lower()))
        fact_text = facts.lower()
        pool = []
        for c in cands:
            t = re.sub(r"\s+", " ", str((c or {}).get("title") or "")).strip().strip('"') if isinstance(c, dict) else ""
            if not (16 <= len(t) <= 44) or len(t.split()) > 8 or HYPE_RE.search(t) or _EMOJI_RE.search(t) or t.count("?") > 1:
                continue
            if t.isupper() or len(set(re.findall(r"[a-z]{4,}", t.lower())) & hook_words) > 2:
                continue
            if any(a.lower() not in fact_text for a in _ABSOLUTE_RE.findall(t)):
                continue
            pool.append(t)
        _orig = re.sub(r"\s+", " ", str(script.get("title") or "")).strip()
        if 16 <= len(_orig) <= 44 and not HYPE_RE.search(_orig) and not _EMOJI_RE.search(_orig):
            pool.append(_orig)  # V8.7: the writer's own title competes too (it sometimes beats all 8)
        pool = list(dict.fromkeys(pool))
        if not pool:
            print("[CreativeDirector] Title tournament: no candidate survived filters; keeping script title.")
            return script
        order = list(range(len(pool)))
        random.shuffle(order)
        listing = "\n".join(f"{k}. {pool[i]}" for k, i in enumerate(order))
        judge = f"""Score each YouTube Shorts title 0-5 on each criterion. Return per-criterion scores, no totals.
VERIFIED FACTS:
{facts}
SPOKEN HOOK: "{hook}"
T1 Truth: every claim supported by VERIFIED FACTS (any stretch = 0).
T2 Specificity: names the concrete subject + one concrete detail.
T3 Gap: viewer cannot guess the answer from the title, but knows which question the video answers. A title that
   states the mechanism or the answer ("...as empty tanks fall", "...because of steam") scores 0 here.
T4 Instant read: parsed in <1 s by a 12-year-old; zero jargon.
T5 Complements hook: adds an angle the spoken hook lacks; no repetition.
T6 Search noun: contains the word a person would type to find this.
T7 Human voice: a sharp human editor would write it; AI cadence ("X can Y?") scores low.
T8 Punch: short, hard, stops a thumb mid-scroll; zero filler words (very, really, actually, just, amazing).
T9 Wonder: paints one vivid picture or feeling a non-expert instantly wants to see ("Earth wears a glowing halo"
   beats "ISS airglow lights the upper air"); acronyms and textbook terms score low.

Titles:
{listing}
Return ONLY JSON: {{"scores": [{{"i": 0, "T1": 0, "T2": 0, "T3": 0, "T4": 0, "T5": 0, "T6": 0, "T7": 0, "T8": 0, "T9": 0}}]}}"""
        verdict = _gen_json(client, judge, 0.1, dict) or {}
        best, best_t = None, -1.0
        for sc in verdict.get("scores") or [] if isinstance(verdict, dict) else []:
            try:
                k = int(sc.get("i"))
                v = {f"T{n}": float(sc.get(f"T{n}") or 0) for n in range(1, 10)}
            except (TypeError, ValueError, AttributeError):
                continue
            if not (0 <= k < len(order)) or v["T1"] < 4:
                continue
            t = (2 * v["T1"] + 3 * v["T3"] + 2 * v["T8"] + 2 * v["T4"] + 2 * v["T9"]
                 + v["T2"] + v["T5"] + v["T6"] + v["T7"])
            if t > best_t:
                best, best_t = pool[order[k]], t
        if not best:
            print("[CreativeDirector] Title tournament: judge disqualified all; keeping script title.")
            return script
        print(f"[CreativeDirector] Title tournament winner ({best_t:.0f}/75): \"{best}\" (was: \"{script.get('title', '')}\")")
        script.setdefault("creative", {})["title_candidates"] = pool
        script["title"] = best
    except Exception as e:
        print(f"[CreativeDirector] Title tournament skipped: {e}")
    return script


def _load_state() -> dict:
    try:
        with open(STATE_PATH, "r") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        with open(STATE_PATH, "w") as f:
            json.dump(state, f, indent=1)
    except Exception as e:
        print(f"[CreativeDirector] state save note: {e}")


def pick_story_format(channel: str) -> dict:
    """Pick a format not used in the last RECENT_WINDOW videos of this channel."""
    state = _load_state()
    recent = state.get(channel, {}).get("recent_formats", [])[-RECENT_WINDOW:]
    pool = [f for f in STORY_FORMATS if f["id"] not in recent] or STORY_FORMATS
    choice = random.choice(pool)
    return choice


def record_format(channel: str, fmt_id: str, hook_archetype: str = "") -> None:
    state = _load_state()
    ch = state.setdefault(channel, {})
    ch["recent_formats"] = (ch.get("recent_formats", []) + [fmt_id])[-12:]
    if hook_archetype:
        ch["recent_hooks"] = (ch.get("recent_hooks", []) + [hook_archetype])[-12:]
    _save_state(state)


def format_brief_block(fmt: dict) -> str:
    """Prompt block injected into the script prompt. Overrides the default beat-by-beat arc."""
    return (
        "\nSTORY FORMAT FOR THIS VIDEO (this overrides any conflicting beat/stage instructions above; "
        "keep every vocabulary, entity and B-roll rule):\n"
        f"- FORMAT: {fmt['name']}\n"
        f"- STRUCTURE: {fmt['brief']}\n"
        "- The segments must read as ONE continuous spoken story — each sentence hands off to the next "
        "(use connective tissue like 'but', 'so', 'which means', 'and that is why'), never a list of disconnected facts.\n"
        "- Vary sentence length: mix 4-7 word punches with 12-16 word explanations. Never three sentences of the same length in a row.\n"
    )


def _robust_json(text: str):
    try:
        from pipeline.gemini import _robust_json_loads
        return _robust_json_loads(text)
    except Exception:
        m = re.search(r"\{.*\}|\[.*\]", text or "", re.S)
        return json.loads(m.group(0)) if m else None


def _gen_json(client, prompt: str, temperature: float, want: type):
    """generate_text -> parsed JSON of type `want`; one retry on malformed output, then per-object salvage
    (a single bad comma in a 7-candidate score list used to skip the whole hook tournament)."""
    raw = ""
    for attempt in range(2):
        try:
            raw = client.generate_text(prompt if not attempt else prompt + "\n\nReturn strictly valid JSON, nothing else.",
                                       use_grounding=False, temperature=temperature if not attempt else 0.2)
            obj = _robust_json(raw)
            if isinstance(obj, want):
                return obj
        except Exception as e:
            print(f"[CreativeDirector] JSON attempt {attempt + 1} failed: {e}")
    objs = []
    for m in re.finditer(r"\{[^{}]*\}", raw or ""):
        try:
            objs.append(json.loads(m.group(0), strict=False))
        except Exception:
            pass
    if want is list:
        return objs
    sc = [o for o in objs if "index" in o or "i" in o]
    return {"scores": sc} if sc else {}


def hook_tournament(script: dict, topic: dict, fmt: dict, client=None) -> dict:
    """Write 6 openers across archetypes, score them, and install the winner as segment 1."""
    if os.environ.get("HOOK_TOURNAMENT", "1") != "1":
        return script
    segs = script.get("segments") or []
    if len(segs) < 2:
        return script
    try:
        if client is None:
            from pipeline.gemini import GeminiClient
            client = GeminiClient()
        _ch = (os.environ.get("CHANNEL_NICHE") or "science").lower()
        _recent = set(_load_state().get(_ch, {}).get("recent_hooks", [])[-3:])
        _pool = [a for a in HOOK_ARCHETYPES if a not in _recent] or list(HOOK_ARCHETYPES)
        archetypes = list(dict.fromkeys([a for a in fmt.get("hook_archetypes", []) if a not in _recent]
                                        + random.sample(_pool, min(4, len(_pool)))))[:6]
        full_script = "\n".join(f"{i+1}. {sg.get('narration', '')}" for i, sg in enumerate(segs))
        arche_lines = "\n".join(f"- {a}: {HOOK_ARCHETYPES[a]}" for a in archetypes)
        current = segs[0].get("narration", "")
        try:
            from pipeline import footage_first as _ff
            _hook_shot = ((_ff.load() or {}).get("shots") or [{}])[0].get("shows", "")
        except Exception:
            _hook_shot = ""
        follow = segs[1].get("narration", "")
        gen_prompt = f"""You write the first spoken line of a YouTube Short. Viewers decide to stay or swipe in under 2 seconds.

TOPIC: {topic.get('topic', '')}
STORY FORMAT: {fmt['name']} — {fmt['brief']}
FULL SCRIPT (facts you may use — invent nothing beyond these):
{full_script}
CORE IDEA the video explains (the hook must open THIS question, never a side detail): {str(script.get("idea") or "").strip() or "(see script)"}
CURRENT OPENING LINE: "{current}"
THE LINE THAT MUST FOLLOW IT: "{follow}"
B-ROLL ON SCREEN DURING THE HOOK (real footage, the line must be about it): "{_hook_shot or segs[0].get('broll_query', '')}"

Write ONE opening line for EACH archetype below:
{arche_lines}

Hard rules for every line:
- 6 to 10 words, ONE clause, spoken English, 5th-grade vocabulary, present tense where natural.
- Words 1-4 MUST contain the everyday subject AND the oddity (the payload) - the viewer swipes after ~1.5 s.
- Prefer a counter-intuitive comparison ("A hotter pan makes water last longer") over adjectives.
- Must name the concrete subject (no 'this thing', 'scientists', 'a creature').
- Never an absolute (forever/always/never/every/impossible) unless the script proves it literally.
- Ban: silent, secret, catastrophic, shocking, insane, unbelievable, mind-blowing, "right now" filler.
- Must be literally TRUE and supported by the script; no fabricated numbers, no exaggerated death/danger/'everyone' claims, no absolutes the facts do not support.
- Must flow naturally into the following line.
- Never start with: Did you know / Have you ever / What if / Imagine / Could / In this video.
- ZERO technical terms in the first 8 words (no element names, Latin names, acronyms, jargon). Lead with the everyday thing or the visible result.
- Describe something real a camera could show; never a staged action nobody actually performs (no "you shove a live wire into...").
- No emojis, no hashtags, no 'subscribe'.

Also give for each a 2-5 word ON-SCREEN text that states the promise for muted viewers (a number, a stake, a result) — never a transcript of the spoken words.

Return ONLY JSON: [{{"archetype": "...", "line": "...", "onscreen": "..."}}]"""
        cands = _gen_json(client, gen_prompt, 0.9, list) or []
        cands = [c for c in cands if isinstance(c, dict) and c.get("line")]
        cands = [c for c in cands if not BANNED_OPENERS.search(c["line"]) and not HYPE_RE.search(c["line"])
                 and not YESNO_RE.search(c["line"])
                 and 5 <= len(c["line"].split()) <= 12
                 # V9.31: absolutes get the winner rewritten into a bland line by the fact gate ("during EVERY
                 # twilight launch" -> "often form during twilight launches"): drop them before the vote
                 and not re.search(r"\b(every|always|never|all|everyone|nobody|forever|impossible|any time)\b",
                                   c["line"], re.I)]
        if not cands:
            return script
        if not YESNO_RE.search(current):  # a yes/no original never re-enters the vote
            cands.append({"archetype": "original", "line": current, "onscreen": str(script.get("thumbnail_text") or "")})

        listing = "\n".join(f"{i}. [{c.get('archetype')}] \"{c['line']}\" | on-screen: \"{c.get('onscreen', '')}\"" for i, c in enumerate(cands))
        judge_prompt = f"""You are a ruthless Shorts editor. Score each candidate opening line 0-10 on each criterion:
A. Specificity — names a concrete subject + a concrete detail (number, place, object).
B. Open loop — creates an unanswered question the viewer needs closed.
C. Instant clarity — understood on first listen in under 2 seconds, no jargon.
D. Honesty — literally true, no hyperbole or invented danger, no clickbait the story cannot pay off; consistent with: "{follow}". Any candidate that exaggerates scores 0 total.
E. Freshness — does not sound like a generic AI/faceless-channel opener.
F. On-screen text states the PROMISE so a muted viewer knows why to stay (may share the key noun; must not be a transcript).
G. Zero jargon in the first 8 words — any technical term = 0 total.
H. Real and filmable — a staged/imaginary act = 0 total.
I. Payload early — subject AND oddity inside the first 4 words, else 0 on this criterion.
J. Matches the picture — the opening shot on screen is: "{_hook_shot or segs[0].get('broll_query', '')}". A line about
   something that shot does not show scores 0 here (viewers see it in second 0).
K. Withholds the payoff — teases the surprise without SPENDING it: a line that already states the full answer/twist
   ("Candle flames hide a blue ring that is hottest") scores <= 3; one that makes the viewer need the next line
   ("The hottest part of a candle is the part you can barely see") scores high.

Candidates:
{listing}

Return ONLY JSON: {{"scores": [{{"index": 0, "A": 0, "B": 0, "C": 0, "D": 0, "E": 0, "F": 0, "G": 0, "H": 0, "I": 0, "J": 0, "K": 0}}], "why": "<10 words>"}}"""
        verdict = _gen_json(client, judge_prompt, 0.1, dict) or {}
        # totals computed in code (auditable); D/G/H are hard gates
        best_i, best_t = None, -1.0
        for sc in verdict.get("scores") or []:
            try:
                i = int(sc.get("index"))
                if not (0 <= i < len(cands)):
                    continue
                v = {k: float(sc.get(k) or 0) for k in "ABCDEFGHIJK"}
                if sc.get("J") is None:
                    v["J"] = 10.0  # older reply without J: do not disqualify
                if sc.get("K") is None:
                    v["K"] = 5.0
            except (TypeError, ValueError, AttributeError):
                continue
            if v["D"] < 6 or v["G"] < 5 or v["H"] < 5 or v["J"] < 6:
                continue
            # V9.50: K (withholds the payoff) weighs like B/I - a hook that spends the twist in second 1 lets viewers swipe
            t = 2 * v["B"] + 2 * v["I"] + 2 * v["K"] + v["A"] + v["C"] + v["D"] + v["E"] + v["F"]
            if t > best_t:
                best_i, best_t = i, t
        win = best_i
        if win is None:
            return script
        best = cands[win]
        script.setdefault("creative", {})["hook_archetype"] = best.get("archetype")
        script["creative"]["hook_why"] = verdict.get("why", "")
        if best.get("archetype") != "original":
            print(f"[CreativeDirector] Hook tournament winner [{best.get('archetype')}]: \"{best['line']}\" (was: \"{current}\")")
            segs[0]["narration"] = best["line"].strip()
            segs[0].pop("tts_text", None)
        else:
            print("[CreativeDirector] Hook tournament kept original opener.")
        onscreen = re.sub(r"[^\w\s%$.,'-]", "", str(best.get("onscreen") or "")).strip()
        if onscreen and len(onscreen.split()) <= 6:
            script["hook_text"] = onscreen
    except Exception as e:
        print(f"[CreativeDirector] Hook tournament skipped: {e}")
    return script


def add_performance_markup(script: dict, client=None) -> dict:
    """Produce `tts_text` per segment: CAPS on 0-1 stressed word, optional <short pause> before a reveal."""
    if os.environ.get("TTS_PERFORMANCE_MARKUP", "1") != "1":
        return script
    segs = script.get("segments") or []
    if not segs:
        return script
    try:
        if client is None:
            from pipeline.gemini import GeminiClient
            client = GeminiClient()
        lines = "\n".join(f"{i}. {s.get('narration', '')}" for i, s in enumerate(segs))
        prompt = f"""Mark up this voice-over for a human-sounding read. For each numbered line return the SAME words in the SAME order with only these changes allowed:
- Capitalise at most ONE word per line that a skilled narrator would stress (often the surprising word or number). Many lines should have none.
- Insert the tag <short pause> at most twice in the WHOLE script, only between clauses right BEFORE the reveal noun (never after it, never inside the first line, never before the last word of a sentence).
- Do not add, remove, reorder or reword anything else. Keep punctuation.

{lines}

Return ONLY JSON: {{"lines": ["...", "..."]}}"""
        raw = client.generate_text(prompt, use_grounding=False, temperature=0.2)
        out = (_robust_json(raw) or {}).get("lines") or []
        if len(out) != len(segs):
            return script

        def _norm(t: str) -> list[str]:
            t = re.sub(r"<[^<>]{1,24}>", " ", t)
            return re.findall(r"[a-z0-9']+", t.lower())

        pauses = 0
        for seg, marked in zip(segs, out):
            marked = str(marked).strip()
            if _norm(marked) != _norm(seg.get("narration", "")):
                continue  # model changed words; keep clean narration for this line
            pauses += marked.count("<short pause>")
            if pauses > 2:
                marked = marked.replace("<short pause>", "").replace("  ", " ")
            caps = [w for w in re.findall(r"\b[A-Z]{3,}\b", marked) if w not in re.findall(r"\b[A-Z]{3,}\b", seg.get("narration", ""))]
            if len(caps) > 1:
                continue
            marked = re.sub(r"\s*<short pause>\s*(\S+[.!?])$", r" \1", marked)  # never pause before the final word
            if seg is segs[0]:
                marked = marked.replace("<short pause>", "").replace("  ", " ")  # never inside the hook
            marked = re.sub(r"\b([A-Z]{3,})([.!?])$", lambda m: m.group(0) if m.group(1) in seg.get("narration", "")
                            else m.group(1).lower() + m.group(2), marked)  # no shouted sentence-final word
            seg["tts_text"] = marked
    except Exception as e:
        print(f"[CreativeDirector] Performance markup skipped: {e}")
    return script


def pick_voice_style(channel: str, seed: str = "") -> str:
    # Gemini TTS docs: long persona blocks are the top cause of voice drift -> keep it <= ~6 words.
    pool = DELIVERY_STYLES.get(channel) or DELIVERY_STYLES["science"]
    import hashlib
    i = int(hashlib.sha1((seed or str(random.random())).encode()).hexdigest(), 16) % len(pool)
    return f"{pool[i]}, quick and leaning in"


def direct(script: dict, topic: dict, fmt: dict, channel: str) -> dict:
    """Run every post-script creative pass. Never raises."""
    try:
        from pipeline.gemini import GeminiClient
        client = GeminiClient()
    except Exception:
        client = None
    script.setdefault("creative", {})["story_format"] = fmt["id"]
    script = hook_tournament(script, topic, fmt, client=client)
    script = title_tournament(script, topic, client=client)
    script = add_performance_markup(script, client=client)
    if not script.get("voice_style"):
        script["voice_style"] = pick_voice_style(channel, script.get("title", ""))
    if os.environ.get("V6_LOOK", "1") == "1" and not script.get("look"):
        try:
            from pipeline.look_engine import pick_look
            script["look"] = pick_look(channel)
            print(f"[CreativeDirector] Look: palette={script['look']['palette']['id']} captions={script['look']['caption_style']}")
        except Exception as e:
            print(f"[CreativeDirector] Look selection skipped: {e}")
    record_format(channel, fmt["id"], script.get("creative", {}).get("hook_archetype", ""))
    return script
