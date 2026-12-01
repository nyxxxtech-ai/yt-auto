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
MIN_SCORE = int(os.environ.get("FOOTAGE_MIN_SCORE", "75"))
TOPIC_MATCH_MIN = int(os.environ.get("FOOTAGE_TOPIC_MATCH_MIN", "70"))
MONTAGE_CUTS = int(os.environ.get("FOOTAGE_MONTAGE_CUTS", "3"))
MIN_GAP_S = float(os.environ.get("FOOTAGE_MIN_GAP_S", "7"))
MAX_PER_SOURCE = int(os.environ.get("FOOTAGE_MAX_PER_SOURCE", "3"))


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


def _gather(topic: dict, subject: str, t0: float) -> list[dict]:
    from pipeline import yt_moments as ym
    topic_txt = str(topic.get("topic") or "")
    subj_st = ym._stems(subject)
    queries = [q for q in dict.fromkeys([subject, f"{subject} slow motion", f"{subject} experiment",
                                          f"{subject} close up"] + list(topic.get("verified_shots") or [])[:2]) if q.strip()]
    found: dict[str, dict] = {}
    yt_ok = ym._proxy_alive() and not ym.yt_blocked()
    if yt_ok:
        for q in queries[:4]:
            if time.monotonic() - t0 > 200:
                break
            for r in ym._search(q):
                found.setdefault(r["id"], r)
    # named places/things in the topic (Yellowstone, Giant Geyser, Transrapid): footage of a DIFFERENT named
    # place (Iceland geysers for a Yellowstone story) is factually wrong even when it looks right
    _proper = {w.lower() for w in re.findall(r"\b[A-Z][a-z]{3,}\b", topic_txt)
               if w.lower() not in {"why", "how", "what", "when", "this", "that", "the", "these", "after", "before"}}
    ranked = []
    for r in found.values():
        tst = ym._stems(r["title"])
        if _proper and not (_proper & {w.lower() for w in re.findall(r"[A-Za-z]{4,}", r["title"])}) and \
                any(_proper & {w.lower() for w in re.findall(r"[A-Za-z]{4,}", x["title"])} for x in found.values()):
            continue  # some results name the topic's place/thing: drop the ones that don't
        if not (subj_st & tst) or ym._BAN.search(r["title"]) or ym._STOCK.search(r["title"]) or not (15 <= r["duration"] <= 1500):
            continue
        sc = 30 * min(len(subj_st & tst), 3) + 25 * min(len(_proper & {w.lower() for w in re.findall(r"[A-Za-z]{4,}", r["title"])}), 2) + (15 if 25 <= r["duration"] <= 600 else 0) + \
            (10 if re.search(r"slow ?mo|experiment|close|macro|test|footage|timelapse|time-lapse", r["title"], re.I) else 0)
        ranked.append((sc, r))
    ranked.sort(key=lambda x: -x[0])
    print(f"[Footage] {len(found)} CC results, {len(ranked)} on-subject: " + "; ".join(r["title"][:40] for _, r in ranked[:4]))
    vids: list[dict] = []
    for _, r in ranked[:6]:
        if len(vids) >= 3 or time.monotonic() - t0 > 420 or ym.yt_blocked():
            break
        m = ym._download(r["id"])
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
            alt = [c for c in alt if not ym._BAN.search(c["title"]) and not ym._STOCK.search(c["title"]) and
                   (names & ym._stems(f"{c['title']} {' '.join(map(str, c.get('tags') or []))}")
                    or (c.get("source") == "Wikimedia Commons" and lad["commons_cats"]))]
            print(f"[Footage] open-licence candidates: {len(alt)} ({', '.join(sorted({c.get('source', '?') for c in alt}))})")
            for c in osrc.prescreen(alt, [subject, f"{subject} close up"], [], keep=6):
                if len(vids) >= 4 or time.monotonic() - t0 > 540:
                    break
                m = ym._download_direct(c)
                if m:
                    vids.append(m)
        except Exception as e:
            print(f"[Footage] open-source fan-out failed: {e}")
    return vids


def _storyboard(sheets: list[bytes], topic: dict, subject: str, n: int, titles: list[str] | None = None) -> dict:
    from pipeline.config import GEMINI_API_BASE, GEMINI_FLASH
    from pipeline.gemini import _post_with_rotation, VISION_MODELS
    prompt = (
        f"You are the editor of a premium documentary YouTube Short (vertical, ~25 s).\n"
        f"TOPIC: {topic.get('topic', '')}\nSUBJECT: {subject}\n\n"
        "The images are contact sheets of keyframes from real open-licence videos. Each tile has a yellow label "
        "like V2-07 (video 2, tile 7); tiles of one video are in time order.\n"
        + "SOURCE VIDEOS:\n" + "\n".join(f"  V{k + 1}: {t}" for k, t in enumerate(titles or [])) + "\n"
        "Every shot must be footage of the SAME named subject/place as the topic. If a source video is of a different "
        "named place or thing (e.g. Iceland geysers for a Yellowstone topic), do not use it, however similar it looks.\n"
        f"Build the VISUAL STORY first: choose an ordered sequence of {n} shots (minimum {MIN_SHOTS}) that SHOWS the topic "
        "happening, so a narrator can describe what is on screen line by line:\n"
        "  shot 1 = the single most striking real moment (the hook: impact, motion, reaction, close-up of the subject)\n"
        "  then setup/context -> the process happening -> the result/payoff -> a final striking callback shot.\n"
        "Continuity matters more than variety: prefer tiles from the SAME video in time order, so cuts flow, but two "
        "shots from one video must be at least 7 s apart and look clearly different (new angle or stage); "
        "never two look-alike shots (same sky/horizon/framing) anywhere in the sequence - an editor rejects them as "
        "duplicates; vary wide / close / detail / brightness; "
        f"use at most {MAX_PER_SOURCE} tiles from any one video and at least 2 videos when available.\n"
        "NEVER choose: a person talking to camera/presenters/lecturers, title cards, slides, diagrams, screen "
        "recordings, CGI/animation, frames dominated by text/logos/subtitles, black/blurry frames, intros/outros.\n"
        "score = how strong and clearly-on-subject that shot is as real footage (0-100).\n"
        "shows = what the camera LITERALLY shows (<= 18 words, concrete, no interpretation).\n"
        "subject_x / subject_y = centre of the main subject in the tile (0..1).\n"
        "Prefer shots of the topic's EXACT event (e.g. for 'metal dropped into water': metal entering water, the splash, "
        "the steam) over loosely related ones (metal near a vegetable, a pot boiling).\n"
        "story = one sentence: what this footage, in this order, actually shows (the TRUE phenomenon on screen).\n"
        "topic_match = 0-100: how literally the chosen shots show the TOPIC's specific event as stated (100 = the exact "
        "event is clearly visible in at least 2 shots; 40 = related subject but a different event).\n"
        "feasible = false if fewer than "
        f"{MIN_SHOTS} strong real on-subject shots exist.\n"
        "spares = up to 5 OTHER strong on-subject tiles (not in shots) that could replace a shot if its clip turns out "
        "bad; same fields.\n"
        'Return JSON: {"feasible": true, "story": "...", "topic_match": 85, "shots": [{"tile": "V1-03", "shows": "...", "score": 88, '
        '"subject_x": 0.5, "subject_y": 0.5}], "spares": [{"tile": "V2-05", "shows": "...", "score": 80, '
        '"subject_x": 0.5, "subject_y": 0.5}]}'
    )
    parts = [{"text": prompt}] + [{"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(s).decode()}}
                                  for s in sheets]
    payload = {"contents": [{"parts": parts}],
               "generationConfig": {"temperature": 0.2, "maxOutputTokens": 8192, "responseMimeType": "application/json",
                                    "thinkingConfig": {"thinkingBudget": 1024}}}
    for model in dict.fromkeys([GEMINI_FLASH] + VISION_MODELS):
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


def _shot_ok(m: dict, t: float) -> bool:
    """Local check on the real frames of the shot (t+0.6, t+2.4): blur/black/flat only."""
    try:
        from pipeline.vision_match import _heuristic_frame_check
        frames = []
        for dt in (0.6, 2.4):
            b = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t + dt):.2f}", "-i", m["path"], "-frames:v", "1",
                                "-vf", "scale=540:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                               capture_output=True, timeout=40).stdout
            if b:
                frames.append(b)
        if not frames:
            return False
        ok, why = _heuristic_frame_check(frames, trusted=True)
        if not ok:
            print(f"[Footage] shot @{t:.1f}s dropped: {why}")
            return False
        # V8.9: fast-cut montage/compilation around this moment -> the keyframe was a 1-second glimpse; the cut
        # (and every neighbouring spare) lands on unrelated material (rocket -> ISS -> lunar rover).
        from pipeline import yt_moments as _ym
        cuts = _ym._scene_cuts(m["path"], max(0.0, t - 4.0), 12.0)
        if len(cuts) >= MONTAGE_CUTS:
            print(f"[Footage] shot @{t:.1f}s dropped: fast-cut montage ({len(cuts)} cuts in 12 s)")
            return False
        return ok
    except Exception:
        return True


def scout(topic: dict, n_shots: int = 5) -> dict | None:
    """Return a feasible footage plan (also saved to PATH) or None."""
    if os.environ.get("FOOTAGE_FIRST", "1") != "1":
        return None
    from pipeline import yt_moments as ym
    t0 = time.monotonic()
    subject = _subject(topic)
    if not subject:
        return None
    try:
        vids = _gather(topic, subject, t0)
    except Exception as e:
        print(f"[Footage] gather failed: {e}")
        vids = []
    if not vids:
        print(f"[Footage] NOT FEASIBLE: no open-licence footage of '{subject}'.")
        return None
    texts = [subject, f"{subject} close up", str(topic.get("plain_title") or topic.get("topic") or "")[:120]]
    sheets, index, metas = [], {}, {}
    for vi, m in enumerate(vids, 1):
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
            metas[m["id"]] = m
    try:
        from pipeline import clip_rank
        clip_rank.release()
    except Exception:
        pass
    if not sheets:
        return None
    sb = _storyboard(sheets, topic, subject, n_shots, titles=[str(v.get("title", "")) for v in vids])
    shots, per = [], {}
    for sh in sb.get("shots") or []:
        try:
            tile, sc = str(sh.get("tile")), int(sh.get("score") or 0)
        except (TypeError, ValueError):
            continue
        if tile not in index or sc < MIN_SCORE or any(s["tile"] == tile for s in shots):
            continue
        vid = index[tile]["id"]
        if per.get(vid, 0) >= MAX_PER_SOURCE:
            continue
        # V8.6: same-source shots closer than MIN_GAP_S read as one shot twice (judge: "visual duplicate";
        # each cut also runs ~2x the line length into the next tile)
        if any(x["id"] == vid and abs(x["t"] - index[tile]["t"]) < MIN_GAP_S for x in shots):
            print(f"[Footage] shot {tile} skipped: within {MIN_GAP_S:.0f}s of another shot from the same video")
            continue
        if _too_similar(index[tile].get("thumb"), [index[x["tile"]].get("thumb") for x in shots]):
            print(f"[Footage] shot {tile} skipped: looks like a shot already chosen (judge would flag a duplicate)")
            continue
        if not _shot_ok(metas[vid], index[tile]["t"]):
            continue
        per[vid] = per.get(vid, 0) + 1
        shots.append({"id": vid, "t": index[tile]["t"], "tile": tile, "score": sc,
                      "shows": re.sub(r"\s+", " ", str(sh.get("shows") or "")).strip()[:160],
                      "subject_x": max(0.0, min(1.0, float(sh.get("subject_x") if sh.get("subject_x") is not None else 0.5))),
                      "subject_y": max(0.0, min(1.0, float(sh.get("subject_y") if sh.get("subject_y") is not None else 0.5)))})
        if len(shots) >= 6:
            break
    spares = []
    for sh in sb.get("spares") or []:  # V8.7: replacement shots from the same footage (checked like shots)
        try:
            tile, sc = str(sh.get("tile")), int(sh.get("score") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if tile not in index or sc < MIN_SCORE - 5 or any(x["tile"] == tile for x in shots + spares):
            continue
        vid = index[tile]["id"]
        if _too_similar(index[tile].get("thumb"), [index[x["tile"]].get("thumb") for x in shots + spares]):
            continue
        if vid not in metas or not _shot_ok(metas[vid], index[tile]["t"]):
            continue
        spares.append({"id": vid, "t": index[tile]["t"], "tile": tile, "score": sc,
                       "why": re.sub(r"\s+", " ", str(sh.get("shows") or "")).strip()[:160],
                       "subject_x": max(0.0, min(1.0, float(sh.get("subject_x") if sh.get("subject_x") is not None else 0.5))),
                       "subject_y": max(0.0, min(1.0, float(sh.get("subject_y") if sh.get("subject_y") is not None else 0.5)))})
        if len(spares) >= 5:
            break
    feasible = len(shots) >= MIN_SHOTS and sb.get("feasible", True) is not False
    print(f"[Footage] storyboard {len(shots)} shots from {len(per)} source(s) in {time.monotonic() - t0:.0f}s "
          f"-> {'FEASIBLE' if feasible else 'NOT FEASIBLE'} | {str(sb.get('story', ''))[:140]}")
    for i, s in enumerate(shots):
        print(f"[Footage]   shot {i + 1}: {s['tile']} @{s['t']:.1f}s ({s['score']}) {s['shows'][:90]}")
    print(f"[Footage] {len(spares)} spare shot(s): " + " | ".join(f"{x['tile']} {x['why'][:40]}" for x in spares))
    if not feasible:
        return None
    try:
        tm = int(sb.get("topic_match") if sb.get("topic_match") is not None else 100)
    except (TypeError, ValueError):
        tm = 100
    # V8.5: footage of a related-but-different event -> tell THAT story (script/title follow the real footage)
    retarget = tm < TOPIC_MATCH_MIN and bool(str(sb.get("story") or "").strip())
    if retarget:
        print(f"[Footage] topic_match {tm} < {TOPIC_MATCH_MIN}: retargeting the story to what the footage shows.")
    plan = {"subject": subject, "story": str(sb.get("story") or "")[:300], "shots": shots, "topic_match": tm,
            "retarget": retarget,
            "spares": spares,
            "videos": {k: v for k, v in metas.items() if k in per or any(x["id"] == k for x in spares)}}
    os.makedirs("output", exist_ok=True)
    with open(PATH + ".tmp", "w") as f:
        json.dump(plan, f)
    os.replace(PATH + ".tmp", PATH)
    return plan


def prompt_block(plan: dict) -> str:
    lines = "\n".join(f"  LINE {i + 1} is spoken over SHOT {i + 1}: {s['shows']}" for i, s in enumerate(plan["shots"]))
    return f"""
FIXED VISUAL SEQUENCE (real footage is already chosen; you are writing the voice-over FOR these shots, in this order):
What the footage shows: {plan.get('story', '')}
{lines}
FOOTAGE RULES (most important rule of all):
- Write exactly {len(plan['shots'])} lines. Line i plays while shot i is on screen, so line i must be ABOUT what shot i shows:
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
                         "subject_x": s["subject_x"], "subject_y": s["subject_y"], "why": s["shows"]}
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
                                 "subject_x": x["subject_x"], "subject_y": x["subject_y"], "why": x.get("why", "")}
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
        return dict(random.choice(fresh)) if fresh else None
    except Exception as e:
        print(f"[Footage] alternative topic failed: {e}")
        return None
