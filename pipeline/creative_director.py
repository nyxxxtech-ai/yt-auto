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
    "science": ["curious, quick, quietly amazed documentary narrator", "crisp explainer, warm and brisk", "bright, precise, slightly playful science host"],
    "nature": ["warm, hushed wildlife narrator with rising wonder", "intimate nature documentary voice, steady pace", "vivid storyteller, brisk and warm"],
    "mystery": ["low, controlled investigative narrator", "tense true-crime storyteller, measured pace", "calm, unsettling, deliberate narrator"],
    "history": ["gripping war-history narrator, tight pace", "measured historian telling a tense story", "low, serious documentary narrator"],
    "engineering": ["confident engineering explainer, punchy", "energetic, precise mega-build narrator", "steady authoritative documentary voice"],
    "business": ["sharp business journalist, crisp headlines", "confident insider explaining a hidden system", "brisk, dry-witted finance storyteller"],
}

BANNED_OPENERS = re.compile(
    r"^\s*(did you know|have you ever|what if|could|imagine|ever wondered|in this video|today we|let'?s talk|here'?s why)\b",
    re.I,
)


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
        follow = segs[1].get("narration", "")
        gen_prompt = f"""You write the first spoken line of a YouTube Short. Viewers decide to stay or swipe in under 2 seconds.

TOPIC: {topic.get('topic', '')}
STORY FORMAT: {fmt['name']} — {fmt['brief']}
FULL SCRIPT (facts you may use — invent nothing beyond these):
{full_script}
CURRENT OPENING LINE: "{current}"
THE LINE THAT MUST FOLLOW IT: "{follow}"
B-ROLL ON SCREEN DURING THE HOOK: "{segs[0].get('broll_query', '')}"

Write ONE opening line for EACH archetype below:
{arche_lines}

Hard rules for every line:
- 6 to 13 words, spoken English, 8th-grade vocabulary, present tense where natural.
- Must name the concrete subject (no 'this thing', 'scientists', 'a creature').
- Must be literally TRUE and supported by the script; no fabricated numbers, no exaggerated death/danger/'everyone' claims, no absolutes the facts do not support.
- Must flow naturally into the following line.
- Never start with: Did you know / Have you ever / What if / Imagine / Could / In this video.
- ZERO technical terms in the first 8 words (no element names, Latin names, acronyms, jargon). Lead with the everyday thing or the visible result.
- Describe something real a camera could show; never a staged action nobody actually performs (no "you shove a live wire into...").
- No emojis, no hashtags, no 'subscribe'.

Also give for each a 2-5 word ON-SCREEN text that states the promise for muted viewers (a number, a stake, a result) — never a transcript of the spoken words.

Return ONLY JSON: [{{"archetype": "...", "line": "...", "onscreen": "..."}}]"""
        raw = client.generate_text(gen_prompt, use_grounding=False, temperature=0.9)
        cands = _robust_json(raw) or []
        cands = [c for c in cands if isinstance(c, dict) and c.get("line")]
        cands = [c for c in cands if not BANNED_OPENERS.search(c["line"]) and 5 <= len(c["line"].split()) <= 15]
        if not cands:
            return script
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

Candidates:
{listing}

Return ONLY JSON: {{"scores": [{{"index": 0, "total": 0}}], "winner": <index>, "why": "<10 words>"}}"""
        jraw = client.generate_text(judge_prompt, use_grounding=False, temperature=0.1)
        verdict = _robust_json(jraw) or {}
        win = verdict.get("winner")
        if not isinstance(win, int) or not (0 <= win < len(cands)):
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
- Insert the tag <short pause> at most twice in the WHOLE script, only between clauses right before the single biggest reveal (never inside the first line, never before the last word of a sentence).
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
            seg["tts_text"] = marked
    except Exception as e:
        print(f"[CreativeDirector] Performance markup skipped: {e}")
    return script


def pick_voice_style(channel: str) -> str:
    pool = DELIVERY_STYLES.get(channel) or DELIVERY_STYLES["science"]
    return f"{random.choice(pool)}, brisk Shorts pace"


def direct(script: dict, topic: dict, fmt: dict, channel: str) -> dict:
    """Run every post-script creative pass. Never raises."""
    try:
        from pipeline.gemini import GeminiClient
        client = GeminiClient()
    except Exception:
        client = None
    script.setdefault("creative", {})["story_format"] = fmt["id"]
    script = hook_tournament(script, topic, fmt, client=client)
    script = add_performance_markup(script, client=client)
    if not script.get("voice_style"):
        script["voice_style"] = pick_voice_style(channel)
    if os.environ.get("V6_LOOK", "1") == "1" and not script.get("look"):
        try:
            from pipeline.look_engine import pick_look
            script["look"] = pick_look(channel)
            print(f"[CreativeDirector] Look: palette={script['look']['palette']['id']} captions={script['look']['caption_style']}")
        except Exception as e:
            print(f"[CreativeDirector] Look selection skipped: {e}")
    record_format(channel, fmt["id"], script.get("creative", {}).get("hook_archetype", ""))
    return script
