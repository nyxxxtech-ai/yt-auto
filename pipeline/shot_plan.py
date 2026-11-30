"""V7.4 shot plan: turn every narration line into a LITERAL camera description before matching.

Matchers (local CLIP, Gemini vision, stock search) were fed raw narration prose such as
"You would assume escaping gas bubbles slide out quietly like a boiling pot" - abstract wording that
matches the TOPIC (dry ice) but not what THIS line should show. One Gemini call per video converts each
line into what the camera literally shows + must-show objects + a 2-4 word stock query. Everything
downstream ranks against that. Cached in output/shot_plan.json; any failure -> {} (old behaviour).
"""
from __future__ import annotations

import json
import os
import re
import threading

PATH = "output/shot_plan.json"
_LOCK = threading.Lock()
_FAILED = {"v": False}


def build(script: dict | None = None, topic: dict | None = None) -> dict:
    with _LOCK:
        if os.path.exists(PATH):
            try:
                cached = json.load(open(PATH))
                if cached:
                    return cached
            except Exception:
                pass
        plan = {}
        if _FAILED["v"]:
            return plan
        try:
            script = script or json.load(open("output/script.json"))
            if topic is None and os.path.exists("output/topic.json"):
                topic = json.load(open("output/topic.json"))
            topic = topic or {}
            segs = script.get("segments", [])
            lines = "\n".join(f"{i}: {s.get('narration', '')}" for i, s in enumerate(segs))
            prompt = f"""You are a documentary editor planning B-roll for a vertical Short.
TOPIC: {topic.get('topic') or script.get('title', '')}
SUBJECT: {topic.get('subject', '')}
NARRATION LINES:
{lines}

For EACH line describe the single shot that should be on screen while it is spoken. Rules:
- LITERAL and FILMABLE: what a real camera sees (objects, action, framing). No metaphors, no "concept of".
- Show the line's specific action/claim, not just the general topic. Abstract lines -> the concrete
  physical moment that proves them (e.g. "expect gas to escape quietly" -> "dry ice pellet sitting
  silently in a glass of water, small bubbles rising").
- Prefer shots that real footage of this subject actually contains (experiments, close-ups, slow motion).
- Vary framing across lines (wide / close-up / macro / slow motion) so consecutive shots differ.
Return JSON: {{"shots":[{{"line":0,"shows":"<=22 words literal description","must":["1-3 objects that MUST be visible"],"query":"2-4 word stock search"}}]}}"""
            from pipeline.gemini import GeminiClient
            shots_raw = []
            for attempt in range(2):  # V7.5.1: retry once; thinking models need a large output budget
                txt = GeminiClient().generate_text(prompt, temperature=0.3 + 0.2 * attempt, max_tokens=8192)
                i0 = min([k for k in (txt.find("{"), txt.find("[")) if k >= 0] or [-1])
                try:
                    obj, _ = json.JSONDecoder().raw_decode(txt[i0:]) if i0 >= 0 else ({}, 0)
                except ValueError:
                    obj = {}
                shots_raw = obj.get("shots") if isinstance(obj, dict) else obj if isinstance(obj, list) else []
                if shots_raw:
                    break
            for sh in shots_raw or []:
                if not isinstance(sh, dict):
                    continue
                try:
                    li = int(sh.get("line"))
                except (TypeError, ValueError):
                    continue
                shows = re.sub(r"\s+", " ", str(sh.get("shows") or "")).strip()[:200]
                if not shows:
                    continue
                plan[str(li)] = {
                    "shows": shows,
                    "must": [str(m).strip() for m in (sh.get("must") or []) if str(m).strip()][:3],
                    "query": " ".join(str(sh.get("query") or "").split()[:4]),
                }
            print(f"[ShotPlan] {len(plan)}/{len(segs)} lines planned: " +
                  " | ".join(f"{k}: {v['shows'][:50]}" for k, v in list(plan.items())[:5]))
        except Exception as e:
            print(f"[ShotPlan] unavailable ({e}); matching uses narration text.")
            plan = {}
        try:
            os.makedirs("output", exist_ok=True)
            if not plan:
                _FAILED["v"] = True  # one retry happened inside build(); don't re-ask for every segment
                return plan
            with open(PATH + ".tmp", "w") as f:
                json.dump(plan, f)
            os.replace(PATH + ".tmp", PATH)
        except Exception:
            pass
        return plan


def for_segment(segment_index) -> dict:
    try:
        idx = str(int(str(segment_index).split("_")[0]))
    except ValueError:
        return {}
    return build().get(idx, {})
