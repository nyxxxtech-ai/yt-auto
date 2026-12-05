"""V8 footage-first storyboard: find the real footage BEFORE writing a word, then write the script FOR it.

Why: script-first pipelines write lines about invisible mechanisms ("molecules lock", "stress waves compress"),
then hunt stock for each line independently -> 5 unrelated clips from 5 sources that never show what is said.
Top documentary Shorts work the other way round: real footage of the event, narration about what is on screen.

Flow (one Gemini vision call, replaces the per-line moment map):
  scout(topic)  -> search open-licence long-form sources (YouTube CC via WARP, Wikimedia Commons, Internet
                   Archive), download <= 4, keyframes -> local CLIP keeps the on-subject ones -> contact sheets
                -> vision STORYBOARD: an ordered 4-6 shot visual story (hook, setup, process, payoff, button),
                   continuity preferred (same source, chronological), <= 3 shots per source (reused-content policy)
                -> local quality check of every chosen shot -> output/footage_plan.json, or None = NOT FEASIBLE
  prompt_block()-> fixed visual sequence injected into the phase-2 script prompt (line i is spoken over shot i)
  commit(script)-> writes the yt_moments plan (segment i -> shot i) + shot_plan.json so phase 4 cuts exactly
                   those shots; stock / holds only for a shot that later fails inspection.
Everything fails soft: no plan -> the classic script-first path.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time

PATH = "output/footage_plan.json"
MIN_SHOTS = int(os.environ.get("FOOTAGE_MIN_SHOTS", "4"))
_GENERIC_STEMS = {"liquid", "fluid", "water", "light", "metal", "gas", "smoke", "fire", "rock", "stone", "black", "white",
                  "red", "blue", "green", "close", "macro", "experiment", "science", "nature", "animal", "magnet",
                  "magnetic", "slow", "motion", "time", "lapse", "video", "footage", "abstract", "pattern", "texture",
                  "flow", "wave", "cloud", "sky", "ice", "oil", "paint", "ink", "drop", "bubble", "glow"}
MIN_SCORE = int(os.environ.get("FOOTAGE_MIN_SCORE", "72"))
TOPIC_MATCH_MIN = int(os.environ.get("FOOTAGE_TOPIC_MATCH_MIN", "70"))
MONTAGE_CUTS = int(os.environ.get("FOOTAGE_MONTAGE_CUTS", "3"))
SAME_SHOT_GAP_S = float(os.environ.get("FOOTAGE_SAME_SHOT_GAP_S", "20"))
MIN_GAP_S = float(os.environ.get("FOOTAGE_MIN_GAP_S", "7"))
MAX_PER_SOURCE = int(os.environ.get("FOOTAGE_MAX_PER_SOURCE", "2"))  # V9.9: 3rd shot of one source = promotion only


def load() -> dict | None:
    try:
        p = json.load(open(PATH))
        return p if p.get("shots") else None
    except Exception:
        return None


def _subject(topic: dict) -> str:
    s = str(topic.get("subject") or "").strip()
    if s:
        return s
    t = str(topic.get("plain_title") or topic.get("topic") or "")
    t = re.sub(r"^(why|how|what|the|a|an)\s+", "", t.strip(), flags=re.I)
    return " ".join(re.findall(r"[A-Za-z][\w'-]*", t)[:3])


def _gather(topic: dict, subject: str, t0: float, exclude: set | None = None) -> list[dict]:
    """exclude (V10.14): source ids never to return again (the judge-repair re-hunt passes every source the video
    already used or the judge rejected)."""
    from pipeline import yt_moments as ym
    exclude = set(exclude or ())
    topic_txt = str(topic.get("topic") or "")
    subj_st = ym._stems(subject)
    # V10.25: when subject words are all generic ('water droplets'), anchor searches with distinctive topic nouns
    _topic_spec = [w for w in re.findall(r"[A-Za-z]{5,}", f"{topic.get('plain_title', '')} {topic_txt}")
                   if (ym._stems(w) - _GENERIC_STEMS - subj_st)]
    _spec_queries = [f"{w} {subject}".strip() for w in list(dict.fromkeys(_topic_spec))[:2]]
    queries = [q for q in dict.fromkeys(_spec_queries + [subject, f"{subject} slow motion", f"{subject} experiment",
                                                        f"{subject} close up"] + list(topic.get("verified_shots") or [])[:2]) if q.strip()]
    found: dict[str, dict] = {}
    yt_ok = ym._proxy_alive() and not ym.yt_blocked()
    if yt_ok:
        for q in queries[:5]:
            if time.monotonic() - t0 > 200:
                break
            for r in ym._search(q):
                if r["id"] not in exclude:
                    found.setdefault(r["id"], r)
    # named places/things in the topic (Yellowstone, Giant Geyser, Transrapid): footage of a DIFFERENT named
    # place (Iceland geysers for a Yellowstone story) is factually wrong even when it looks right
    # V10.16: Latin names in brackets/italics ("(*Phidippus audax*)") are not places: with them the rule kept 1 of 14
    # jumping-spider videos (12-03). And a named-only filter needs >= 3 results that name it; below that, naming
    # it only ranks higher (+25) instead of throwing the rest away.
    _txt_np = re.sub(r"\([^)]*\)|\*[^*]+\*", " ", topic_txt)
    _proper = {w.lower() for w in re.findall(r"\b[A-Z][a-z]{3,}\b", _txt_np)
               if w.lower() not in {"why", "how", "what", "when", "this", "that", "the", "these", "after", "before"}}
    _names_it = lambda x: bool(_proper & {w.lower() for w in re.findall(r"[A-Za-z]{4,}", x["title"])})
    _n_named = sum(1 for x in found.values() if _names_it(x)) if _proper else 0
    _spec_st = ym._stems(" ".join(_topic_spec[:4])) if subj_st <= _GENERIC_STEMS else set()
    ranked = []
    _non_space_astro = os.environ.get("CHANNEL_NICHE", "").lower() in ("nature", "biology", "wildlife", "history", "engineering", "business")
    _ASTRO_HOMONYM_RE = re.compile(r"\b(nebula|astrobin|astronomy picture|constellation|deep sky|telescope photo)\b", re.I)
    for r in found.values():
        tst = ym._stems(r["title"])
        if _proper and _n_named >= int(os.environ.get("NAMED_FILTER_MIN", "3")) and not _names_it(r):
            continue  # enough results name the topic's place/thing: drop the ones that don't
        if not (subj_st & tst) or ym._BAN.search(r["title"]) or ym._STOCK.search(r["title"]) or not (15 <= r["duration"] <= 1500):
            continue
        if _non_space_astro and _ASTRO_HOMONYM_RE.search(r["title"]):
            continue
        sc = 30 * min(len(subj_st & tst), 3) + 35 * min(len(_spec_st & tst), 2) + 25 * min(len(_proper & {w.lower() for w in re.findall(r"[A-Za-z]{4,}", r["title"])}), 2) + (25 if 25 <= r["duration"] <= 420 else (10 if r["duration"] <= 720 else 0)) + \
            (10 if re.search(r"slow ?mo|experiment|close|macro|test|footage|timelapse|time-lapse", r["title"], re.I) else 0)
        ranked.append((sc, r))
    ranked.sort(key=lambda x: -x[0])
    print(f"[Footage] {len(found)} CC results, {len(ranked)} on-subject: " + "; ".join(r["title"][:40] for _, r in ranked[:4]))
    topic["_yt_on_subject"] = len(ranked) if yt_ok else None
    if not yt_ok:  # V10.4: a verdict without the YouTube tier says nothing about the topic (ledger: 6 h, not 30 days)
        topic["_infra"] = True
    # V10.1: look before downloading. Title-only picks downloaded 'Aurora Linux' and a music video for an aurora
    # topic, and 27 sub-720p videos (wasted 480p copies). Probe the top 12 by title on their free thumbnails, then
    # download the 3 that LOOK most like the subject (HD first). Zero Gemini calls.
    _top = [r for _, r in ranked[:12]]
    if _top and os.environ.get("YT_THUMB_PROBE", "1") == "1":
        _tt = time.monotonic()
        ym.thumb_probe(_top, [subject, f"{subject} close up", str(topic.get("plain_title") or topic_txt)[:70]],
                       confusers=head_confusers(subject))
        _tsc = {r["id"]: sc for sc, r in ranked}
        # V10.10: a title that names the WHOLE subject outranks any visual score. MobileCLIP does not know rare
        # concepts: on 12-03 the 3 real 'Snow Roller' videos scored vis 0.00-0.33 while cars driving on snow scored
        # 1.00 -> the cars were downloaded and the real footage was never looked at.
        _full = {r["id"] for r in _top if subject_hit(subject, r["title"])}
        if any(r["id"] in _full or (r.get("_vis") or 0) > 0 for r in _top):
            _top = [r for r in _top if r["id"] in _full or r.get("_vis") is None or r["_vis"] > 0]
        _top.sort(key=lambda r: (-(r["id"] in _full),
                                 -((r["_vis"] if r.get("_vis") is not None else 0.4) + 0.5 * r.get("_vmargin", 0.0)
                                   - (0.4 if r.get("_hd") is False else 0.0) + _tsc.get(r["id"], 0) / 400.0)))
        print(f"[Footage] thumbnail probe ({time.monotonic() - _tt:.0f}s): " + "; ".join(
            f"{'*' if r['id'] in _full else ''}{r['title'][:28]} vis={r.get('_vis') if r.get('_vis') is None else round(r['_vis'], 2)}"
            f"{'' if r.get('_hd') is not False else ' sub-HD'}" for r in _top[:5]))
        ranked = [(_tsc.get(r["id"], 0), r) for r in _top]
    vids: list[dict] = []
    _max_yt_dl = int(os.environ.get("FOOTAGE_MAX_YT_DL", "2"))
    for _, r in ranked[:6]:
        if len(vids) >= _max_yt_dl or time.monotonic() - t0 > 300 or ym.yt_blocked():
            break
        m = ym._download_analysis(r["id"]) if os.environ.get("FOOTAGE_LAZY_HIRES", "1") == "1" else ym._download(r["id"])
        if m:
            m.setdefault("source", "YouTube")
            vids.append(m)
    if len(vids) < 4:  # open-licence archives fill the rest (and fully replace YouTube when blocked)
        try:
            from pipeline import open_sources as osrc
            lad = osrc.query_ladder(subject, [])
            alt = osrc.search_all(subject, queries[:2], niche=os.environ.get("CHANNEL_NICHE", ""), ladder=lad)
            alt += ym._archive_videos(subject, 3)
            names = set(subj_st)
            for x in lad["terms"].get("aliases", [])[:4]:
                names |= ym._stems(x)
            # V9.36: generic alias words ("liquid", "fluid", "light") let stand-ins in: "a close up of a red liquid"
            # and "mesmerizing fluid dynamics experiment" became ferrofluid shots. Match on specific words only.
            _spec = {x for x in names if x not in _GENERIC_STEMS} or names
            _shot_qs = list(dict.fromkeys(list(topic.get("verified_shots") or []) + list(queries or [])))
            _shot_stems = ym._stems(" ".join(_shot_qs))
            _alt_clean = [c for c in alt if not ym._BAN.search(c["title"]) and not ym._STOCK.search(c["title"])]
            _stem_hits = [c for c in _alt_clean if
                          (_spec & ym._stems(f"{c['title']} {' '.join(map(str, c.get('tags') or []))}"))
                          or (c.get("source") == "Wikimedia Commons" and lad["commons_cats"])]
            _web_rescue = [c for c in _alt_clean if c not in _stem_hits and
                           ((_shot_stems & ym._stems(f"{c['title']} {' '.join(map(str, c.get('tags') or []))}"))
                            or c.get("source") in ("Pexels", "Pixabay", "Coverr", "NASA", "DVIDS", "Europeana"))]
            _hconf = head_confusers(subject)
            if _web_rescue:
                _res_pos = [subject] + [s for s in _shot_qs if s][:3]
                _web_rescue = osrc.prescreen(_web_rescue[:20], _res_pos, _hconf, keep=10)
            alt = _stem_hits + [c for c in _web_rescue if c not in _stem_hits]
            if _web_rescue:
                print(f"[Gather] semantic web rescue retained {len(_web_rescue)}/{len(_alt_clean) - len(_stem_hits)} "
                      f"diverse open/stock clip(s) (stem_hits={len(_stem_hits)})")
            print(f"[Footage] open-licence candidates: {len(alt)} ({', '.join(sorted({c.get('source', '?') for c in alt}))})")
            # V9.32 thin-footage fail-fast (12-02: Kaye effect 1 on-subject CC video, Saffman-Taylor 0 -> 3-11 min
            # each before the storyboard said no). Only when YouTube search actually ran.
            _yon = topic.get("_yt_on_subject")
            if _yon is not None and _yon < int(os.environ.get("THIN_YT_MIN", "3")) and \
                    len(alt) < int(os.environ.get("THIN_OPEN_MIN", "8")):
                print(f"[Footage] NOT FEASIBLE (thin footage): {_yon} on-subject CC videos, {len(alt)} open-licence "
                      f"candidates for '{subject}'. Rejecting before any download.")
                topic["_infeasible_why"] = f"thin footage ({_yon} CC videos, {len(alt)} open)"
                for v in vids:
                    v["_thin"] = True
                return []
            for c in osrc.prescreen(alt, [subject, f"{subject} close up"] + _shot_qs[:2], _hconf, keep=8):
                # short single-shot stock clips (Pexels/Pixabay/Coverr) are cheap to index: up to 2 beyond the usual 4
                _stock = c.get("source") in ("Pexels", "Pixabay", "Coverr")
                if time.monotonic() - t0 > 540 or len(vids) >= 6:
                    break
                if len(vids) >= 4 and not _stock:
                    continue
                if c.get("id") in exclude:
                    continue
                m = ym._download_direct(c)
                if m and m.get("id") not in exclude:
                    vids.append(m)
        except Exception as e:
            print(f"[Footage] open-source fan-out failed: {e}")
    seen_ids: set = set()
    vids = [v for v in vids if not (v.get("id") in seen_ids or seen_ids.add(v.get("id")))]
    return vids


def _norm_tile(tile, index: dict) -> str:
    """'v1-s3', 'V1-S03 ', 'V1 S03', 'V4-7' -> the index key. Gemini drifts on zero-padding/case."""
    t = str(tile or "").strip().upper()
    if t in index:
        return t
    m = re.match(r"V\s*(\d+)\s*[-_ ]?\s*(S)?\s*(\d+)", t)
    if not m:
        return t
    for cand in (f"V{int(m.group(1))}-S{int(m.group(3)):02d}", f"V{int(m.group(1))}-{int(m.group(3)):02d}"):
        if cand in index and (bool(m.group(2)) == ("-S" in cand) or f"V{int(m.group(1))}-S01" not in index):
            return cand
    return t


def _replan_block(fixed: list[dict], need: int) -> str:
    """V10 closed-loop storyboard: the shots that already survived every check are fixed; the model only fills the
    missing beats from the tiles that are still eligible (failed picks and tainted sources were removed)."""
    per: dict = {}
    for x in fixed:
        per[x.get("vlab", "?")] = per.get(x.get("vlab", "?"), 0) + 1
    lines = "\n".join(f"  {i + 1}. [{x.get('vlab', '?')} @ {float(x.get('t', 0)):.0f}s] {x.get('shows', '')[:110]}"
                      for i, x in enumerate(fixed))
    return ("RE-PLAN (second pass): these shots are ALREADY CHOSEN and verified on the real video, in story order. "
            "They are not on the sheets; never return them:\n" + lines + "\n"
            "Earlier picks failed real checks (watermark/text in the viewer's frame, too soft once seen at full "
            "resolution, too close to another shot, or the source could not be fetched) and were removed. Choose "
            f"exactly {need} MORE shot(s) from the tiles shown that complete THIS story: fill the missing beats "
            "(setup / the phenomenon happening / payoff / callback), never a look-alike of a chosen shot. Counting the "
            f"chosen shots ({', '.join(f'{k}: {v}' for k, v in sorted(per.items()))}), still at most {MAX_PER_SOURCE} "
            "per video, and at least 7 s away from a chosen shot of the same video. The hook is already chosen: "
            "your shots go into the middle of the story, so the 'shot 1 = hook' rule below does not apply. ALWAYS "
            "return your best shots from these tiles (never an empty list, ignore the 'feasible' rule below): give "
            "honest scores - weak tiles are filtered by their score, and an empty answer throws the whole topic away.\n")


def _repair_block(kept: list[str], targets: list[dict]) -> str:
    """V10.14 judge repair: fill exactly the rejected lines with NEW footage (these sheets hold only new videos)."""
    slots = "\n".join(f"  SLOT {chr(65 + k)}: narration \"{t['line'][:160]}\" | must literally show: "
                       f"{t['shows'][:120] or 'what the narration says'} | previous clip rejected because: "
                       f"{t['why'][:160] or 'did not show it'}" for k, t in enumerate(targets))
    keep = "; ".join(x[:70] for x in kept if x)[:600]
    return ("JUDGE REPAIR: a strict reviewer rejected the clips under the narration lines below. These sheets hold "
            "only NEW videos. For EACH slot choose ONE shot that literally shows that line (the same real subject, "
            "not a look-alike stand-in), and return the shots in slot order with \"slot\": \"A\", \"B\", ... "
            "Put extra candidates in spares with their slot letter. Shots already in the video (never pick a "
            f"look-alike of them): {keep or 'n/a'}.\n" + slots + "\n"
            "ALWAYS return one shot per slot when any tile fits (honest scores; weak ones are filtered); the "
            "'shot 1 = hook' and 'feasible' rules below do not apply.\n")


def _storyboard(sheets: list[bytes], topic: dict, subject: str, n: int, titles: list[str] | None = None,
                shot_mode: bool = False, fixed: list[dict] | None = None, targets: list[dict] | None = None) -> dict:
    from pipeline.config import GEMINI_API_BASE, GEMINI_FLASH
    from pipeline.gemini import _post_with_rotation, VISION_MODELS
    tiles_desc = (
        "The images are contact sheets of REAL SHOTS from open-licence videos. Each tile is ONE continuous shot "
        "(no cut inside it) shown as a filmstrip of up to 3 frames: start, middle, end. Its yellow label gives "
        "the shot id and usable length, e.g. 'V2-S07  6.4s' (video 2, shot 7, 6.4 seconds). Read the strip to see "
        "motion, whether the subject stays in frame, and whether text or a presenter appears. A strip with a caption, "
        "subtitle, channel logo or watermark in ANY frame is unusable. Prefer shots >= 4 s; "
        "the hook shot may be 3 s if it is the most striking moment. (A sheet of single frames labelled like "
        "'V4-07' is an older keyframe grid: each tile is one moment, not a whole shot.)\n"
        if shot_mode else
        "The images are contact sheets of keyframes from real open-licence videos. Each tile has a yellow label "
        "like V2-07 (video 2, tile 7); tiles of one video are in time order.\n")
    prompt = (
        f"You are the editor of a premium documentary YouTube Short (vertical, ~25 s).\n"
        f"TOPIC: {topic.get('topic', '')}\nSUBJECT: {subject}\n\n"
        + tiles_desc
        + "SOURCE VIDEOS:\n" + "\n".join(f"  V{k + 1}: {t}" for k, t in enumerate(titles or [])) + "\n"
        "Prefer SHARP sources: 1080p or better, steady, professionally shot. Use 720p or soft phone footage only "
        "when no sharp source shows that moment (it looks blurry in a vertical Short).\n"
        "Every shot must be footage of the SAME named subject/place as the topic. If a source video is of a different "
        "named place or thing (e.g. Iceland geysers for a Yellowstone topic), do not use it, however similar it looks.\n"
        + (_repair_block([str(x.get("shows") or "") for x in fixed or []], targets) if targets else
           _replan_block(fixed, n) if fixed else "")
        + f"Build the VISUAL STORY first: choose an ordered sequence of {n} shots "
        + (f"(exactly {n}: they join the chosen shots above) " if (fixed or targets) else
           f"(exactly {n} whenever the tiles allow; minimum {MIN_SHOTS}) ") + "that SHOWS the topic "
        "happening, so a narrator can describe what is on screen line by line:\n"
        "  shot 1 = the single most striking real moment (the hook: impact, motion, reaction, close-up of the subject)\n"
        "  then setup/context -> the process happening -> the result/payoff -> a final striking callback shot.\n"
        "Continuity matters more than variety: prefer tiles from the SAME video in time order, so cuts flow, but two "
        "shots from one video must be at least 7 s apart and look clearly different (new angle or stage); "
        "never two look-alike shots (same sky/horizon/framing) anywhere in the sequence - an editor rejects them as "
        "duplicates; vary wide / close / detail / brightness; "
        f"use at most {MAX_PER_SOURCE} tiles from any one video and as many DIFFERENT videos as possible (a viewer notices the same clip coming back).\n"
        "NEVER choose: a person talking to camera/presenters/lecturers, title cards, slides, diagrams, screen "
        "recordings, CGI/animation, frames dominated by text/logos/subtitles, black/blurry frames, intros/outros.\n"
        "For a named historical place or event, a shot is on-subject only if it clearly shows THAT place (its ruins, "
        "monument, landscape feature or artefact). Generic scenery that could be anywhere - a mountain road, cars or "
        "traffic, a highway, modern tourists - is NOT footage of it (judge 12-03: a black SUV on a mountain road for "
        "Thermopylae = mismatch + slop); score such tiles <= 40.\n"
        "score = how strong and clearly-on-subject that shot is as real footage (0-100).\n"
        "shows = what the camera LITERALLY shows (<= 18 words, concrete, no interpretation).\n"
        "process = true ONLY if this shot shows the topic's phenomenon HAPPENING (the plasma glowing, the spike forming, "
        "the splash), false if it only shows the subject at rest, a prop, a setting or an ingredient (grapes in a "
        "vineyard for a microwave-plasma topic = false). The subject merely moving is NOT the phenomenon unless the topic "
        "IS that movement: an octopus crawling or resting is process=false for a colour-change topic; only the skin "
        "visibly changing colour or pattern is true. If the topic is about a place, building, structure, artefact or a "
        "past event at a place that still exists (a fortress, a wall, a ship, a coin), the subject itself clearly on "
        "screen IS process=true. At most ONE process=false shot, never shot 1.\n"
        "subject_x / subject_y = centre of the main subject in the tile (0..1).\n"
        "Judge topic_match on the PHENOMENON, not on incidental props: thermite melting through a pot DOES show a "
        "'thermite melts steel' topic even if the topic text names a different object; it must still be the same real "
        "process happening on screen. "
        "Prefer shots of the topic's EXACT event (e.g. for 'metal dropped into water': metal entering water, the splash, "
        "the steam) over loosely related ones (metal near a vegetable, a pot boiling).\n"
        "story = one sentence: what this footage, in this order, actually shows (the TRUE phenomenon on screen).\n"
        "topic_match = 0-100: how literally the chosen shots show the TOPIC's specific event as stated (100 = the exact "
        "event is clearly visible in at least 2 shots; 40 = related subject but a different event). Generic footage "
        "of the subject is NOT the phenomenon: ordinary rocket launches for a 'glowing twilight jellyfish plume' topic "
        "score <= 40 (then fill angle with what the launches DO show).\n"
        "feasible = false ONLY if fewer than "
        f"{MIN_SHOTS} strong, clean, real shots of the SUBJECT exist at all (junk, text overlays, CGI, presenters). "
        "If the subject's footage is strong but does not show the topic's exact event, DO NOT return zero shots: "
        "pick the best shots anyway, give a low topic_match, and set angle (below) to what this footage CAN tell.\n"
        "angle = the most surprising TRUE fact about the subject that THESE shots can show on screen, phrased as a "
        "YouTube Short topic (12-22 words): a twist most adults do not know (not school-textbook), visible in the "
        "footage, never an invented or exaggerated claim. Always fill it.\n"
        "spares = up to 6 OTHER strong on-subject tiles (not in shots) that could replace a shot if its clip turns out "
        "bad; same fields.\n"
        'Return JSON (tile = the label id only, e.g. "V1-03" or "V1-S03"): {"feasible": true, "story": "...", "angle": "...", "topic_match": 85, "shots": [{"tile": "V1-03", "shows": "...", "score": 88, '
        '"process": true, "subject_x": 0.5, "subject_y": 0.5}], "spares": [{"tile": "V2-05", "shows": "...", "score": 80, "process": true, '
        '"subject_x": 0.5, "subject_y": 0.5}]}'
    )
    parts = [{"text": prompt}] + [{"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(s).decode()}}
                                  for s in sheets]
    payload = {"contents": [{"parts": parts}],
               "generationConfig": {"temperature": 0.2, "maxOutputTokens": 8192, "responseMimeType": "application/json",
                                    "thinkingConfig": {"thinkingBudget": 1024}}}
    from pipeline.gemini import rotate_models as _rmv
    for model in [m for m in _rmv([GEMINI_FLASH]) if m in VISION_MODELS or m == GEMINI_FLASH]:  # V9.44 health-ordered
        try:
            r = _post_with_rotation(f"{GEMINI_API_BASE}/models/{model}:generateContent?key={{key}}", payload, timeout=120)
            if r is None or r.status_code != 200:
                continue
            out = r.json()["candidates"][0]["content"].get("parts", [])
            txt = "".join(p.get("text", "") for p in out if not p.get("thought"))
            i0 = txt.find("{")
            if i0 < 0:
                continue
            obj, _ = json.JSONDecoder().raw_decode(txt[i0:])
            if isinstance(obj, dict):
                return obj
        except Exception as e:
            print(f"[Footage] storyboard {model} failed: {e}")
    return {}


DUP_DIFF = float(os.environ.get("FOOTAGE_DUP_DIFF", "26"))


def _thumb(b: bytes):
    """Same fingerprint the judge's duplicate check uses (64x64 grey, centre band)."""
    try:
        import io
        import numpy as np
        from PIL import Image
        return np.array(Image.open(io.BytesIO(b)).convert("L").resize((64, 64)), dtype=float)[12:52, :]
    except Exception:
        return None


def _too_similar(a, others) -> bool:
    """V8.7: two shots the judge would call duplicates (mean abs diff < 22) are useless even from different
    sources: same sky, same horizon. Keep a margin (DUP_DIFF) because the judge samples a later frame."""
    if a is None:
        return False
    try:
        import numpy as np
        return any(o is not None and float(np.mean(np.abs(a - o))) < DUP_DIFF for o in others)
    except Exception:
        return False


SOFT_KEPT = float(os.environ.get("SOFT_DETAIL_KEPT", "0.55"))
SOFT_LAP = float(os.environ.get("SOFT_LAP_MAX", "2.2"))


def _viewer_softness(m: dict, tt: float, cb: str, sx: float = 0.5):
    """(native edge strength, detail kept after a 2x down/up round trip) of what the VIEWER sees: the 9:16 crop
    around the subject (or the full width for sub-1000p sources shown in a band). Calibrated 2026-12-02: an old
    upscaled shuttle film kept 0.59-0.67 (judge: 'abysmal, blurry, pixelated'); real HD stock/CC kept 0.32-0.43.
    The old check scaled the whole 1920-px frame to 540 px first, which HIDES softness."""
    try:
        import io as _io
        import numpy as np
        from PIL import Image
        W, H = int(m.get("width") or 0), int(m.get("height") or 0)
        crop = ""
        if W > H and H >= int(os.environ.get("FOOTAGE_FIT_BELOW_H", "1000")):
            crop = f"crop=ih*9/16:ih:(iw-ow)*{max(0.0, min(1.0, sx)):.3f}:0"
        vf = ",".join(x for x in (cb, crop) if x) or "null"
        b = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, tt):.2f}", "-i", m["path"], "-frames:v", "1",
                            "-vf", vf, "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=40).stdout
        im = Image.open(_io.BytesIO(b)).convert("L")

        def lap(x):
            a = np.asarray(x, dtype=np.float32)
            h, w = a.shape
            c = a[int(h * .15):int(h * .85), int(w * .15):int(w * .85)]
            return float(np.abs(4 * c[1:-1, 1:-1] - c[:-2, 1:-1] - c[2:, 1:-1] - c[1:-1, :-2] - c[1:-1, 2:]).mean())
        w, h = im.size
        n = lap(im)
        rt = im.resize((w // 2, h // 2), Image.BILINEAR).resize((w, h), Image.BILINEAR)
        return n, (lap(rt) / n if n > 0 else 1.0)
    except Exception:
        return None


# V9.35: naturally soft subjects (steam, cloud, fog, smoke, water, flame) have little fine detail even in native 4K, so
# the upscale test misread them: crisp native 1440p clouds kept 0.64 and six native steam shots (0.56-0.68) were
# dropped, killing the topic. Hard-edged subjects (the upscaled shuttle film kept 0.59-0.67) keep the strict bar.
_SOFT_SUBJ = re.compile(r"\b(steam|vapou?r|clouds?|fog|mist|haze|smoke|aurora|nebula|ocean|sea|waves?|surf|underwater|"
                        r"waterfall|river|rain|snow|blizzard|flames?|fire|lava|magma|dust|sand|bubbles?|ink|milk|liquid|"
                        r"jellyfish|coral|plasma|glow|sunset|sunrise|twilight|"
                        r"whales?|sharks?|squids?|octopus\w*|dolphins?|turtles?|fish\w*|eels?|rays?|mantis|reefs?|"
                        r"kelp|plankton|bioluminesc\w*|marine|aquatic|swim\w*|diving|falcons?|eagles?|hawks?|birds?|"
                        r"feathers?|wings?|wildlife|deep sea)\b", re.I)
_HARD_SUBJ = re.compile(r"\b(rocket|shuttle|launch|plane|aircraft|jet|car|truck|train|ship|boat|machine|engine|robot|"
                        r"building|tower|bridge|crane|person|people|man|woman|face|hands?|text|sign)\b", re.I)
SOFT_KEPT_SOFT_SUBJ = float(os.environ.get("SOFT_DETAIL_KEPT_SOFT_SUBJECT", "0.70"))


_CGI_SHOWS_RE = re.compile(
    r"(?<!\bno\s)(?<!\bnot\s)(?<!\bwithout\s)\b(?:"
    r"animation|animated|cgi|3d\s*(?:render|model|animation|cg)|2d\s*(?:vector|animation|cartoon)|"
    r"cartoon|diagram|infographic|whiteboard|illustration"
    r")\b", re.I
)


def _filter_cgi_shots(sb: dict) -> dict:
    """V10.25.3: drop storyboard shots/spares whose own `shows` explicitly describes CGI/animation/diagram
    (cone-snail run spent 95m rendering 2D/3D animations before Judge strictly rejected them at 45/100)."""
    shots = [x for x in (sb.get("shots") or []) if isinstance(x, dict)]
    spares = [x for x in (sb.get("spares") or []) if isinstance(x, dict)]
    clean_shots = [x for x in shots if not _CGI_SHOWS_RE.search(str(x.get("shows") or ""))]
    clean_spares = [x for x in spares if not _CGI_SHOWS_RE.search(str(x.get("shows") or ""))]
    dropped = len(shots) - len(clean_shots)
    if not dropped and len(spares) == len(clean_spares):
        return sb
    while len(clean_shots) < len(shots) and clean_spares:
        clean_shots.append(clean_spares.pop(0))
    print(f"[Footage] filtered {dropped} CGI/animation storyboard shot(s); {len(clean_shots)} clean shot(s), {len(clean_spares)} spare(s)")
    if dropped >= 2 or len(clean_shots) < MIN_SHOTS - 1:
        sb["shots"], sb["spares"], sb["feasible"] = [], [], False
        sb["_cgi_reject"] = True
        return sb
    sb["shots"], sb["spares"] = clean_shots, clean_spares
    return sb


def _enforce_process(sb: dict) -> dict:
    """V9.36: the grape-plasma storyboard filled 'shots' with vineyard grapes (subject at rest) and still said
    topic_match 90; show-tell then rewrote the science into scenery. Keep at most ONE non-process shot (never the
    hook), drop non-process spares, and call the topic infeasible when < 2 shots show the phenomenon."""
    shots = [x for x in (sb.get("shots") or []) if isinstance(x, dict)]
    if not shots or not any("process" in x for x in shots):
        return sb  # model ignored the field: old behaviour
    if _process_exempt():  # V9.46: history / business footage is the subject itself
        return sb
    isp = lambda x: x.get("process") is not False and str(x.get("process")).lower() != "false"
    proc = [x for x in shots if isp(x)]
    rest = [x for x in shots if not isp(x)]
    if len(proc) < 2:
        print(f"[Footage] only {len(proc)} shot(s) show the phenomenon itself ({len(rest)} show the subject at rest / props)"
              f" -> NOT FEASIBLE")
        sb["shots"], sb["feasible"] = [], False
        return sb
    keep = proc[:1] + rest[:1] + proc[1:]  # hook = a process shot; one context shot right after it
    if rest:
        print(f"[Footage] {len(rest)} non-process shot(s); keeping {min(1, len(rest))} as context after the hook, dropping "
              f"{max(0, len(rest) - 1)}")
    sb["shots"] = keep
    sb["spares"] = [x for x in (sb.get("spares") or []) if isinstance(x, dict) and isp(x)]
    return sb


def _soft_subject(shows: str, extra: str = "") -> bool:
    txt = f"{shows or ''} {extra or ''}".strip()
    return bool(txt) and bool(_SOFT_SUBJ.search(txt)) and not _HARD_SUBJ.search(shows or "")


_DROP: dict = {}  # V10: why the last _shot_ok said no ("soft" / "frame" / "montage") -> source taint


def _shot_ok(m: dict, t: float, win: tuple | None = None, sx: float = 0.5, shows: str = "") -> bool:
    """Local check on the real frames of the shot (t+0.6, t+2.4): blur/black/flat only. With a known scene-true
    window (V9 shot index) the frames come from inside it and the montage scan is unnecessary."""
    _DROP["why"] = ""
    try:
        from pipeline.vision_match import _heuristic_frame_check
        frames = []
        pts = ((win[0] + 0.3, min(win[1] - 0.3, win[0] + 2.4)) if win else (t + 0.6, t + 2.4))
        from pipeline import yt_moments as _ymb
        _cb = _ymb.bars_crop(m["path"], m.get("duration", 0))  # V9.27: judge the frame the cut will really use
        for tt in pts:
            b = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, tt):.2f}", "-i", m["path"], "-frames:v", "1",
                                "-vf", (_cb + "," if _cb else "") + "scale=540:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                               capture_output=True, timeout=40).stdout
            if b:
                frames.append(b)
        if not frames:
            return False
        ok, why = _heuristic_frame_check(frames, trusted=True)
        if not ok:
            print(f"[Footage] shot @{t:.1f}s dropped: {why}")
            _DROP["why"] = "frame"
            return False
        _sv = _viewer_softness(m, pts[0], _cb, sx)
        _is_soft_subj = _soft_subject(shows, str(m.get("title") or ""))
        _native_fhd = min(int(m.get("width") or 0), int(m.get("height") or 0)) >= 1000
        _kept_max = (SOFT_KEPT_SOFT_SUBJ + (0.08 if _native_fhd else 0.0)) if _is_soft_subj else SOFT_KEPT
        if _sv and _sv[1] >= _kept_max and _sv[0] < (1.4 if (_is_soft_subj and _native_fhd) else SOFT_LAP):
            print(f"[Footage] shot @{t:.1f}s dropped: soft/upscaled in the viewer's crop "
                  f"(edge {_sv[0]:.2f}, detail kept {_sv[1]:.2f}) - would read as blurry/pixelated")
            _DROP["why"] = "soft"
            return False
        # V8.9: fast-cut montage/compilation around this moment -> the keyframe was a 1-second glimpse; the cut
        # (and every neighbouring spare) lands on unrelated material (rocket -> ISS -> lunar rover).
        if win:
            return True
        from pipeline import yt_moments as _ym
        cuts = _ym._scene_cuts(m["path"], max(0.0, t - 4.0), 12.0)
        if len(cuts) >= MONTAGE_CUTS:
            print(f"[Footage] shot @{t:.1f}s dropped: fast-cut montage ({len(cuts)} cuts in 12 s)")
            _DROP["why"] = "montage"
            return False
        return ok
    except Exception:
        return True


def _win(ix: dict):
    return (ix["start"], ix["end"]) if "start" in ix and "end" in ix else None


def _win_keys(ix: dict) -> dict:
    return {"start": ix["start"], "end": ix["end"]} if "start" in ix and "end" in ix else {}


# V9.1 junk-source gate: generic "not footage" classes. Zero-shot (softmax x100) against the subject texts
# separated real footage (p>=0.72 in 11/12) from gameplay/lecture/podcast thumbnails (p<=0.08 in 11/12).
# V10.5: generic head nouns. For a compound subject ("wind tunnel", "dry dock", "oil tanker", "Great Wall") the bare head
# is a CLIP confuser: Mach 7 run 12-03 used 'futuristic tunnel skyward view' / 'riding a train through a tunnel' stock
# as "wind tunnel" (judge 36: mismatch). Tested on its frames: with "a tunnel" as confuser all 4 stand-ins went
# negative, the real shock tunnel (+0.03) and NASA wind tunnel (+0.01) stayed positive. Species names are excluded on
# purpose (CLIP cannot tell a giant Pacific octopus from an octopus).
_GENERIC_HEADS = {"tunnel", "dock", "wall", "tanker", "ship", "boat", "tower", "bridge", "building", "machine", "engine",
                  "sphere", "floor", "plant", "station", "dam", "pipe", "pipeline", "ring", "crane", "truck", "car",
                  "train", "road", "gate", "door", "room", "chamber", "tank", "valve", "wheel", "lock", "canal", "mine",
                  "field", "house", "vehicle", "rocket", "aircraft", "plane", "jet", "reactor", "furnace", "oven",
                  "factory", "port", "harbor", "harbour", "vault", "fortress", "castle", "temple", "pyramid", "statue",
                  "lake", "river", "mountain", "cave", "island", "desert", "forest", "volcano", "storm", "cloud",
                  "glass", "metal", "steel", "magnet", "light", "laser", "motor", "turbine", "generator", "battery",
                  "screen", "camera", "satellite", "telescope", "drill", "hammer", "press", "conveyor", "excavator"}
_CONFUSERS: list = []


def subject_hit(subject: str, title: str) -> bool:
    """V10.11 does this title name the WHOLE subject? 1-2 word subjects: every (stemmed) word; 3+ words: the head
    (last word) plus one more. 'snow rollers' -> 'Snow Roller in the Dark' yes, 'Suzuki sx4 on snow' no;
    'wind tunnel' -> 'NASA Uses Wind Tunnel' yes, 'futuristic tunnel skyward view' no."""
    try:
        from pipeline.precision_broll import _stem, _words
        sw = [_stem(w) for w in re.findall(r"[a-z]{3,}", str(subject or "").lower()) if _words(w)]
        if not sw:
            return False
        from pipeline.precision_broll import _stems as _st
        ts = _st(title)
        return set(sw) <= ts if len(sw) <= 2 else (sw[-1] in ts and len(set(sw) & ts) >= 2)
    except Exception:
        return False


def head_confusers(subject: str) -> list[str]:
    ws = re.findall(r"[A-Za-z][A-Za-z'-]*", str(subject or "").lower())
    ws = [w for w in ws if w not in ("the", "a", "an", "of", "and")]
    if len(ws) < 2:
        return []
    head = ws[-1]
    head = head[:-1] if head.endswith("s") and head[:-1] in _GENERIC_HEADS else head
    return [f"a {head}", f"an ordinary {head}"] if head in _GENERIC_HEADS else []


_NEG_TEXTS = ["a video game screenshot", "a person talking to the camera", "a slide with text", "a cartoon",
              "a computer screen", "a crowd of people"]


def _clip_prio(kfs: list, texts: list[str], cap: int = 200):
    """(priority per keyframe = best CLIP similarity to the subject texts, L2-normalised image embeddings or None,
    stats {"on": share of frames that look like the subject rather than a junk class, "pos": best similarity}).
    The embeddings also tell the segmenter whether two keyframes are the same shot moving or a dissolve.
    > cap keyframes: a uniform subsample is embedded for priority/stats only (embeddings of a subsample would
    make neighbouring keyframes look identical, so the segmenter gets None and uses its histogram path)."""
    if not kfs:
        return [], None, None
    try:
        import numpy as np
        from pipeline import clip_rank
        ns = int(os.environ.get("CLIP_SAMPLE_BIG", "64"))  # V10.25.4: 64 kf cuts CLIP CPU nearly in half vs 120
        idx = list(range(len(kfs))) if len(kfs) <= cap else \
            sorted({int(i * (len(kfs) - 1) / (ns - 1)) for i in range(ns)})
        E = clip_rank.embed_images([kfs[i][1] for i in idx])
        T = clip_rank.embed_texts(texts)
        if E is None or T is None:
            return [0.0] * len(kfs), None, None
        ps = (E @ T.T).max(axis=1)
        stats = None
        N = clip_rank.embed_texts(_NEG_TEXTS + list(_CONFUSERS))
        if N is not None:
            lg = np.concatenate([ps[:, None], E @ N.T], axis=1) * 100.0
            lg = np.exp(lg - lg.max(axis=1, keepdims=True))
            pon = lg[:, 0] / lg.sum(axis=1)
            stats = {"on": float((pon >= 0.5).mean()), "pos": float(ps.max())}
        if len(idx) == len(kfs):
            return [float(v) for v in ps], E, stats
        pos = np.array([kfs[i][0] for i in idx])
        prio = [float(ps[int(np.abs(pos - t).argmin())]) for t, _ in kfs]
        return prio, None, stats
    except Exception as e:
        print(f"[Footage] CLIP priority unavailable: {e}")
        return [0.0] * len(kfs), None, None


def _keyframes_or_samples(m: dict) -> list:
    """Codec keyframes; short stock clips (Pexels/Pixabay) are often ONE GOP (a single keyframe), so sample a
    frame every ~2 s instead: the clip is then indexed as the clean single shot it is."""
    from pipeline import shot_index as si
    kfs = si.all_keyframes(m["path"], m["duration"])
    dur = float(m.get("duration") or 0)
    if len(kfs) < 3 and 4.0 <= dur <= 90.0:
        # ONE decode pass (seeking inside a single-GOP file re-decodes from frame 0 every time: 32 s for 8 grabs)
        step = max(1.0, dur / max(3, min(10, int(dur / 2))))
        tmpd = m["path"] + "_smp"
        os.makedirs(tmpd, exist_ok=True)
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-threads", "2", "-i", m["path"], "-vf",
                            f"fps=1/{step:.3f},scale=320:-2", "-q:v", "4", os.path.join(tmpd, "s_%03d.jpg")],
                           capture_output=True, timeout=120)
            fs = sorted(f for f in os.listdir(tmpd) if f.endswith(".jpg"))
            smp = []
            for i, f in enumerate(fs):
                t = min(dur - 0.4, max(0.4, i * step + step / 2))
                with open(os.path.join(tmpd, f), "rb") as fh:
                    smp.append((t, fh.read()))
            if len(smp) >= 2:
                kfs = smp
        except Exception:
            pass
        finally:
            subprocess.run(["rm", "-rf", tmpd])
    return kfs


def _junk_gate(vids: list[dict], texts: list[str], pre: dict) -> list[dict]:
    """Drop sources whose frames are almost never the subject (gameplay that shares a word with the topic,
    talking heads, slides) BEFORE the scene scan spends ~2 min each on them. Fills pre[id] = (kfs, prio, emb)
    so _shot_tiles reuses the work. Never drops everything: if no source passes, CLIP does not know the
    subject (e.g. 'SAR arcs') and the storyboard judges them all as before."""
    from pipeline import shot_index as si
    ok, bad = [], []
    for m in vids:
        try:
            _t = time.monotonic()
            kfs = _keyframes_or_samples(m)
            if len(kfs) < 2:
                print(f"[Footage] gate {str(m.get('id'))[:24]}: no keyframes decoded in {time.monotonic() - _t:.0f}s")
            if len(kfs) > 28:
                _pidx = [int(i * (len(kfs) - 1) / 15) for i in range(16)]
                _, _, _pst = _clip_prio([kfs[i] for i in _pidx], texts)
                if _pst and _pst["on"] < 0.08 and _pst["pos"] < 0.20:
                    pre[m["id"]] = (kfs, None, None)
                    print(f"[Footage] fast-gate {str(m.get('id'))[:24]}: on-subject {_pst['on']:.0%}, best {_pst['pos']:.2f} "
                          f"(16/{len(kfs)} kf, {time.monotonic() - _t:.0f}s)")
                    bad.append((m, _pst))
                    continue
            prio, emb, st = _clip_prio(kfs, texts)
        except Exception as e:
            print(f"[Footage] gate skipped {m.get('id')}: {e}")
            ok.append(m)
            continue
        pre[m["id"]] = (kfs, prio, emb)
        if st:
            print(f"[Footage] gate {str(m.get('id'))[:24]}: on-subject {st['on']:.0%}, best {st['pos']:.2f} "
                  f"({len(kfs)} kf, {time.monotonic() - _t:.0f}s)")
        if st and st["on"] < 0.08 and st["pos"] < 0.20:
            bad.append((m, st))
        else:
            ok.append(m)
    if bad and not ok and max(st["pos"] for _, st in bad) < float(os.environ.get("FAIL_FAST_POS", "0.165")):
        # V9.23 fail fast: EVERY source is clearly not the subject (calibrated: junk <= 0.16, real >= 0.18) ->
        # reject this topic now instead of after the full shot index + storyboard (~10 min each)
        print(f"[Footage] fail-fast: no source looks like the subject (best {max(st['pos'] for _, st in bad):.2f})")
        return []
    if bad and ok:
        for m, st in bad:
            pre.pop(m["id"], None)
            print(f"[Footage] junk source dropped: '{str(m.get('title', m.get('id')))[:50]}' "
                  f"(on-subject {st['on']:.0%}, best {st['pos']:.2f})")
        return ok
    return vids


def _shot_tiles(vi: int, m: dict, texts: list[str], index: dict, keep: int = 8,
                pre: dict | None = None) -> list | None:
    """V9: scene-true shot windows of one source -> filmstrip tiles (label, seconds, frames); fills index."""
    from pipeline import shot_index as si
    kfs, prio, emb = (pre or {}).pop(m["id"], None) or (None, None, None)
    if kfs is None:
        kfs = _keyframes_or_samples(m)
    if prio is None and len(kfs) >= 2:
        prio, emb, _ = _clip_prio(kfs, texts)
    if len(kfs) < 2:
        return None
    wins = si.segment(m["path"], m["duration"], kfs, prio, emb)
    if not wins:
        return None
    for w in wins:
        near = w["kf"] or [min(range(len(kfs)), key=lambda i: abs(kfs[i][0] - (w["start"] + w["end"]) / 2))]
        w["score"] = max(prio[i] for i in near)
    top = sorted(sorted(wins, key=lambda w: -w["score"])[:keep], key=lambda w: w["start"])
    seeks, tiles = [si.SEEK_BUDGET], []
    for k, w in enumerate(top, 1):
        frames = si.strip_frames(m["path"], w, kfs, seeks)
        if not frames:
            continue
        lab = f"V{vi}-S{k:02d}"
        index[lab] = {"id": m["id"], "t": w["start"], "start": w["start"], "end": w["end"],
                      "seg": f"{m['id']}#{w['seg']}", "thumb": _thumb(frames[len(frames) // 2])}
        tiles.append((lab, w["end"] - w["start"], frames))
    print(f"[Footage] V{vi}: {len(kfs)} keyframes -> {len(wins)} real shots -> {len(tiles)} filmstrips")
    return tiles or None


def _process_exempt() -> bool:
    try:  # V9.46: a 1453 siege cannot be filmed happening; the walls that still stand ARE the history footage
        from pipeline.config import CHANNEL_NICHE as _cn
        _niche = (os.environ.get("CHANNEL_NICHE") or _cn or "").lower()
    except Exception:
        _niche = (os.environ.get("CHANNEL_NICHE") or "").lower()
    return _niche in ("history", "business")


def _isp(x: dict) -> bool:
    return x.get("process") is not False and str(x.get("process")).lower() != "false"


def _score(x) -> int:
    try:
        return int(x.get("score") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0


_OVERLAY_RE = re.compile(r"watermark|logo|burned-in|burnt-in|text overlay|overlay|caption|subtitle", re.I)


def _index_sources(vids: list[dict], texts: list[str]):
    """Shot-index every source -> (vids, sheets, tilesets, index, metas, used_shot_mode). vids == [] -> the junk gate
    found no on-subject source. Shared by scout() and the judge-repair re-hunt."""
    from pipeline import yt_moments as ym
    sheets, index, metas = [], {}, {}
    tilesets: list = []  # V10: (kind, tiles) per source, so a re-plan can rebuild sheets without the failed tiles
    shot_mode = os.environ.get("SHOT_INDEX", "1") == "1"
    used_shot_mode = False
    t_shots = time.monotonic() + float(os.environ.get("SHOT_INDEX_BUDGET_S", "540"))
    pre: dict = {}
    if shot_mode and len(vids) > 1:
        vids = _junk_gate(vids, texts, pre)
        if not vids:
            return vids, [], [], {}, {}, False
    for vi, m in enumerate(vids, 1):
        if shot_mode and time.monotonic() > t_shots:
            print("[Footage] shot-index time budget spent; remaining sources use keyframe tiles")
            shot_mode = False
        if shot_mode:
            try:
                tv = _shot_tiles(vi, m, texts, index, pre=pre)
            except Exception as e:
                print(f"[Footage] shot index failed {m.get('id')}: {e}")
                tv = None
            if tv:
                from pipeline import shot_index as _si
                sheets.append(_si.strip_sheet(tv))
                tilesets.append(("strip", tv))
                metas[m["id"]] = m
                used_shot_mode = True
                continue
        try:
            kfs = ym._keyframes(m["path"], m["duration"], max_n=40)
            kfs = [(t, b) for t, b in kfs if t + 3.5 < m["duration"]]
            kfs = ym._clip_select(kfs, texts, keep=15, heat=ym._heat(m["id"]))
        except Exception as e:
            print(f"[Footage] keyframes failed {m.get('id')}: {e}")
            continue
        tiles = []
        for k, (t, b) in enumerate(kfs, 1):
            lab = f"V{vi}-{k:02d}"
            index[lab] = {"id": m["id"], "t": float(t), "thumb": _thumb(b)}
            tiles.append((lab, b))
        if tiles:
            sheets.append(ym._sheet(tiles))
            tilesets.append(("grid", tiles))
            metas[m["id"]] = m
    try:
        from pipeline import clip_rank
        clip_rank.release()
    except Exception:
        pass
    return vids, sheets, tilesets, index, metas, used_shot_mode


def scout(topic: dict, n_shots: int = int(os.environ.get("FOOTAGE_TARGET_SHOTS", "7"))) -> dict | None:
    """Return a feasible footage plan (also saved to PATH) or None.

    V10 closed loop: a storyboard whose picks fail the real checks (soft at full resolution, watermark in the viewer's
    crop, hi-res fetch failed, too close to another shot) is RE-PLANNED from the still-eligible tiles with the
    verified shots fixed, instead of the whole ~11-min topic attempt being thrown away (12-03 audit: 28 of 37 rejected
    topics had a storyboard of >= 4 shots; 5.7 h of 38 runs lost to post-hoc attrition)."""
    if os.environ.get("FOOTAGE_FIRST", "1") != "1":
        return None
    from collections import Counter
    from pipeline import yt_moments as ym
    t0 = time.monotonic()
    tsplit: dict = {}
    _tl = [t0]

    def _lap(k):
        now = time.monotonic()
        tsplit[k] = tsplit.get(k, 0.0) + now - _tl[0]
        _tl[0] = now

    def _split() -> str:
        return " | ".join(f"{k} {v:.0f}s" for k, v in tsplit.items())

    subject = _subject(topic)
    if not subject:
        return None
    for _k in ("_infeasible_why", "_infra", "_api_down"):
        topic.pop(_k, None)
    try:
        ym.prune_cache()
    except Exception as e:
        print(f"[Footage] cache prune skipped: {e}")
    try:
        vids = _gather(topic, subject, t0)
    except Exception as e:
        print(f"[Footage] gather failed: {e}")
        vids = []
    _lap("gather")
    if not vids:
        print(f"[Footage] NOT FEASIBLE: no open-licence footage of '{subject}'.")
        topic.setdefault("_infeasible_why", "no footage")
        return None
    texts = [subject, f"{subject} close up", str(topic.get("plain_title") or topic.get("topic") or "")[:120]]
    _CONFUSERS[:] = head_confusers(subject)  # the on-subject gate also contrasts against the bare head noun
    if _CONFUSERS:
        print(f"[Footage] CLIP confusers for '{subject}': {_CONFUSERS}")
    vids, sheets, tilesets, index, metas, used_shot_mode = _index_sources(vids, texts)
    if not vids:
        print(f"[Footage] NOT FEASIBLE (fail-fast): no on-subject footage of '{subject}'.")
        topic["_infeasible_why"] = "no on-subject footage"
        return None
    _lap("index")
    if not sheets:
        topic["_infeasible_why"] = "no usable tiles"
        return None
    titles = [f"{v.get('title', '')} [{v.get('width', '?')}x{v.get('height', '?')}]" for v in vids]
    sb = _storyboard(sheets, topic, subject, n_shots, titles=titles, shot_mode=used_shot_mode)
    _lap("storyboard")
    if not sb:  # V10.4: every vision model/key failed (quota/outage) - NOT a verdict on the topic's footage
        print(f"[Footage] storyboard call failed on every model/key -> stopping (API unavailable, topic not judged) "
              f"| {_split()}")
        topic.update(_infeasible_why="storyboard API unavailable", _infra=True, _api_down=True)
        return None
    sb = _filter_cgi_shots(sb)
    sb = _enforce_process(sb)
    try:
        _tm = int(sb.get("topic_match") if sb.get("topic_match") is not None else 100)
    except (TypeError, ValueError):
        _tm = 100
    print(f"[Footage] storyboard returned {len(sb.get('shots') or [])} shots, {len(sb.get('spares') or [])} spares, "
          f"feasible={sb.get('feasible')}, topic_match={sb.get('topic_match')}")
    # V10 early exits: these outcomes were final anyway; the hi-res downloads, local checks and the Gemini watch call
    # that used to follow them were pure waste (~1-4 min and 1-2 vision calls per dead topic)
    if sb.get("feasible") is False:
        print(f"[Footage] storyboard says infeasible (topic_match={_tm}) -> NOT FEASIBLE (no hi-res fetch / watch spent)"
              f" | {_split()}")
        topic["_infeasible_why"] = ("storyboard: CGI/animation footage" if sb.get("_cgi_reject")
                                    else "storyboard: footage cannot show it")
        return None
    _strong = {_norm_tile(x.get("tile"), index) for x in sb.get("shots") or [] if isinstance(x, dict)
               and _score(x) >= MIN_SCORE} | {_norm_tile(x.get("tile"), index) for x in sb.get("spares") or []
                                              if isinstance(x, dict) and _score(x) >= MIN_SCORE - 5}
    _strong &= set(index)
    if len(_strong) < MIN_SHOTS - 1:
        print(f"[Footage] storyboard rated only {len(_strong)} shot(s) >= {MIN_SCORE} -> NOT FEASIBLE "
              f"(no hi-res fetch / watch spent) | {_split()}")
        topic["_infeasible_why"] = f"weak footage ({len(_strong)} strong shots)"
        return None
    _rt_min = int(os.environ.get("RETARGET_MIN_MATCH", "35"))
    if _tm < _rt_min:
        print(f"[Footage] storyboard topic_match {_tm} < {_rt_min}: off-subject -> NOT FEASIBLE "
              f"(no hi-res fetch / watch spent) | {_split()}")
        topic["_infeasible_why"] = f"off-subject shots (topic_match {_tm} < {_rt_min})"
        return None

    drops: Counter = Counter()
    taint: dict = {}      # source id -> why it must not supply more shots (re-plan / spares)
    soft_n: Counter = Counter()
    tried: set = set()    # tile labels already offered by a storyboard pass

    def _hires(vids_needed) -> None:
        """V9.6 lazy hi-res: fetch full quality ONLY for sources a storyboard picked, before any blur/quality check,
        fine pass or cut touches their frames. A source whose hi-res fetch fails loses its tiles."""
        for _vid in sorted(vids_needed):
            _m = metas.get(_vid)
            if _m and _m.get("lazy"):
                _t = time.monotonic()
                if ym.fetch_hires(_m):
                    print(f"[Footage] hi-res fetched for {_vid}: {_m['width']}x{_m['height']} in {time.monotonic() - _t:.0f}s")
                else:
                    print(f"[Footage] hi-res fetch failed for {_vid}: its tiles are dropped")
                    for _k in [k for k, v in index.items() if v.get("id") == _vid]:
                        index.pop(_k, None)
                    metas.pop(_vid, None)
                    taint[_vid] = "hi-res fetch failed"
                    drops["hires_fail"] += 1
                    topic["_infra"] = True

    def _mk(sh: dict, tile: str, sc: int) -> dict:
        return {"id": index[tile]["id"], "t": index[tile]["t"], "tile": tile, "score": sc,
                "shows": re.sub(r"\s+", " ", str(sh.get("shows") or "")).strip()[:160],
                "process": _isp(sh),
                "subject_x": max(0.0, min(1.0, float(sh.get("subject_x") if sh.get("subject_x") is not None else 0.5))),
                "subject_y": max(0.0, min(1.0, float(sh.get("subject_y") if sh.get("subject_y") is not None else 0.5))),
                **_win_keys(index[tile])}

    def _check(sh: dict, tile: str) -> bool:
        vid = index[tile]["id"]
        if vid not in metas:
            return False
        ok = _shot_ok(metas[vid], index[tile]["t"], _win(index[tile]),
                      float(sh.get("subject_x") if sh.get("subject_x") is not None else 0.5),
                      shows=str(sh.get("shows") or ""))
        if not ok:
            why = _DROP.get("why") or "frame"
            drops[why] += 1
            if why == "soft":
                soft_n[vid] += 1
                if soft_n[vid] >= 2:  # an upscaled / soft SOURCE: every other window of it is soft too
                    taint[vid] = "soft at full resolution"
        return ok

    def _taint_from_watch(x: dict) -> None:
        bad = str(x.get("bad") or "")
        if x.get("overlay_in_crop") or re.search(r"watermark|logo", bad, re.I) or \
                (_OVERLAY_RE.search(bad) and re.search(r"throughout|entire|persist|every frame|all frames", bad, re.I)):
            # a channel logo / watermark sits on EVERY frame of that source (subtitles come and go)
            taint[x["id"]] = "persistent overlay"
            drops["overlay"] += 1
        else:
            drops["watch"] += 1

    _picked = {index[_norm_tile(x.get("tile"), index)]["id"] for x in (sb.get("shots") or []) + (sb.get("spares") or [])
               if isinstance(x, dict) and _norm_tile(x.get("tile"), index) in index}
    _hires(_picked)
    _lap("hi-res")
    shots, per = [], {}
    _overflow: list = []
    for sh in sb.get("shots") or []:
        try:
            tile, sc = _norm_tile(sh.get("tile"), index), int(sh.get("score") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        tried.add(tile)
        if tile not in index or sc < MIN_SCORE or any(s["tile"] == tile for s in shots):
            print(f"[Footage] shot {tile} skipped: " + ("unknown tile label" if tile not in index else
                  f"score {sc} < {MIN_SCORE}" if sc < MIN_SCORE else "repeated"))
            drops["unknown_tile" if tile not in index else "low_score" if sc < MIN_SCORE else "repeated"] += 1
            continue
        vid = index[tile]["id"]
        if vid in taint:
            print(f"[Footage] shot {tile} skipped: source {taint[vid]}")
            drops["tainted_source"] += 1
            continue
        if per.get(vid, 0) >= MAX_PER_SOURCE:
            # V9.44: not thrown away - offered to spare promotion first, which allows ONE more shot per source only
            # if it is far apart and looks clearly different (leaf insect: 7 story shots, 4 dropped here -> 3 shots,
            # NOT FEASIBLE after 13 min, while V2/V3 held distinct scenes)
            _overflow.append(sh)
            print(f"[Footage] shot {tile} deferred: already {MAX_PER_SOURCE} shots from this source (spare candidate)")
            continue
        # V8.6: same-source shots closer than MIN_GAP_S read as one shot twice (judge: "visual duplicate";
        # each cut also runs ~2x the line length into the next tile)
        # same continuous shot: windows of one shot read as a jump cut; only allowed far apart (evolving timelapse)
        _gap = SAME_SHOT_GAP_S if index[tile].get("seg") else MIN_GAP_S
        if any(x["id"] == vid and abs(x["t"] - index[tile]["t"]) < _gap
               and index[x["tile"]].get("seg") == index[tile].get("seg") for x in shots):
            print(f"[Footage] shot {tile} skipped: within {_gap:.0f}s of another window of the same shot/video")
            drops["gap"] += 1
            continue
        if _too_similar(index[tile].get("thumb"), [index[x["tile"]].get("thumb") for x in shots]):
            print(f"[Footage] shot {tile} skipped: looks like a shot already chosen (judge would flag a duplicate)")
            drops["look_alike"] += 1
            continue
        if not _check(sh, tile):
            continue
        per[vid] = per.get(vid, 0) + 1
        shots.append(_mk(sh, tile, sc))
        if len(shots) >= max(6, int(n_shots)):
            break
    spares = []
    for sh in _overflow + list(sb.get("spares") or []):  # V8.7 spares (+ V9.44 per-source overflow first)
        try:
            tile, sc = _norm_tile(sh.get("tile"), index), int(sh.get("score") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        tried.add(tile)
        if tile not in index or sc < MIN_SCORE - 5 or any(x["tile"] == tile for x in shots + spares):
            continue
        vid = index[tile]["id"]
        if vid in taint:
            continue
        if _too_similar(index[tile].get("thumb"), [index[x["tile"]].get("thumb") for x in shots + spares]):
            continue
        if not _check(sh, tile):
            continue
        sp = _mk(sh, tile, sc)
        sp["why"] = sp.pop("shows")
        spares.append(sp)
        if len(spares) >= 6:
            break
    _lap("checks")
    # V9 fine pass: the model WATCHES each chosen shot (small proxy) -> exact in/out + subject x at in/out.
    # A shot it rejects on watching is replaced in place by the best-matching spare from the same storyboard.
    if shots and any("start" in x for x in shots):
        try:
            from pipeline import shot_index as _si
            _si.refine(shots, metas, subject, hook_first=True)
        except Exception as e:
            print(f"[Footage] fine pass skipped: {e}")
        for k_, x in enumerate(list(shots)):
            if not x.get("bad"):
                continue
            _taint_from_watch(x)
            want = set(re.findall(r"[a-z]{4,}", x.get("shows", "").lower()))
            pool = [sp_ for sp_ in spares if not any(o["tile"] == sp_["tile"] for o in shots) and sp_["id"] not in taint]
            pool.sort(key=lambda sp_: -len(want & set(re.findall(r"[a-z]{4,}", sp_.get("why", "").lower()))))
            if pool:
                rep = pool[0]
                spares.remove(rep)
                shots[k_] = {**{kk: vv for kk, vv in rep.items() if kk != "why"}, "shows": rep.get("why", "")}
                print(f"[Footage] shot {k_ + 1} ({x['tile']}) replaced by spare {rep['tile']}")
            else:
                shots[k_] = None
        shots = [x for x in shots if x]
        per = {}
        for x in shots:
            per[x["id"]] = per.get(x["id"], 0) + 1
    # V9.2: shots dropped by validation (gap / duplicate / per-source) or the fine pass were never refilled, so
    # 3 good shots + 2 good spares was thrown away as NOT FEASIBLE (moon, Leidenfrost 2026-12-01). Promote spares
    # that pass the SAME rules; each is watched by the fine pass too, inserted before the closing shot.
    # V9.18: fill to the TARGET (n_shots), not just the minimum: 46 real shots were found but the plan had 4 (20 s)
    _target = max(MIN_SHOTS, int(n_shots))

    def _fits(vid, tile, t_, chosen) -> bool:
        _gap = SAME_SHOT_GAP_S if index[tile].get("seg") else MIN_GAP_S
        return not (vid in taint or
                    sum(1 for x in chosen if x["id"] == vid) >= MAX_PER_SOURCE + 1 or
                    any(x["id"] == vid and abs(x["t"] - t_) < _gap and
                        index.get(x["tile"], {}).get("seg") == index[tile].get("seg") for x in chosen) or
                    _too_similar(index[tile].get("thumb"), [index[x["tile"]].get("thumb") for x in chosen
                                                            if x["tile"] in index]))

    spares = [sp_ for sp_ in spares if sp_["id"] not in taint]
    if len(shots) < _target and spares:
        need = _target - len(shots)
        cands, trial = [], list(shots)
        for sp_ in list(spares):  # pick up to need+1 candidates that pass the rules against each other too
            if len(cands) >= need + 1:
                break
            if _fits(sp_["id"], sp_["tile"], sp_["t"], trial):
                c = {**{kk: vv for kk, vv in sp_.items() if kk != "why"}, "shows": sp_.get("why", ""), "_sp": sp_}
                cands.append(c)
                trial.append(c)
        watch = [c for c in cands if "start" in c]
        if watch:
            try:  # ONE fine-pass call for all promotion candidates (Gemini quota is the scarce resource)
                from pipeline import shot_index as _si
                _si.refine(watch, metas, subject)
            except Exception as e:
                print(f"[Footage] fine pass (spares) skipped: {e}")
        for c in cands:
            sp_ = c.pop("_sp")
            spares.remove(sp_)
            if c.get("bad"):
                _taint_from_watch(c)
                continue
            if len(shots) >= _target or not _fits(sp_["id"], sp_["tile"], sp_["t"], shots):
                continue
            per[c["id"]] = per.get(c["id"], 0) + 1
            shots.insert(max(len(shots) - 1, 1), c)
            print(f"[Footage] spare {c['tile']} promoted ({len(shots)}/{_target} shots)")
    _lap("watch")

    # V10 closed loop: still short of a feasible plan -> re-plan from the tiles that are still eligible, with the
    # verified shots fixed. One storyboard + one watch call per round instead of a whole new ~11-min topic attempt.
    _rounds = int(os.environ.get("FOOTAGE_REPLAN_ROUNDS", "2"))
    _max_el = float(os.environ.get("FOOTAGE_REPLAN_MAX_ELAPSED_S", "1500"))
    rnd = 0
    while len(shots) < MIN_SHOTS and rnd < _rounds and shots and time.monotonic() - t0 < _max_el:
        rnd += 1
        need = MIN_SHOTS - len(shots)
        elig_sets = []
        for kind, tl in tilesets:
            keep = [tt for tt in tl if tt[0] in index and tt[0] not in tried and index[tt[0]]["id"] in metas
                    and _fits(index[tt[0]]["id"], tt[0], index[tt[0]]["t"], shots)
                    and sum(1 for x in shots if x["id"] == index[tt[0]]["id"]) < MAX_PER_SOURCE]
            if keep:
                elig_sets.append((kind, keep))
        n_elig = sum(len(k) for _, k in elig_sets)
        if n_elig < need:
            print(f"[Footage] re-plan {rnd}: only {n_elig} eligible tile(s) left for {need} missing shot(s); stop")
            break
        try:
            from pipeline import shot_index as _si
            rs = [(_si.strip_sheet(k) if kind == "strip" else ym._sheet(k)) for kind, k in elig_sets]
        except Exception as e:
            print(f"[Footage] re-plan {rnd}: sheets failed: {e}")
            break
        ask = min(n_elig, need + 1)
        fixed = [{"vlab": str(x["tile"]).split("-")[0], "t": x["t"], "shows": x.get("shows", "")} for x in shots]
        print(f"[Footage] re-plan {rnd}: {len(shots)} verified shot(s) fixed, asking {ask} more from {n_elig} eligible "
              f"tile(s) (excluded: {len(tried)} tried, {len(taint)} tainted source(s): "
              f"{', '.join(sorted(set(taint.values())))})")
        sb2 = _storyboard(rs, topic, subject, ask, titles=titles, shot_mode=used_shot_mode, fixed=fixed)
        picks = [x for x in (sb2.get("shots") or []) + (sb2.get("spares") or []) if isinstance(x, dict)]
        if not picks:
            print(f"[Footage] re-plan {rnd}: " + ("storyboard call failed (API)" if not sb2 else
                  f"model returned no shots (feasible={sb2.get('feasible')}, story: {str(sb2.get('story', ''))[:80]})"))
        for x in picks:
            tried.add(_norm_tile(x.get("tile"), index))
        if not _process_exempt() and any("process" in x for x in picks):
            _np = [x for x in picks if not _isp(x)]
            if _np and (any(not x.get("process", True) for x in shots) or len(_np) > 1):
                picks = [x for x in picks if _isp(x)]
        _hires({index[_norm_tile(x.get("tile"), index)]["id"] for x in picks if _norm_tile(x.get("tile"), index) in index})
        cands, _offered, _rej = [], {tt[0] for _, k in elig_sets for tt in k}, Counter()
        for k_, x in enumerate(picks):
            if len(cands) >= ask:
                break
            tile = _norm_tile(x.get("tile"), index)
            is_spare = k_ >= len(sb2.get("shots") or [])
            _replan_min = max(55, MIN_SCORE - (15 if not is_spare else 20))
            why = ("unknown label" if tile not in index else "not on the re-plan sheets" if tile not in _offered else
                   f"score {_score(x)}" if _score(x) < _replan_min else "")
            if not why:
                vid = index[tile]["id"]
                if not _fits(vid, tile, index[tile]["t"], shots + cands) or \
                        sum(1 for o in shots + cands if o["id"] == vid) >= MAX_PER_SOURCE:
                    why = "rules vs chosen shots"
                elif not _check(x, tile):
                    why = f"local check ({_DROP.get('why') or 'frame'})"
            if why:
                _rej[why.split(" (")[0] if not why.startswith("score") else "low score"] += 1
                print(f"[Footage] re-plan pick {x.get('tile')} -> {tile}: rejected ({why})")
                continue
            cands.append(_mk(x, tile, _score(x)))
        if _rej:
            print(f"[Footage] re-plan rejections (round {rnd}): {dict(_rej)}")
        watch = [c for c in cands if "start" in c]
        if watch:
            try:
                from pipeline import shot_index as _si
                _si.refine(watch, metas, subject)
            except Exception as e:
                print(f"[Footage] fine pass (re-plan) skipped: {e}")
        added, pos = 0, max(len(shots) - 1, 1)  # new beats go in, in story order, before the closing shot
        for c in cands:
            if c.get("bad"):
                _taint_from_watch(c)
                continue
            if not _fits(c["id"], c["tile"], c["t"], shots):
                continue
            per[c["id"]] = per.get(c["id"], 0) + 1
            shots.insert(pos + added, c)
            added += 1
        print(f"[Footage] re-plan {rnd}: {len(picks)} picked, {len(cands)} passed the checks, {added} kept -> "
              f"{len(shots)} shot(s)")
        _lap("re-plan")
        if not added and not cands:
            break

    spares = [sp_ for sp_ in spares if sp_["id"] not in taint]
    feasible = len(shots) >= MIN_SHOTS and sb.get("feasible", True) is not False
    if not feasible and len(shots) >= max(3, MIN_SHOTS - 1):
        # V11 hybrid plan: 3 clean, verified multi-source shots (>=12s total, >=2.8s each) already prove visual
        # feasibility; Phase 4 + diverse web B-roll + Pre-Render Clip Gate cleanly supply any remaining beat(s).
        us = [usable_s(x) or 0.0 for x in shots]
        try:
            tm = int(sb.get("topic_match") or 0)
        except (TypeError, ValueError):
            tm = 0
        if min(us) >= 2.8 and sum(us) >= 12.0 and tm >= 70 and len({x["id"] for x in shots}) >= 2:
            feasible = True
            print(f"[Footage] hybrid 3+ shot plan accepted: {len(shots)} shots, {sum(us):.0f}s clean, topic_match {tm}")
    print(f"[Footage] storyboard {len(shots)} shots from {len(per)} source(s) in {time.monotonic() - t0:.0f}s "
          f"-> {'FEASIBLE' if feasible else 'NOT FEASIBLE'} | {str(sb.get('story', ''))[:140]}")
    print(f"[Footage] time split: {_split()} | drops: {dict(drops) or '-'}"
          + (f" | re-plan rounds: {rnd}" if rnd else ""))
    for i, s in enumerate(shots):
        print(f"[Footage]   shot {i + 1}: {s['tile']} @{s['t']:.1f}s ({s['score']}) {s['shows'][:90]}")
    print(f"[Footage] {len(spares)} spare shot(s): " + " | ".join(f"{x['tile']} {x['why'][:40]}" for x in spares))
    try:
        tm = int(sb.get("topic_match") if sb.get("topic_match") is not None else 100)
    except (TypeError, ValueError):
        tm = 100
    _retarget_min = int(os.environ.get("RETARGET_MIN_MATCH", "35"))
    if feasible and tm < _retarget_min:
        print(f"[Footage] topic_match {tm} < {_retarget_min}: shots depict an unrelated phenomenon -> NOT FEASIBLE")
        topic["_infeasible_why"] = f"off-subject shots (topic_match {tm} < {_retarget_min})"
        return None
    if not feasible:
        topic["_infeasible_why"] = (f"attrition: {len(shots)}/{MIN_SHOTS} shots after checks ("
                                    + ", ".join(f"{k} {v}" for k, v in drops.most_common(4)) + ")")
        return None
    # V8.5: footage of a related-but-different event -> tell THAT story (script/title follow the real footage)
    retarget = tm < TOPIC_MATCH_MIN and bool(str(sb.get("story") or "").strip())
    if retarget:
        print(f"[Footage] topic_match {tm} < {TOPIC_MATCH_MIN}: retargeting the story to what the footage shows.")
    plan = {"subject": subject, "story": str(sb.get("story") or "")[:300], "shots": shots, "topic_match": tm,
            "retarget": retarget, "angle": re.sub(r"\s+", " ", str(sb.get("angle") or "")).strip()[:240],
            "spares": spares,
            "videos": {k: v for k, v in metas.items() if any(x["id"] == k for x in shots + spares)}}
    os.makedirs("output", exist_ok=True)
    with open(PATH + ".tmp", "w") as f:
        json.dump(plan, f)
    os.replace(PATH + ".tmp", PATH)
    return plan


def rehunt(failed: list, script: dict, topic: dict, issues: str = "") -> set:
    """V10.14 judge-repair re-hunt. A rejected segment used to be re-fetched from the storyboard's leftover spares and
    then STOCK (where stand-ins like 'futuristic tunnel' come from); no fresh YouTube search ever ran. Now: ONE fresh
    hunt across YouTube CC + all open archives for every rejected line, excluding every source the video already
    used or the judge rejected; ONE vision call fills each rejected line; the same local checks + watch as the
    storyboard; the new shots replace only those lines in the cutting plan (output/yt_moments.json), so the normal
    cut path (inspection, credits, framing) cuts them. Returns the segment indices that got a verified new shot."""
    from pipeline import yt_moments as ym
    t0 = time.monotonic()
    try:
        ymp = ym.build_plan()
    except Exception:
        return set()
    try:
        fp = json.load(open(PATH))
    except Exception:
        fp = {}
    subject = str(fp.get("subject") or _subject(topic) or "")
    segs = script.get("segments") or []
    if not subject or not failed or not ymp.get("lines"):
        return set()
    try:
        sp = json.load(open("output/shot_plan.json"))
    except Exception:
        sp = {}
    exclude = {str(k) for k in (ymp.get("videos") or {})} | {str(ln.get("id")) for ln in ymp["lines"].values()}
    targets = []
    for i in sorted({int(x) for x in failed if str(x).lstrip("-").isdigit()}):
        if not 0 <= i < len(segs):
            continue
        m = re.search(rf"Segment {i + 1}\b[^:]*:\s*(.{{0,240}}?)(?=Segment \d+\b|$)", issues or "", re.S)
        targets.append({"i": i, "line": str(segs[i].get("narration") or ""),
                        "query": str(segs[i].get("broll_query") or ""),
                        "shows": str((sp.get(str(i)) or {}).get("shows") or (ymp["lines"].get(str(i)) or {}).get("why") or ""),
                        "why": re.sub(r"\s+", " ", m.group(1)).strip() if m else ""})
    if not targets:
        return set()
    qs = []
    _filler = {"shows", "showing", "shot", "shots", "footage", "view", "views", "camera", "plan", "frame", "scene",
               "image", "video", "clip", "with", "from", "into", "over", "under", "while", "large", "small", "very",
               "about", "around", "their", "these", "those", "every", "makes", "make"}
    # V10.25: build queries from what the NARRATION LINE + broll_query need to show, NOT tg["shows"] (the rejected shot)
    _topic_words = sorted({w.lower() for w in re.findall(r"[A-Za-z]{5,}", str(topic.get("topic") or ""))
                           if w.lower() not in _GENERIC_STEMS and w.lower() not in _filler
                           and w.lower() not in subject.lower()}, key=lambda w: (-len(w), w))
    for tg in targets:
        if tg["query"] and tg["query"].lower() not in {q.lower() for q in qs}:
            qs.append(tg["query"])
        ws = sorted({w.lower() for w in re.findall(r"[A-Za-z]{4,}", tg["line"])
                     if w.lower() not in _GENERIC_STEMS and w.lower() not in _filler
                     and w.lower() not in subject.lower()}, key=lambda w: (-len(w), w))[:2]
        q = f"{_topic_words[0]} {' '.join(ws)}".strip() if _topic_words and subject.lower() in {"water droplets", "metal", "fire", "liquid"} else f"{subject} {' '.join(ws)}".strip()
        if ws and q not in qs:
            qs.append(q)
    print(f"[Rehunt] judge rejected {len(targets)} segment(s): fresh hunt for '{subject}' on YouTube CC + open archives, "
          f"excluding {len(exclude)} used/rejected source(s)")
    vids = [v for v in _gather(dict(topic, verified_shots=qs[:4]), subject, time.monotonic(), exclude=exclude)
            if v.get("id") not in exclude]
    if len(vids) < max(2, len(targets)):
        try:
            from pipeline import open_sources as _osrc
            _seen_ids = {v.get("id") for v in vids} | set(exclude or ())
            _niche = str(topic.get("niche") or os.environ.get("CHANNEL_NICHE") or "")
            _extra_q = []
            _extra_raw = []
            for _tg in targets[:3]:
                _ang, _ws = _osrc.diverse_web_broll_scan(
                    subject, _tg.get("line", ""), _tg.get("shows", "") or subject,
                    niche=_niche, issue=_tg.get("why", ""), exclude_ids=_seen_ids, n_per=4,
                )
                _extra_q.extend(_ang)
                for _c in _ws:
                    if _c.get("id") not in _seen_ids:
                        _seen_ids.add(_c.get("id"))
                        _extra_raw.append(_c)
            if _extra_raw:
                _kept_w = _osrc.prescreen(_extra_raw[:24], [subject] + [tg.get("shows") or tg.get("line", "")[:60] for tg in targets[:3]],
                                          head_confusers(subject), keep=8)
                for _c in _kept_w:
                    vids.append({
                        "id": _c["id"], "url": _c["url"], "title": _c.get("title", ""),
                        "source": _c.get("source", "open"), "duration": float(_c.get("duration") or 0),
                        "width": int(_c.get("width") or 0), "height": int(_c.get("height") or 0),
                        "open": _c, "lazy": True, "url_hi": _c.get("url_hi") or _c["url"],
                    })
                print(f"[Rehunt] diverse web scan added {len(_kept_w)} multi-angle clip(s) from {sorted({c.get('source') for c in _kept_w})}")
        except Exception as _we:
            print(f"[Rehunt] diverse web scan note: {_we}")
    if not vids:
        print(f"[Rehunt] no new source found ({time.monotonic() - t0:.0f}s)")
        return set()
    texts = [subject, f"{subject} close up"] + [(tg["line"] or tg["shows"])[:80] for tg in targets[:2]]
    _CONFUSERS[:] = head_confusers(subject)
    vids, sheets, tilesets, index, metas, used_shot_mode = _index_sources(vids, texts)
    if not sheets:
        print(f"[Rehunt] the new sources hold no on-subject shots ({time.monotonic() - t0:.0f}s)")
        return set()
    titles = [f"{v.get('title', '')} [{v.get('width', '?')}x{v.get('height', '?')}]" for v in vids]
    tset = {t["i"] for t in targets}
    kept = [{"shows": str(ln.get("why") or "")} for k, ln in ymp["lines"].items() if int(k) not in tset]
    sb = _storyboard(sheets, topic, subject, len(targets), titles=titles, shot_mode=used_shot_mode, fixed=kept,
                     targets=targets)
    picks = [x for x in (sb.get("shots") or []) + (sb.get("spares") or []) if isinstance(x, dict)]
    if not picks:
        print("[Rehunt] " + ("storyboard call failed (API)" if not sb else "model found no fitting shot"))
        return set()
    need_hd = set()
    for x in picks:
        tl = _norm_tile(x.get("tile"), index)
        if tl in index:
            need_hd.add(index[tl]["id"])
    for vid in sorted(need_hd):
        m = metas.get(vid)
        if m and m.get("lazy") and not ym.fetch_hires(m):
            print(f"[Rehunt] hi-res fetch failed for {vid}: its tiles are dropped")
            for k in [k for k, v in index.items() if v.get("id") == vid]:
                index.pop(k, None)
            metas.pop(vid, None)
    by_slot: dict = {}
    per: dict = {}
    _used_timestamps: dict[str, list[float]] = {}
    for _k_ln, _v_ln in (ymp.get("lines") or {}).items():
        if _k_ln.isdigit() and int(_k_ln) not in tset and _v_ln.get("id"):
            _used_timestamps.setdefault(_v_ln["id"], []).append(float(_v_ln.get("t") or 0.0))
    n_sh = len(sb.get("shots") or [])
    _rh_min = int(os.environ.get("REHUNT_MIN_SCORE", "70"))
    _rh_rej = []
    for k_, x in enumerate(picks):
        sl = str(x.get("slot") or "").strip().upper()[:1]
        ti = (ord(sl) - 65) if sl and "A" <= sl <= "Z" else (k_ if k_ < n_sh else -1)
        if not 0 <= ti < len(targets) or ti in by_slot:
            ti = next((j for j in range(len(targets)) if j not in by_slot), -1)
        if ti < 0:
            continue
        tile = _norm_tile(x.get("tile"), index)
        _min_sc = _rh_min - (5 if k_ >= n_sh else 0)
        if tile not in index:
            _rh_rej.append(f"{tile}:unknown")
            continue
        if _score(x) < _min_sc:
            _rh_rej.append(f"{tile}:score={_score(x)}<{_min_sc}")
            continue
        vid = index[tile]["id"]
        if vid not in metas:
            _rh_rej.append(f"{tile}:no_meta")
            continue
        if per.get(vid, 0) >= MAX_PER_SOURCE:
            _rh_rej.append(f"{tile}:per_src")
            continue
        _ts_t = float(index[tile].get("t") or 0.0)
        if any(abs(_ts_t - _prev_t) < 18.0 for _prev_t in _used_timestamps.get(vid, [])):
            _rh_rej.append(f"{tile}:too_close(<18s)")
            continue
        _tile_img = index[tile].get("img")
        if _tile_img:
            try:
                from pipeline import visual_dedup as _vd
                _is_dup, _dup_i, _dup_d = _vd.is_visual_duplicate(_tile_img, targets[ti]["i"])
                if _is_dup:
                    _rh_rej.append(f"{tile}:dup_seg{_dup_i}(diff={_dup_d:.1f})")
                    continue
            except Exception:
                pass
        if not _shot_ok(metas[vid], index[tile]["t"], _win(index[tile]),
                        float(x.get("subject_x") if x.get("subject_x") is not None else 0.5), shows=str(x.get("shows") or "")):
            _rh_rej.append(f"{tile}:shot_ok({_DROP.get('why') or 'fail'})")
            continue
        per[vid] = per.get(vid, 0) + 1
        _used_timestamps.setdefault(vid, []).append(_ts_t)
        by_slot[ti] = {"id": vid, "t": index[tile]["t"], "tile": f"R{tile}", "score": _score(x),
                       "shows": re.sub(r"\s+", " ", str(x.get("shows") or "")).strip()[:160],
                       "subject_x": max(0.0, min(1.0, float(x.get("subject_x") if x.get("subject_x") is not None else 0.5))),
                       "subject_y": max(0.0, min(1.0, float(x.get("subject_y") if x.get("subject_y") is not None else 0.5))),
                       **_win_keys(index[tile])}
    if _rh_rej and len(by_slot) < len(targets):
        print(f"[Rehunt] dropped {len(_rh_rej)} pick(s): {', '.join(_rh_rej[:6])}")
    if any("start" in c for c in by_slot.values()):
        try:
            from pipeline import shot_index as _si
            _si.refine([c for c in by_slot.values() if "start" in c], metas, subject)
        except Exception as e:
            print(f"[Rehunt] watch skipped: {e}")
    got = set()
    for ti, c in sorted(by_slot.items()):
        if c.get("bad"):
            print(f"[Rehunt] line {targets[ti]['i'] + 1}: new shot rejected on watch ({str(c['bad'])[:80]})")
            continue
        i = targets[ti]["i"]
        ymp["lines"][str(i)] = {"id": c["id"], "t": c["t"], "tile": c["tile"], "score": c["score"],
                                "subject_x": c["subject_x"], "subject_y": c["subject_y"], "why": c["shows"],
                                **{k: c[k] for k in ("start", "end", "in", "out", "sx0", "sx1") if k in c}}
        ymp.setdefault("videos", {})[c["id"]] = metas[c["id"]]
        sp.setdefault(str(i), {})["shows"] = c["shows"]
        got.add(i)
        print(f"[Rehunt] line {i + 1}: NEW shot from {metas[c['id']].get('source', 'YouTube')} "
              f"'{str(metas[c['id']].get('title', ''))[:50]}' @{c['t']:.1f}s ({c['score']}) {c['shows'][:70]}")
    if got:
        ymp["served"] = [x for x in (ymp.get("served") or []) if str(x).split("_")[0] not in {str(i) for i in got}]
        ym._save_plan(ymp)
        try:
            with open("output/shot_plan.json", "w") as f:
                json.dump(sp, f)
        except Exception:
            pass
    print(f"[Rehunt] {len(got)}/{len(targets)} rejected line(s) re-shot with new footage in {time.monotonic() - t0:.0f}s")
    return got


def _save(plan: dict) -> None:
    with open(PATH + ".tmp", "w") as f:
        json.dump(plan, f)
    os.replace(PATH + ".tmp", PATH)


def swap_shot(i: int, k: int) -> dict | None:
    """V9.37 story-first: put storyboard spare k under line i (instead of bending the line into a description of a
    prop shot). Same per-source cap as the storyboard; returns the new shot or None."""
    plan = load()
    if not plan or not (0 <= i < len(plan["shots"])):
        return None
    spares = plan.get("spares") or []
    if not (0 <= k < len(spares)):
        return None
    x = spares[k]
    if sum(1 for j, s in enumerate(plan["shots"]) if j != i and s.get("id") == x.get("id")) >= MAX_PER_SOURCE:
        return None
    new = {kk: vv for kk, vv in x.items() if kk != "why"}
    new["shows"] = x.get("why", "")
    old = plan["shots"][i]
    plan["shots"][i] = new
    spares.pop(k)
    plan["spares"] = spares
    _save(plan)
    print(f"[Footage] line {i + 1}: shot swapped '{str(old.get('shows', ''))[:60]}' -> '{new['shows'][:60]}'")
    return new


def drop_shot(i: int) -> bool:
    """Remove shot i (its line is being cut) so segment i keeps mapping to shot i in commit()."""
    plan = load()
    if not plan or not (0 <= i < len(plan["shots"])) or len(plan["shots"]) <= MIN_SHOTS - 1:
        return False
    plan["shots"].pop(i)
    _save(plan)
    return True


def usable_s(sh: dict) -> float | None:
    """Seconds of clean footage this shot can cover (watched window if refined, else the scene-true window)."""
    if "in" in sh and "out" in sh:  # the watched window: past "out" the model saw text, a flash or a cut
        return max(0.0, float(sh["out"]) - float(sh["in"]))
    if "start" in sh and "end" in sh:
        return max(0.0, float(sh["end"]) - float(sh["start"]))
    return None


def word_budget(sh: dict) -> int | None:
    """V9: a line must not outlast its shot (phase 4 may slow footage to 1.25x at most, never cross a cut)."""
    u = usable_s(sh)
    # V9.36 pacing: a line (= one shot on screen) holds at most PACE_MAX_WORDS (~5.5 s). Documentary Shorts cut
    # every 3-5 s; 22-word lines held one shot ~8 s and the aurora/ferrofluid demos ran 5.6-7 s per shot.
    # V9.48: the cap scales with the plan so the short still reaches ~22 s: a 3-shot long-take plan (each >= 5 s of
    # footage) under a flat 15-word cap made a 13.5 s candle short; 5-7 shot plans keep the fast 15-word pacing.
    cap = max(int(os.environ.get("PACE_MAX_WORDS", "15")), -(-int(os.environ.get("TARGET_WORDS", "60")) // _plan_n()))
    return None if u is None else max(6, min(cap, int(u * 2.6 * 1.25)))


_PLAN_N_CACHE: dict = {}


def _plan_n() -> int:
    """Shots in the current plan (cached by file mtime); 6 if unknown."""
    try:
        mt = os.path.getmtime(PATH)
        if _PLAN_N_CACHE.get("mt") != mt:
            _PLAN_N_CACHE.update(mt=mt, n=max(1, len((load() or {}).get("shots") or []) or 6))
        return int(_PLAN_N_CACHE["n"])
    except Exception:
        return 6


def prompt_block(plan: dict) -> str:
    def _len(s):
        wb = word_budget(s)
        return f" [{usable_s(s):.1f} s of footage -> {max(6, wb - 3)}-{wb} words]" if wb else ""
    lines = "\n".join(f"  LINE {i + 1} is spoken over SHOT {i + 1}{_len(s)}: {s['shows']}" for i, s in enumerate(plan["shots"]))
    return f"""
FIXED VISUAL SEQUENCE (real footage is already chosen; you are writing the voice-over FOR these shots, in this order):
What the footage shows: {plan.get('story', '')}
{lines}
FOOTAGE RULES (most important rule of all):
- Write exactly {len(plan['shots'])} lines, each inside its word range (a line longer than its shot would run onto
  unrelated footage; a line much shorter wastes real footage and makes the Short too short). Line i plays while shot i is on screen, so line i must be ABOUT what shot i shows:
  name the visible thing/action, then add the true fact that explains it. The viewer must SEE what they HEAR.
- Never describe anything the shot does not show. No invisible mechanisms without the visible thing they cause.
- The 'broll_query' of line i should describe shot i in 2-4 words.
"""


def commit(script: dict) -> None:
    """Map segment i -> shot i for phase 4 (yt_moments plan) and seed the per-line shot plan."""
    plan = load()
    if not plan:
        return
    from pipeline import yt_moments as ym
    segs = script.get("segments") or []
    lines, sp = {}, {}
    for i, sg in enumerate(segs[:len(plan["shots"])]):
        s = plan["shots"][i]
        lines[str(i)] = {"id": s["id"], "t": s["t"], "tile": s["tile"], "score": s["score"],
                         "subject_x": s["subject_x"], "subject_y": s["subject_y"], "why": s["shows"],
                         **{k: s[k] for k in ("start", "end", "in", "out", "sx0", "sx1") if k in s}}
        sp[str(i)] = {"shows": s["shows"], "must": [plan.get("subject", "")][:1],
                      "query": " ".join(str(sg.get("broll_query") or plan.get("subject", "")).split()[:4])}
    # V8.9: script came back longer than the storyboard -> extra lines take UNUSED storyboard spares (each already
    # checked distinct from the shots); if none remain, the extra line is merged into the previous one. (V8.5
    # continued the last shot 7 s later: on continuous footage that is the same picture -> judge duplicate.)
    free = list(plan.get("spares") or [])
    if plan["shots"] and len(segs) > len(plan["shots"]):
        i = len(plan["shots"])
        while i < len(segs):
            if free:
                x = free.pop(0)
                lines[str(i)] = {"id": x["id"], "t": x["t"], "tile": x["tile"], "score": x["score"],
                                 "subject_x": x["subject_x"], "subject_y": x["subject_y"], "why": x.get("why", ""),
                                 **{k: x[k] for k in ("start", "end", "in", "out", "sx0", "sx1") if k in x}}
                sp[str(i)] = {"shows": x.get("why", ""), "must": [plan.get("subject", "")][:1],
                              "query": " ".join(str(segs[i].get("broll_query") or plan.get("subject", "")).split()[:4])}
                i += 1
                continue
            prev = segs[i - 1]  # no distinct footage left: fold this line into the previous one
            prev["narration"] = f"{str(prev.get('narration', '')).rstrip()} {str(segs[i].get('narration', '')).strip()}".strip()
            prev.pop("tts_text", None)
            print(f"[Footage] script line {i} merged into line {i - 1} (no distinct footage left)")
            del segs[i]
        if "segment_count" in script:
            script["segment_count"] = len(segs)
    ym._save_plan({"lines": lines, "videos": plan["videos"], "served": [], "spares": free,
                   "spares_used": []})
    try:
        with open("output/shot_plan.json", "w") as f:
            json.dump(sp, f)
    except Exception:
        pass
    print(f"[Footage] committed {len(lines)}/{len(segs)} script lines to their storyboard shots.")


_POOL_NOVEL = None


def pick_alternative_topic(exclude: list[str]) -> dict | None:
    """Next stock-verified filmable topic for this channel that was not just rejected."""
    try:
        import random
        from pipeline.config import CHANNEL_NICHE
        pool = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "filmable_topics.json")))
        pool = pool.get(os.environ.get("CHANNEL_NICHE") or CHANNEL_NICHE, [])
        try:
            published = json.load(open("published_topics.json")).get("topics", [])[-60:]
        except Exception:
            published = []
        fresh = [t for t in pool if t["topic"] not in exclude and t["topic"] not in published] or \
                [t for t in pool if t["topic"] not in exclude]
        try:  # V10: pool topics whose footage already failed stay out for weeks (topic ledger)
            from pipeline import topic_ledger as _tl
            fresh = _tl.keep(fresh)
        except Exception:
            pass
        global _POOL_NOVEL
        try:  # V9.51: the static pool is graded by the same independent novelty check (once per run)
            if _POOL_NOVEL is None:
                from pipeline.phase1_topics import novelty_filter
                _POOL_NOVEL = {t["topic"] for t in novelty_filter([dict(t) for t in pool],
                                                                   os.environ.get("CHANNEL_NICHE") or CHANNEL_NICHE)}
            fresh = [t for t in fresh if t["topic"] in _POOL_NOVEL]
        except Exception as _ne:
            print(f"[Footage] pool novelty check skipped: {_ne}")
        return dict(random.choice(fresh)) if fresh else None
    except Exception as e:
        print(f"[Footage] alternative topic failed: {e}")
        return None
