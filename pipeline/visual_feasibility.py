"""
Visual feasibility gate (V6) — pick topics we can actually SHOW.

The #1 cause of mismatched B-roll was upstream: topics like "Bismuth-antimony topological
insulators" or "corporate middleman syndicates" have almost no real footage, so Phase 4 is forced
into stills, picture-in-picture "detail view" plates and loosely related stock. Professional faceless
channels choose stories by footage availability first.

For each candidate topic the topic writer now proposes a 4-shot list (2-3 word stock queries).
This module checks every shot against the licensed video libraries the pipeline uses first
(Pexels + Pixabay, both API-key, both cheap JSON calls) and scores the topic by how many shots
have at least 2 real portrait-friendly video hits. Cost: <= 40 tiny HTTP requests per run.
The verified shots are handed to the script writer so narration is written around footage that exists.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import requests

_HTTP = requests.Session()
_STOP = {"the", "and", "with", "from", "close", "closeup", "shot", "view", "footage", "video", "real", "of", "in", "on", "a", "an"}


def _key_words(q: str) -> list[str]:
    import re
    return [w for w in re.findall(r"[a-z0-9]+", q.lower()) if len(w) > 2 and w not in _STOP]


def _relevant(text: str, words: list[str]) -> bool:
    """A result is relevant if >= 60% of the shot's key words appear in its own title/tags/slug."""
    if not words:
        return False
    t = text.lower()
    need = max(1, -(-len(words) * 3 // 5))
    return sum(1 for w in words if w in t or (w.endswith("s") and w[:-1] in t)) >= need


def _pexels_hits(q: str, words: list[str]) -> int:
    key = os.environ.get("PEXELS_API_KEY", "")
    if not key:
        return 0
    try:
        r = _HTTP.get(
            "https://api.pexels.com/videos/search",
            params={"query": q, "per_page": 8},
            headers={"Authorization": key}, timeout=12,
        )
        vids = r.json().get("videos", []) if r.status_code == 200 else []
        # Pexels exposes no title; the public URL slug carries the human description
        return sum(1 for v in vids if _relevant(str(v.get("url", "")).replace("-", " "), words))
    except Exception:
        return 0


def _pixabay_hits(q: str, words: list[str]) -> int:
    key = os.environ.get("PIXABAY_API_KEY", "")
    if not key:
        return 0
    try:
        r = _HTTP.get(
            "https://pixabay.com/api/videos/",
            params={"key": key, "q": q[:100], "per_page": 8, "safesearch": "true"}, timeout=12,
        )
        hits = r.json().get("hits", []) if r.status_code == 200 else []
        return sum(1 for h in hits if _relevant(str(h.get("tags", "")), words))
    except Exception:
        return 0


def _nasa_hits(q: str, words: list[str]) -> int:
    """NASA Image & Video Library: public-domain launch/ISS/solar footage, no API key."""
    try:
        r = _HTTP.get("https://images-api.nasa.gov/search",
                      params={"q": q, "media_type": "video", "page_size": 10}, timeout=12)
        items = r.json().get("collection", {}).get("items", []) if r.status_code == 200 else []
        n = 0
        for it in items[:10]:
            d = (it.get("data") or [{}])[0]
            if _relevant(f"{d.get('title', '')} {' '.join(d.get('keywords') or [])}", words):
                n += 1
        return n
    except Exception:
        return 0


def _commons_hits(q: str, words: list[str]) -> int:
    """Wikimedia Commons CirrusSearch hit count (strictly zero extra downloads)."""
    try:
        from pipeline.open_sources import UA as _OSRC_UA
    except Exception:
        _OSRC_UA = "yt-auto-bot/2.0 (https://github.com/nyxxxtech-ai/yt-auto)"
    try:
        r = _HTTP.get(
            "https://commons.wikimedia.org/w/api.php",
            params={"action": "query", "format": "json", "list": "search", "srnamespace": 6,
                    "srsearch": f"filetype:video {q}", "srlimit": 6},
            headers={"User-Agent": _OSRC_UA}, timeout=10,
        )
        hits = ((r.json().get("query") or {}).get("search") or []) if r.status_code == 200 else []
        return sum(1 for h in hits if _relevant(str(h.get("title", "")), words))
    except Exception:
        return 0


def shot_hits(q: str) -> int:
    words = _key_words(q)
    n = _pexels_hits(q, words) + _pixabay_hits(q, words)
    if n < 2:
        n += _nasa_hits(q, words) + _commons_hits(q, words)
    return n


def score_topic(item: dict) -> tuple[float, list[str]]:
    """Return (score 0-1, verified_shots). Score = share of planned shots with >= 2 real clips."""
    shots = [s.strip() for s in (item.get("shot_list") or []) if isinstance(s, str) and s.strip()][:4]
    if not shots:
        return 0.0, []
    with ThreadPoolExecutor(max_workers=4) as ex:
        hits = list(ex.map(shot_hits, shots))
    # V6.1 literal-shot rule: a shot only counts if it shows the topic's actual SUBJECT. Metaphor
    # stand-ins ("vintage alarm clock" for a time paradox) exist as stock but produce generic B-roll.
    subj_words = set(_key_words(str(item.get("subject") or "")))
    if not subj_words:
        subj_words = set(_key_words(str(item.get("topic") or ""))[:3])
    # Accept both literal subject shots AND concrete visual process shots when stock/archives exist
    verified = [s for s, h in zip(shots, hits) if h >= 2 and (subj_words & set(_key_words(s)) or h >= 3)]
    print(f"[Feasibility] '{str(item.get('topic',''))[:60]}' -> {len(verified)}/{len(shots)} literal+filmable "
          f"(subject={sorted(subj_words)}) {dict(zip(shots, hits))}")
    return len(verified) / len(shots), verified


def rank_candidates(candidates: list[dict], min_score: float = 0.75) -> list[dict]:
    """Annotate each candidate with feasibility in parallel and return best-first. Never raises."""
    if os.environ.get("VISUAL_FEASIBILITY", "1") != "1":
        return candidates
    scored = []
    def _eval(idx_c):
        idx, c = idx_c
        try:
            s, verified = score_topic(c)
        except Exception:
            s, verified = 0.0, []
        return idx, c, s, verified
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(_eval, list(enumerate(candidates))))
    for idx, c, s, verified in res:
        c["visual_score"] = round(s, 2)
        c["verified_shots"] = verified
        try:
            appeal = max(0.0, min(10.0, float(c.get("appeal", 5)))) / 10.0
        except Exception:
            appeal = 0.5
        if not str(c.get("everyday_anchor") or "").strip():
            appeal *= 0.6
        novelty = 1.0 - 0.15 * idx / max(1, len(candidates) - 1)
        combined = 0.5 * appeal + 0.35 * s + 0.15 * novelty
        c["topic_rank_score"] = round(combined, 3)
        scored.append((combined, -idx, c))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    ranked = [c for _, _, c in scored]
    if ranked and ranked[0].get("visual_score", 0) < min_score:
        print(f"[Feasibility] Best candidate only {ranked[0].get('visual_score')} filmable (min {min_score}).")
    return _census_rerank(ranked)


def _census_rerank(ranked: list[dict]) -> list[dict]:
    """V12 pooled census: keep MobileCLIP warm across finalists and carry prefetch results to footage_first."""
    if os.environ.get("TOPIC_CENSUS", "1") != "1" or len(ranked) < 2:
        return ranked
    try:
        from pipeline.open_sources import footage_census
        from pipeline.config import CHANNEL_NICHE
    except Exception as e:
        print(f"[Census] unavailable ({e})")
        return ranked
    n = int(os.environ.get("TOPIC_CENSUS_N", "3"))
    rescored = []
    pool = list(ranked[:n])
    try:
        for c in pool:
            subj = str(c.get("subject") or "").strip()
            if not subj:
                continue
            try:
                r = footage_census(
                    subj, list(c.get("shot_list") or []),
                    niche=os.environ.get("CHANNEL_NICHE") or CHANNEL_NICHE,
                    release_after=False,
                )
            except Exception as e:
                print(f"[Census] '{subj}' failed: {e}")
                continue
            k = max(1, len(c.get("shot_list") or []) or 4)
            cs = 0.5 * min(1.0, r["clips"] / 10) + 0.3 * r["shots_covered"] / k + 0.2 * min(1.0, r["yt_cc"] / 4)
            c["census"] = {"ok": r["ok"], "clips": r["clips"], "shots": r["shots_covered"], "yt_cc": r["yt_cc"],
                           "score": round(cs, 2)}
            if r.get("_prefetch"):
                c["_prefetch"] = r["_prefetch"]
            try:
                appeal = max(0.0, min(10.0, float(c.get("appeal", 5)))) / 10.0
            except Exception:
                appeal = 0.5
            score = (0.35 * appeal + 0.5 * cs + 0.15 * float(c.get("visual_score", 0))) * (1.0 if r["ok"] else 0.5)
            c["topic_rank_score"] = round(score, 3)
            rescored.append(c)
            if c is pool[-1] and len(pool) < len(ranked) and not any(x["census"]["ok"] for x in rescored):
                pool.extend(ranked[len(pool):min(len(ranked), len(pool) + 2)])
    finally:
        try:
            from pipeline import clip_rank
            clip_rank.release()
        except Exception:
            pass
    if not rescored:
        return ranked
    rescored.sort(key=lambda c: c["topic_rank_score"], reverse=True)
    print("[Census] finalists: " + " | ".join(f"{str(c.get('subject'))[:24]}={c['topic_rank_score']}"
                                             f"({'OK' if c['census']['ok'] else 'THIN'})" for c in rescored))
    rest = [c for c in ranked if c not in rescored]
    return rescored + rest
