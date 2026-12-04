"""V10 topic ledger: what happened to every topic this channel TRIED, across runs.

Why (12-03 audit of 38 runs): 37 of 57 topic attempts were rejected after ~11 min of footage work each, and the
same dead topics came back run after run (candle-flame soot x3, hot-pan droplets x3, cornstarch x3, plasma ball x2):
published_topics.json only remembers topics that were SELECTED by phase 1, never alternates or pool picks that
failed. This file remembers outcomes, so a topic whose real footage cannot carry a Short is not re-scouted for weeks,
and the topic generator is told which subjects had no usable footage.

File: topic_ledger.json in the channel dir (next to published_topics.json). Small, atomic writes, never raises.
"""
from __future__ import annotations

import json
import os
import re
import time

PATH = os.environ.get("TOPIC_LEDGER_FILE", "topic_ledger.json")
_STOP = {"why", "how", "what", "when", "the", "this", "that", "these", "with", "from", "into", "than", "they", "their",
         "does", "doesn", "will", "your", "about", "just", "only", "even", "really", "actually", "almost", "every",
         "while", "where", "which", "after", "before", "over", "under", "more", "most", "less", "instead", "because"}
# days a topic stays blocked after each outcome (infra = the footage may be fine; the fetch path failed)
_BLOCK_DAYS = {"infeasible": float(os.environ.get("LEDGER_INFEASIBLE_DAYS", "30")),
               "judge_fail": float(os.environ.get("LEDGER_JUDGE_FAIL_DAYS", "21")),
               "infeasible_infra": float(os.environ.get("LEDGER_INFRA_DAYS", "0.25")),
               "story_fail": float(os.environ.get("LEDGER_STORY_FAIL_DAYS", "3")),
               "qc_fail": float(os.environ.get("LEDGER_QC_FAIL_DAYS", "3"))}
_FAIL_OUTCOMES = ("infeasible", "judge_fail", "story_fail", "qc_fail")
_SUBJECT_FAIL_OUTCOMES = ("infeasible", "judge_fail")


def _stems(t: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z]{4,}", str(t or "").lower()):
        if w in _STOP:
            continue
        for suf in ("ing", "ies", "es", "s", "ed"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        out.add(w)
    return out


def _seed() -> dict:
    """First use on a channel: learn the footage rejections already in this channel's recent run logs (the log keeps
    the first 70 chars of the topic, so seeded entries match on that prefix)."""
    import glob
    d = {"topics": [], "seeded": time.time()}
    try:
        chan = os.path.basename(os.getcwd())
        logs = os.environ.get("FLEET_LOG_DIR", "/opt/yt-auto-fleet/logs")
        cutoff = time.time() - float(os.environ.get("LEDGER_SEED_DAYS", "10")) * 86400
        for f in sorted(glob.glob(os.path.join(logs, f"*_{chan}_short.log"))):
            if os.path.getmtime(f) < cutoff:
                continue
            for m in re.finditer(r"Topic rejected \(no real footage\): '(.{12,70}?)' -> trying", open(f, errors="ignore").read()):
                t = m.group(1)
                if not any(e["topic"] == t for e in d["topics"]):
                    d["topics"].append({"topic": t, "prefix": True, "outcome": "infeasible", "why": "seeded from run logs",
                                        "t": os.path.getmtime(f), "stems": sorted(_stems(t))})
        if d["topics"]:
            print(f"[Ledger] seeded {len(d['topics'])} footage rejection(s) from this channel's recent logs")
    except Exception as e:
        print(f"[Ledger] seed skipped: {e}")
    try:
        with open(PATH + ".tmp", "w") as f:
            json.dump(d, f, indent=1)
        os.replace(PATH + ".tmp", PATH)
    except Exception:
        pass
    return d


def _seed_proven(d: dict) -> dict:
    """V10.11 one-time: topics whose storyboard was FEASIBLE in this channel's recent logs = subjects with proven
    real footage (the topic generator is steered to NEW angles on them)."""
    import glob
    n = 0
    try:
        chan = os.path.basename(os.getcwd())
        logs = os.environ.get("FLEET_LOG_DIR", "/opt/yt-auto-fleet/logs")
        cutoff = time.time() - float(os.environ.get("LEDGER_PROVEN_SEED_DAYS", "30")) * 86400
        for f in sorted(glob.glob(os.path.join(logs, f"*_{chan}_short.log"))):
            if os.path.getmtime(f) < cutoff:
                continue
            cur = ""
            for ln in open(f, errors="ignore"):
                m = re.search(r"Final Selected Topic: (.+)", ln) or re.search(r"-> trying '(.+)'\s*$", ln)
                if m:
                    cur = m.group(1).strip()
                elif cur and re.search(r"\[Footage\] storyboard \d+ shots from \d+ source\(s\) in \d+s -> FEASIBLE", ln):
                    if not any(e.get("outcome") == "feasible" and e.get("topic") == cur[:200] for e in d["topics"]):
                        d["topics"].append({"topic": cur[:200], "subject": "", "outcome": "feasible", "why": "seeded",
                                            "t": os.path.getmtime(f), "stems": sorted(_stems(cur))})
                        n += 1
    except Exception as e:
        print(f"[Ledger] proven seed skipped: {e}")
    d["seeded_proven"] = time.time()
    if n:
        print(f"[Ledger] seeded {n} proven-footage topic(s) from this channel's recent logs")
    try:
        with open(PATH + ".tmp", "w") as f:
            json.dump(d, f, indent=1)
        os.replace(PATH + ".tmp", PATH)
    except Exception:
        pass
    return d


def _load() -> dict:
    if not os.path.exists(PATH):
        return _seed_proven(_seed())
    try:
        d = json.load(open(PATH))
        d = d if isinstance(d, dict) and isinstance(d.get("topics"), list) else {"topics": []}
        if "seeded_proven" not in d:
            d = _seed_proven(d)
        return d
    except Exception:
        return {"topics": []}


def _same(a: set, b: set) -> bool:
    if not a or not b:
        return False
    j = len(a & b) / len(a | b)
    return j >= 0.75 or (len(a & b) >= 5 and j >= 0.6)


def _norm_subj(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def note(topic: str, outcome: str, why: str = "", infra: bool = False, subject: str = "") -> None:
    """outcome: 'infeasible' | 'judge_fail' | 'story_fail' | 'qc_fail' | 'feasible' | 'made'."""
    try:
        if not str(topic or "").strip():
            return
        if outcome == "infeasible" and infra:
            outcome = "infeasible_infra"
        d = _load()
        st = _stems(topic)
        # V10.25: a downstream failure supersedes a speculative post-scout 'feasible' mark on the same topic
        drop_outcomes = {outcome} | ({"feasible"} if outcome in _FAIL_OUTCOMES else set())
        d["topics"] = [e for e in d["topics"]
                       if not (_same(st, set(e.get("stems") or [])) and e.get("outcome") in drop_outcomes)]
        d["topics"].append({"topic": str(topic)[:200], "subject": str(subject or "")[:60], "outcome": outcome,
                            "why": str(why or "")[:160], "t": time.time(), "stems": sorted(st)})
        d["topics"] = d["topics"][-400:]
        tmp = PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f, indent=1)
            f.write("\n")
        os.replace(tmp, PATH)
    except Exception as e:
        print(f"[Ledger] note skipped: {e}")


def blocked_subject(subject: str, data: dict | None = None) -> str | None:
    """Return block reason when a specific subject has >=2 recent footage/judge failures with no newer 'made' win."""
    ns = _norm_subj(subject)
    if len(ns) < 5:
        return None
    now = time.time()
    latest_made = 0.0
    fails = []
    entries = (data if data is not None else _load()).get("topics") or []
    for e in entries:
        if _norm_subj(e.get("subject", "")) != ns:
            continue
        t_val = float(e.get("t") or 0)
        out = e.get("outcome", "")
        if out == "made":
            latest_made = max(latest_made, t_val)
        elif out in _SUBJECT_FAIL_OUTCOMES and now - t_val <= 30 * 86400:
            fails.append((t_val, out, e.get("why", "")))
    recent = [f for f in fails if f[0] > latest_made]
    if len(recent) >= 2:
        newest = max(recent, key=lambda x: x[0])
        return f"subject '{subject}' failed {len(recent)}x ({newest[1]}: {str(newest[2])[:50]})"
    return None


def blocked(topic: str, subject: str = "") -> str | None:
    """Why this topic must not be tried again now, or None."""
    try:
        d = _load()
        st = _stems(topic)
        now = time.time()
        for e in reversed(d["topics"]):
            days = _BLOCK_DAYS.get(e.get("outcome", ""))
            if e.get("prefix"):
                days = min(days or 0, float(os.environ.get("LEDGER_SEED_DAYS", "10")))
            if not days or now - float(e.get("t") or 0) > days * 86400:
                continue
            if (e.get("prefix") and str(topic or "")[:70] == e.get("topic")) or _same(st, set(e.get("stems") or [])):
                return f"{e.get('outcome')} {int((now - float(e.get('t') or 0)) / 86400)}d ago ({e.get('why', '')[:60]})"
        if subject:
            return blocked_subject(subject, data=d)
    except Exception:
        return None
    return None


def keep(items: list, key: str = "topic") -> list:
    """Filter a candidate list (dicts with a 'topic' field, or strings), logging what the ledger blocks."""
    out = []
    for it in items or []:
        t = it.get(key, "") if isinstance(it, dict) else str(it)
        subj = it.get("subject", "") if isinstance(it, dict) else ""
        why = blocked(t, subject=subj)
        if why:
            print(f"[Ledger] skip '{str(t)[:70]}': {why}")
            continue
        out.append(it)
    return out


def avoid_hint(n: int = 10) -> str:
    """Subjects whose real footage recently could not carry a Short (for the topic prompt)."""
    try:
        now, seen, subs = time.time(), set(), []
        for e in reversed(_load()["topics"]):
            if e.get("outcome") not in ("infeasible", "judge_fail") or now - float(e.get("t") or 0) > 30 * 86400:
                continue
            s = (e.get("subject") or e.get("topic") or "")[:48].rstrip(" ,")
            if s.lower() not in seen:
                seen.add(s.lower())
                subs.append(s)
            if len(subs) >= n:
                break
        return ", ".join(subs)
    except Exception:
        return ""


def proven_hint(n: int = 12) -> str:
    """Subjects whose real footage carried a storyboard (or a passed video) in the last 180 days, newest first."""
    try:
        d = _load()
        now, seen, out = time.time(), set(), []
        # V10.25: track each subject's latest success vs failure so a recent failure removes it from recommendations
        last_win: dict[str, float] = {}
        last_fail: dict[str, float] = {}
        for e in d["topics"]:
            ns = _norm_subj(e.get("subject", ""))
            if not ns:
                continue
            t_val = float(e.get("t") or 0)
            outc = e.get("outcome", "")
            if outc in ("made", "feasible"):
                last_win[ns] = max(last_win.get(ns, 0.0), t_val)
            elif outc in _FAIL_OUTCOMES and now - t_val <= 30 * 86400:
                last_fail[ns] = max(last_fail.get(ns, 0.0), t_val)
        entries = sorted(
            reversed(d["topics"]),
            key=lambda e: (0 if e.get("outcome") == "made" else 1, -float(e.get("t") or 0)),
        )
        for e in entries:
            if e.get("outcome") not in ("feasible", "made") or now - float(e.get("t") or 0) > 180 * 86400:
                continue
            ns = _norm_subj(e.get("subject", ""))
            if ns and last_fail.get(ns, 0.0) >= last_win.get(ns, 0.0) and e.get("outcome") != "made":
                continue
            if blocked(str(e.get("topic") or ""), subject=ns):  # a later footage/subject failure wins
                continue
            lab = (e.get("subject") or e.get("topic") or "").strip()
            key = lab.lower()[:40]
            if lab and key not in seen:
                seen.add(key)
                out.append(lab[:70] if not e.get("subject") else f"{e['subject']} (e.g. '{str(e.get('topic', ''))[:60]}')")
            if len(out) >= n:
                break
        return "; ".join(out)
    except Exception:
        return ""
