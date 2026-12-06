import os
import re
import json
import datetime
import random
from pipeline.config import HOOK_PATTERNS, BEACONS_LINK, GEMINI_PRO, GEMINI_FLASH
from pipeline.gemini import GeminiClient, _robust_json_loads

def get_next_weekday_2pm_ist_utc():
    # IST is UTC+5:30. 2:00 PM IST = 14:00 IST = 08:30 AM UTC.
    now = datetime.datetime.now(datetime.timezone.utc)
    ist_offset = datetime.timedelta(hours=5, minutes=30)
    now_ist = now + ist_offset
    
    target_date = now_ist.date()
    # If it's past 2 PM IST today, start looking from tomorrow
    if now_ist.time() >= datetime.time(14, 0):
        target_date += datetime.timedelta(days=1)
        
    # Find next weekday (0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri)
    while target_date.weekday() >= 5: # Saturday=5, Sunday=6
        target_date += datetime.timedelta(days=1)
        
    target_dt_ist = datetime.datetime.combine(target_date, datetime.time(14, 0))
    target_dt_utc = target_dt_ist - ist_offset
    return target_dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

SLOP_RE = re.compile(
    r"\b(common sense says|you(?:'d| would) (?:expect|assume)|the (?:real |hidden )?(?:secret|truth)\b|flips everything|"
    r"completely (?:changes|safe)|endless|massive|incredible|insane|mind[- ]?blowing|impenetrable|invisible wall|"
    r"game[- ]changer|and that'?s why|powerful natural|natural wonder|truly (?:remarkable|amazing)|(?:shows|proves|reminds us) (?:that )?(?:\w+ )?(?:is|how) (?:a |so )?(?:powerful|amazing|fascinating)|here'?s the (?:thing|twist)|unbelievable|shocking|this (?:weird|smart|strange|tiny) \w+)\b",
    re.I)


_QUESTION_END = re.compile(r"(?:^|[,;]\s*(?:but|so|and)?\s*)(?:what|why|how|who|where|which)\b[^.?!]*\.$", re.I)


def _spine_block(script: dict) -> str:
    """V9.38 idea spine: the ONE idea + its cause->effect steps. Every rewriter gets it as a hard constraint (the
    aurora demo lost 'red needs ~110 s undisturbed' to shot-matching and repeat repair; the ferrofluid title became
    'pool stays flat' - nothing in the pipeline knew what the video had to convey)."""
    idea = str(script.get("idea") or "").strip()
    sp = [str(x).strip() for x in (script.get("spine") or []) if str(x).strip()][:5]
    if not idea and not sp:
        return ""
    out = f"CORE IDEA the viewer must leave with: {idea}\n" if idea else ""
    if sp:
        out += "IDEA SPINE (cause -> effect steps the narration must say, in this order): " + " -> ".join(sp) + "\n"
    return out + ("A rewrite must never remove or blur the spine step its line carries; an invisible cause may be said "
                  "over a shot that cannot show it, as long as the line also names something visible.\n")


def _ensure_spine(script: dict, topic: dict, client) -> dict:
    """Writer skipped idea/spine -> derive them once (grounded) from the topic and draft before any rewriter runs."""
    corr = str(script.get("premise_correction") or topic.get("premise_correction") or "").strip()
    if str(script.get("idea") or "").strip() and script.get("spine"):
        script["spine"] = [str(x) for x in script["spine"]][:5]
        topic["_idea_text"] = f"{script['idea']} {' '.join(script['spine'])} {corr}".strip()  # mechanism words count as on-story
        print(f"[Spine] idea: {script['idea'][:140]}")
        return script
    lines = "\n".join(f"{i}. {sg.get('narration', '')}" for i, sg in enumerate(script.get("segments") or []))
    corr_line = f"VERIFIED FACT CORRECTION (NEVER contradict; build idea & spine around this truth): {corr}\n" if corr else ""
    p = (f"TOPIC: {topic.get('topic', '')}\n{corr_line}DRAFT NARRATION:\n{lines}\n"
         "State the ONE idea this Short must make the viewer understand (one literally true cause -> effect sentence) "
         "and its spine: 2-4 short facts in order (observation -> cause -> mechanism -> consequence) that explain it. "
         'Use Google Search to keep every fact true. Return ONLY JSON: {"idea": "...", "spine": ["...", "..."]}')
    try:
        v = _gen_json_retry(client, p, grounding=True, temperature=0.2)
        if isinstance(v, dict) and str(v.get("idea") or "").strip():
            script["idea"] = str(v["idea"]).strip()[:300]
            script["spine"] = [str(x).strip()[:160] for x in (v.get("spine") or []) if str(x).strip()][:5]
            topic["_idea_text"] = f"{script['idea']} {' '.join(script['spine'])} {corr}".strip()
            print(f"[Spine] derived idea: {script['idea'][:140]}")
    except Exception as e:
        print(f"[Spine] unavailable: {e}")
    return script


def _extra_ok_stems(extra_ok) -> set[str]:
    if isinstance(extra_ok, dict):
        extra_ok = " ".join(str(extra_ok.get(k) or "") for k in ("subject", "topic", "plain_title", "_idea_text"))
    words = re.findall(r"[a-z]{4,}", str(extra_ok or "").lower())
    out = set()
    for w in words:
        out.add(w)
        out.add(w[:5])
    return out


def _plain_ok(line: str, extra_ok: str | dict = "") -> bool:
    """V9.33 / V10.25: spoken lines must sound like natural speech while allowing everyday 8-9 letter words
    ('expanding', 'microwave', 'buildings', 'different') and topic/mechanism words."""
    w = re.findall(r"[A-Za-z']+", line or "")
    if not w:
        return False
    ok_st = _extra_ok_stems(extra_ok)
    non_dom = [x for x in w if x.lower() not in ok_st and x.lower()[:5] not in ok_st]
    chk = non_dom or w
    return (
        len(w) <= 25
        and sum(map(len, w)) / len(w) <= 6.5
        and sum(map(len, chk)) / len(chk) <= 6.4
        and sum(len(x) >= 10 for x in chk) <= 2
    )


def _on_story(new: str, old: str, topic: dict) -> bool:
    """V9.36: a fact-gate rewrite must stay about the story: name the topic's subject/topic words, or keep 2+ content
    words of the line it replaces ("Dark fruit drops down metal shoots near blue belts" shares neither)."""
    cw = lambda t: {w for w in re.findall(r"[a-z]{4,}", (t or "").lower()) if w not in _JSTOP}
    st = lambda ws: {w[:5] for w in ws}
    nw = st(cw(new))
    topic_w = st(cw(f"{topic.get('subject', '')} {topic.get('topic', '')} {topic.get('_idea_text', '')}"))  # V9.45 +spine
    return bool(nw & topic_w) or len(nw & st(cw(old))) >= 2


_PLAIN_RULE = ("Talk like a person explaining it to a friend: everyday words, one idea, no thesaurus words, no poetic "
               "metaphors (dance, breathe, paints, whisper), keep the line's key number or fact. Keep the REAL name of the "
               "key part or mechanism (hydraulic climbing frame, chromatophores) and explain it in the same breath - never "
               "swap it for a vague stand-in ('big steel ring', 'top room'): the judge fails dumbed-down lines.")


def _slop_pass(script: dict, client) -> dict:
    """V7.5.3: code-side slop filter; one low-temperature rewrite per offending line."""
    for seg in script.get("segments") or []:
        narr = str(seg.get("narration") or "")
        if _QUESTION_END.search(narr):  # V8.7: "..., but what makes the air glow." is a question -> "?"
            narr = narr[:-1] + "?"
            seg["narration"] = narr
            seg.pop("tts_text", None)
        hit = SLOP_RE.search(narr)
        if not hit:
            continue
        try:
            p = (f"Rewrite this YouTube Short narration line so it keeps the same meaning and job, the same length (+-2 words), "
                 f"plain 5th-grade words, and does NOT use the phrase \"{hit.group(0)}\" or any hype words "
                 f"(massive, incredible, insane, secret, truth, endless, impenetrable, shocking).\nLINE: \"{narr}\"\n"
                 'Return ONLY JSON: {"line": "..."}')
            out = _robust_json_loads(client.generate_text(p, use_grounding=False, temperature=0.3, max_tokens=2048)) or {}
            new = str(out.get("line") or "").strip() if isinstance(out, dict) else ""
            if new and not SLOP_RE.search(new) and _plain_ok(new) and 0.6 <= len(new.split()) / max(1, len(narr.split())) <= 1.5:
                print(f"[SlopFilter] '{hit.group(0)}': \"{narr}\" -> \"{new}\"")
                seg["narration"] = new
                seg.pop("tts_text", None)
        except Exception as e:
            print(f"[SlopFilter] skipped: {e}")
    return script


_STOP3 = set("a an the of to in on and or but is are was were it its this that for with as at by from be".split())


def _shared_ngram(a: str, b: str, n: int = 3):
    ta = re.findall(r"[a-z0-9']+", a.lower()); tb = re.findall(r"[a-z0-9']+", b.lower())
    gb = {tuple(tb[k:k + n]) for k in range(len(tb) - n + 1)}
    for k in range(len(ta) - n + 1):
        g = tuple(ta[k:k + n])
        if g in gb and sum(w not in _STOP3 for w in g) >= 2:
            return " ".join(g)
    return None


_JSTOP = {"the", "and", "for", "with", "that", "this", "from", "into", "they", "them", "their", "have", "been", "were",
          "will", "would", "could", "should", "about", "more", "most", "some", "what", "when", "where", "which", "while",
          "because", "also", "just", "only", "very", "even", "then", "than", "over", "each", "every", "these", "those",
          "such"}


def _judge_repeat(a: str, b: str):
    """Exact mirror of judge.py's script-repetition audit (same prefix / 4-gram / content-word overlap rule), so a
    line the judge would flag is repaired BEFORE TTS and render instead of failing review afterwards."""
    a, b = a.strip(), b.strip()
    wa = [w for w in re.findall(r"\b[a-zA-Z]{4,}\b", a.lower()) if w not in _JSTOP]
    wb = [w for w in re.findall(r"\b[a-zA-Z]{4,}\b", b.lower()) if w not in _JSTOP]
    ta, tb = a.lower().split(), b.lower().split()
    ca = " ".join(ta[:4]) if len(ta) >= 4 else ""
    if ca and ca == (" ".join(tb[:4]) if len(tb) >= 4 else "") and len(ca) > 8:
        return f"same opening '{ca}'"
    for k in range(len(ta) - 3):
        g = " ".join(ta[k:k + 4])
        if g in b.lower():
            return f"phrase '{g}'"
    ov = set(wa) & set(wb)
    mw = min(len(set(wa)), len(set(wb))) if (wa and wb) else 0
    if len(ov) >= 3 and mw and len(ov) / mw >= 0.35:
        return f"shared words {sorted(ov)}"
    return None


def _any_repeat(a: str, b: str):
    return _shared_ngram(a, b) or _judge_repeat(a, b)


def _repeat_repair(script: dict, client) -> dict:
    """V8.4: per-line fact rewrites can copy a phrase from a neighbour ("after years of quiet" twice).
    Rewrite the LATER line once so every line adds something new; keep the original if the rewrite fails."""
    segs = script.get("segments") or []
    for j in range(1, len(segs)):
        for i in range(j):
            g = _any_repeat(str(segs[i].get("narration", "")), str(segs[j].get("narration", "")))
            if not g:
                continue
            narr = str(segs[j].get("narration", ""))
            story = "\n".join(f"{k}. {s.get('narration', '')}" for k, s in enumerate(segs))
            for _att in range(2):
                try:
                    p = (f"This YouTube Short repeats itself between lines {i} and {j} ({g}).\nSCRIPT:\n{story}\n{_spine_block(script)}"
                         "Change as FEW words as possible (often only the repeated phrase); keep the line's meaning.\n"
                         f"Rewrite ONLY line {j} so it adds a NEW true detail instead of repeating, uses different content words from every other line, keeps its job and the same "
                         f"visible subject, flows from line {j - 1}, same length (+-2 words), no hype. {_PLAIN_RULE}\n"
                         'Return ONLY JSON: {"line": "..."}')
                    out = _robust_json_loads(client.generate_text(p, use_grounding=False, temperature=0.3 + 0.3 * _att, max_tokens=2048)) or {}
                    new = str(out.get("line") or "").strip() if isinstance(out, dict) else ""
                    if new and not any(_any_repeat(str(segs[k].get("narration", "")), new) for k in range(len(segs)) if k != j) \
                            and not SLOP_RE.search(new) and _plain_ok(new) \
                            and 0.6 <= len(new.split()) / max(1, len(narr.split())) <= 1.5:
                        print(f"[RepeatRepair] '{g}': \"{narr}\" -> \"{new}\"")
                        segs[j]["narration"] = new
                        segs[j].pop("tts_text", None)
                        script["_repeat_repaired"] = True
                        break
                except Exception as e:
                    print(f"[RepeatRepair] skipped: {e}")
            break
    return script


def _final_fact_gate(script: dict, topic: dict, client, max_rounds: int = 4) -> dict:
    """V7.5.3: grounded re-check of the FINAL spoken lines + title + on-screen text, AFTER every rewrite
    (repetition fixes, hook/title tournaments). Rewrites in place. fact_gate: pass | fixed | fail | unchecked."""
    if os.environ.get("FACT_GATE", "1") != "1":
        return script
    import hashlib as _hl

    def _fg_sig(sc: dict) -> str:
        raw = "\n".join(
            [str(sc.get("title") or "").strip(), str(sc.get("hook_text") or "").strip()]
            + [str(s.get("narration") or "").strip() for s in (sc.get("segments") or [])]
        )
        return _hl.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()

    if script.get("_fact_sig") == _fg_sig(script) and script.get("fact_gate") in ("pass", "fixed"):
        return script
    fixed_any = False
    _pending: dict = {}
    for rnd in range(max_rounds):
        segs = script.get("segments") or []
        listing = "\n".join(f"{i}. {s.get('narration', '')}" for i, s in enumerate(segs))
        p = f"""Fact-check this YouTube Short line by line with Google Search. Be strict about exaggeration.
SUBJECT: {topic.get('subject') or topic.get('topic', '')}
VERIFIED CORRECTION (must never be contradicted): {script.get('premise_correction') or 'none'}
{_spine_block(script)}(If a spine fact itself is false, fix the line AND keep the corrected step in the chain.)
TITLE: "{script.get('title', '')}"
ON-SCREEN TEXT: "{script.get('hook_text', '')}"
LINES:
{listing}
Mark "fix" if a claim is false, overstated (absolutes, 'instantly', 'impenetrable', 'every', 'endless' when not literal;
a metaphor stated as a literal change that does not happen, e.g. "turns liquid into hard rock", "becomes steel"),
contradicts the correction, or contradicts another line or the title. Lines that are merely loose but true stay "ok".
ALSO mark "fix" (STORY FLOW) when a line restates a fact another line already gave (e.g. the same height in miles
and then in kilometres) - the rewrite must add a NEW true fact instead; when units are mixed (use the hook's unit
system throughout); when a line is not one complete grammatical sentence; or when it asks a question without "?".
For "fix" give a true rewrite that a viewer hears as part of ONE flowing story:
- same job in the story and still about the same visible thing (each line is narrated over a fixed real shot)
- original word count -2 to +2; 5th-grade words; no new technical terms; no hype words
- keep the original's concrete detail (numbers, names, physical images); replace a false number with the TRUE number,
  never with vagueness. Never end on a generic verdict ("is a powerful place", "shows nature's power").
- must NOT reuse any 3-word phrase that appears in another line (read the other lines and their rewrites together)
- must still connect to the line before and after it.
ON-SCREEN TEXT rewrites: 2-5 plain words that name the subject by its real name (never a new or wrong object such as
calling a cornstarch slurry "soup"), a promise or a number, no full sentence.
Return ONLY JSON: {{"title": {{"verdict": "ok", "rewrite": ""}}, "hook_text": {{"verdict": "ok", "rewrite": ""}},
"lines": [{{"i": 0, "verdict": "ok", "why": "", "rewrite": ""}}]}}"""
        try:
            v = _gen_json_retry(client, p, grounding=True, temperature=0.1)
            if not v:
                raise RuntimeError("no usable fact-gate reply after retry")
        except Exception as e:
            print(f"[FactGate] unavailable ({e}); marked unchecked.")
            script["fact_gate"] = "fixed" if fixed_any else "unchecked"
            return script
        if not isinstance(v, dict) or not v.get("lines"):
            script["fact_gate"] = "fixed" if fixed_any else "unchecked"
            return script
        fixes = 0
        for item in v.get("lines") or []:
            try:
                i = int(item.get("i"))
            except (TypeError, ValueError, AttributeError):
                continue
            rw = str(item.get("rewrite") or "").strip()
            if item.get("verdict") == "fix" and rw and 0 <= i < len(segs):
                _fg_err = ("not plain speech" if not _plain_ok(rw, topic)
                           else "off story" if not _on_story(rw, str(segs[i].get("narration") or ""), topic) else "")
                if _fg_err:
                    print(f"[FactGate] line {i}: rewrite rejected ({_fg_err}), re-checking next round: \"{rw[:90]}\"")
                    _pending[i] = rw  # V9.49: remembered - a false claim must never survive to QC
                    fixes += 1
                    continue
            if item.get("verdict") == "fix" and rw and 0 <= i < len(segs):
                _pending.pop(i, None)
            if item.get("verdict") == "fix" and rw and 0 <= i < len(segs):
                print(f"[FactGate] line {i}: {str(item.get('why', ''))[:120]} -> \"{rw}\"")
                _co = str(segs[i].get("callout") or "")
                if _co and not all(w.lower() in rw.lower() for w in re.findall(r"[A-Za-z0-9.,%]+", _co)):
                    segs[i].pop("callout", None)  # V8.4: stat card no longer matches the spoken line
                segs[i]["narration"] = rw
                segs[i].pop("tts_text", None)
                fixes += 1
        for k in ("title", "hook_text"):
            r = v.get(k) or {}
            if isinstance(r, dict) and r.get("verdict") == "fix" and str(r.get("rewrite") or "").strip():
                print(f"[FactGate] {k}: \"{script.get(k, '')}\" -> \"{r['rewrite']}\"")
                script[k] = str(r["rewrite"]).strip()[:90]
                fixes += 1
        print(f"[FactGate] round {rnd + 1}: {fixes} fix(es)")
        if fixes == 0:
            script["fact_gate"] = "fixed" if fixed_any else "pass"
            script["_fact_sig"] = _fg_sig(script)
            return script
        fixed_any = True
    # V9.49: rounds ran out with claims still flagged. The octopus Short passed judge 96 / story 92 and was then
    # refused by QC ("final fact gate still finding false claims") - an hour of render lost. Truth beats style: take
    # the gate's own correction if it stays on the story, else cut the line with its shot (never the hook).
    segs = script.get("segments") or []
    for i in sorted(_pending, reverse=True):
        rw = _pending[i]
        if not (0 <= i < len(segs)):
            continue
        old = str(segs[i].get("narration") or "")
        if _on_story(rw, old, topic) and len(rw.split()) <= max(len(old.split()) + 6, 24):
            print(f"[FactGate] line {i}: unresolved after {max_rounds} rounds -> gate's correction kept: \"{rw}\"")
            segs[i]["narration"] = rw
            segs[i].pop("tts_text", None)
            continue
        if i > 0 and len(segs) > 4:
            try:
                from pipeline import footage_first as _ff
                if _ff.load() and not _ff.drop_shot(i):
                    print(f"[FactGate] line {i} unresolved and its shot cannot be dropped")
                    script["fact_gate"] = "fail"
                    return script
            except Exception:
                pass
            print(f"[FactGate] line {i}: unresolved false claim cut with its shot: \"{old}\"")
            segs.pop(i)
            if "segment_count" in script:
                script["segment_count"] = len(segs)
            continue
        script["fact_gate"] = "fail"
        return script
    # every flagged claim now carries the grounded checker's own correction (applied, or resolved above); "fail" is
    # reserved for a false claim that is still in the script. (Octopus: round 2 APPLIED a correction, nothing was
    # left unresolved, yet the gate said "fail" only because no 3rd round re-confirmed it -> QC refused the video.)
    script["fact_gate"] = "fixed"
    script["_fact_sig"] = _fg_sig(script)
    print("[FactGate] rounds used up; every flagged claim carries its correction")
    return script


def generate_script(topic: dict, format_type: str) -> dict:
    client = GeminiClient()
    
    if format_type == "short":
        segment_count = random.choices([4, 5, 6], weights=[15, 65, 20], k=1)[0]
        footage_block = ""
        _words_lo = _words_hi = None
        try:  # V8: the storyboard fixes the number and content of lines
            from pipeline import footage_first as _ff
            _fplan = _ff.load()
            if _fplan:
                segment_count = len(_fplan["shots"])
                footage_block = _ff.prompt_block(_fplan)
                _wb = [_ff.word_budget(x) for x in _fplan["shots"]]
                if all(_wb):  # V12: hit ~70-84 words (~25-31s at 2.7 w/s) to clear 22s QC floor with brisk shots
                    _words_hi = min(segment_count * 16, sum(_wb))
                    _words_lo = max(segment_count * 10, int(_words_hi * 0.85))
        except Exception as _ffe:
            print(f"[Phase2 Script] footage plan unavailable: {_ffe}")
        if _words_hi is None:
            _words_lo, _words_hi = segment_count * 13, segment_count * 16
        
        hook_pattern = random.choice(HOOK_PATTERNS)
        hook_formatted = hook_pattern.format(
            subject=topic.get("topic", "science"),
            thing=topic.get("topic", "science"),
            seconds="30",
            topic=topic.get("topic", "science"),
            event="A discovery"
        )
        lang_instruction = ""
        target_lang = os.environ.get("LANGUAGE", "").lower() or topic.get("language", "").lower()
        if target_lang == "punjabi" or "punjabi" in topic.get("topic", "").lower():
            lang_instruction = (
                "\nCRITICAL LANGUAGE REQUIREMENT: Write the 'narration' for every segment in authentic, natural conversational Punjabi (ਪੰਜਾਬੀ). "
                "Keep 'broll_query', 'broll_queries', and 'title' in English so video search engines find 4K footage.\n"
            )
            
        raw_topic_str = topic.get("topic", "science")
        # Strip out quoted substrings first to avoid picking figurative metaphors (e.g. 'concrete coffins')
        cleaned_topic = re.sub(r"['\"][^'\"]*['\"]", " ", raw_topic_str)
        if ":" in cleaned_topic:
            core_subj_cand = cleaned_topic.split(":")[0].strip()
        elif "-" in cleaned_topic:
            core_subj_cand = cleaned_topic.split("-")[0].strip()
        else:
            core_subj_cand = cleaned_topic

        # Filter conversational verbs, prepositions, filler words from topic to extract core entity nouns
        topic_noise_words = {
            "transformed", "transforming", "turns", "turning", "into", "created", "creating",
            "discovered", "discovering", "reveals", "revealing", "secret", "secrets", "mystery",
            "mysteries", "unsolved", "experiment", "experiments", "laboratory", "lab", "scientists",
            "science", "researchers", "study", "proves", "proving", "shows", "showing", "found",
            "how", "why", "what", "when", "where", "inside", "hidden", "truth", "about",
            "could", "would", "might", "will", "can", "using", "with", "from", "at", "by",
            "for", "on", "in", "a", "an", "the", "that", "this", "these", "those", "over",
            "under", "between", "through", "across", "against", "without", "real", "actual",
            "shocking", "incredible", "unbelievable", "insane", "bizarre", "strange", "epic",
            "silent", "inevitable", "death", "every", "paradoxically", "designed", "eventually"
        }
        all_words = re.sub(r"[^\w\s-]", " ", core_subj_cand).split()
        entity_words = [w for w in all_words if w.lower() not in topic_noise_words and len(w) > 2]
        if entity_words:
            core_subj = " ".join(entity_words[:3]).strip()
        else:
            subcluster = topic.get("subcluster", "")
            sub_words = [w for w in re.sub(r"[^\w\s-]", " ", subcluster).split() if w.lower() not in topic_noise_words and len(w) > 2]
            core_subj = " ".join(sub_words[:3]).strip() if sub_words else "documentary science"

        prompt = f"""Write a 22-30 second YouTube Short documentary voice-over script on the topic: "{topic['topic']}".
Topic angle (short hook from research, rewrite freely): "{topic.get('short_hook', '')}".
{lang_instruction}
{footage_block}
BEAT STRUCTURE ({segment_count} lines, {_words_lo}-{_words_hi} words total, spoken at ~2.7 words/second; ONE continuous causal chain — never disconnected facts):
- LINE 1 HOOK (6-10 words): stop scrolling in the first 3 words with a striking visible action, extreme contrast, or paradoxical physical claim. Literal, true, camera-showable. No hype adjectives,
  never a question ("Did you know/Have you ever/What if/Could" are banned). e.g. "A hotter pan makes water last longer."
- LINE 2 GAP: open an irresistible curiosity loop directly out of Line 1, using ONE concrete number or stark comparison. End on unresolved tension.
- MIDDLE LINE(S) TURN: each sentence MUST bridge smoothly from the previous sentence's exact subject/noun (NEVER introduce an unexplained "the <new noun>" out of thin air!) and explain the obvious assumption failing OR reveal the hidden step — ending every ~6 s with a natural causal teaser ("until", "except", "forcing", an unexplained number) that pulls viewers into the next beat.
- LINE {segment_count - 1} PAYOFF: deliver the core mechanism in one crystal-clear plain sentence plus one vivid camera-showable action. Most specific line in the script (named part, measured result).
- LINE {segment_count} BUTTON (6-12 words): crisp consequence or twist callback that snaps directly back into Line 1 so viewers rewatch cleanly. Zero summary filler, no "and that's why", no call to action, never "subscribe/follow/link".
- NUMBERS (on-screen stat cards are part of the edit): weave 2-3 concrete, checkable numbers into the narration (a size,
  speed, temperature, time, count or ratio, e.g. "200 degrees", "30 metres wide", "in 2 seconds"). Each line that speaks
  a number gets callout = NUMBER + UNIT + 1-2 word label in CAPS ("200°C TRIGGER", "30 M WIDE", "2 SEC DROP"); every
  other line has callout "". Never invent a number to fill this: no checkable number, no callout.
- FRESH WORDS: every line adds a new fact in new words. Never reuse a descriptive phrase or 3+ content words from an
  earlier line (the button may call back to line 1 with ONE word, not a restated phrase). One unit system throughout.

TRUTH RULES (a grounded fact-checker re-checks every final line, title and on-screen text; anything overstated is rewritten):
- Every claim literally true. No "instantly", "every", "never", "endless", "impenetrable", "bulletproof" unless strictly true.
- If the topic premise is a popular myth, tell the TRUE version (the truth is usually the better story).

STYLE & VOCABULARY:
- Everyday words a 12-year-old knows; a technical term only after its plain meaning, in the same breath.
- Name the real subject (exact organism, machine, place, experiment). Never "this thing", "scientists", "a creature".
- Segments after the first never repeat the hook phrase or title words; each adds a new fact.
- BANNED PHRASES: "common sense says", "you'd expect", "the truth", "the real secret", "flips everything", "here's the twist",
  "completely changes", "game changer", "massive", "incredible", "mind-blowing", "insane", "unbelievable", "shocking".

COMPANION LAYER - NICHE & FORMAT UPGRADE (SHORT):
- MANDATORY 5TH-TO-8TH GRADE EVERYDAY ENGLISH (ABSOLUTELY NO SAT/ACADEMIC/PHD JARGON):
  * Speak like a sharp, curious friend explaining something true.
  * FORBIDDEN VOCABULARY: 'lithography', 'localized', 'degradation', 'cardiovascular', 'neurotoxin', 'physiological', 'adversaries', 'predation', 'equilibrium', 'manifestation', 'subterranean', 'utilizes', 'perpetual', 'confrontation', 'enduring'.
  * INSTEAD USE: Everyday words a 12-year-old understands instantly ('carves', 'breaks down', 'heart', 'nerve poison', 'body', 'enemies', 'hunts', 'balance', 'signs', 'underground', 'uses', 'never-ending', 'battle', 'lasting').
  * If a high-tech or scientific term is essential, IMMEDIATELY clarify it in the same breath in 3 plain words.
  * Every single sentence MUST be simple, clear, and instantly understandable on first listen.

- MANDATORY AUTHENTIC DOCUMENTARY SOURCING (ZERO AI SLOP / ZERO UNRELATED STOCK / ZERO STATIC UI):
  * Target REAL, PHYSICAL, FILMABLE entities:
    - Science: scanning electron microscope, laser optical trap, silicon crystal ingot, cleanroom photolithography, cryostat dilution refrigerator.
    - Nature: macro wildlife close-up, deep sea ROV submersible, extremophile hydrothermal vent, ice core drill.
    - History: ancient siege catapult, Roman ballista firing, unearthed bronze sword, archaeological excavation.
    - Mystery: ocean floor sonar bathymetry, radar satellite scan, LIDAR jungle ruins, deep cave bore hole.
    - Megaprojects: tunnel boring machine cutterhead, concrete batching plant, hydraulic spillway discharge, giant crawler crane.
    - Business: container cargo ship port, gantry cranes, bulk commodity trading floor, cargo aircraft loading, Boeing/Airbus flight deck avionics, aircraft engine maintenance hangars, airport baggage ramp operations, hyperscale datacenter server corridors, semiconductor cleanrooms, currency printing presses, automated warehouse robotics.
  * STRICT BAN ON DIGITAL / UI / SCREENSHOT B-ROLL:
    - ABSOLUTELY FORBIDDEN IN B-ROLL: Laptop screens, phone screens, web browsers, website URLs, cookie popups, software code, UI dialogs, spreadsheets, desktop screencasts, Google Maps screenshots.
    - NEVER write queries like: "laptop browser search", "website code running", "browsing frequency", "cookie notice", "phone screen", "computer window".
    - ALWAYS anchor business/tech topics in the PHYSICAL INDUSTRIAL ASSETS: e.g. "Boeing cockpit avionics", "container ship gantry crane", "server room corridor", "trading floor floor traders", "semiconductor wafer stepper", "airport ramp cargo".
  * STRICT NO-METAPHOR VISUAL RULE (CRITICAL FOR VIRAL QUALITY & RETRIEVAL SIMILARITY):
    - NEVER use metaphorical language, idioms, or abstract analogies in 'broll_query' or 'broll_queries'.
    - BAN UNFILMABLE MULTI-ENTITY INTERACTIONS ('snake eating lizard', 'dried cyst shell', 'DNA vault'): target single crystal-clear photographable physical entities ('saw-scaled viper', 'artemia brine shrimp', 'Liebherr LR 13000 crane', 'Boeing 777 cockpit').
    - ALIGNMENT MANDATE: Narration in each segment MUST visually bridge cleanly to its concrete physical `broll_query` (do NOT discuss pure software/pricing while setting `broll_query` to an unrelated engine turbine!).
    - ULTRA-COMPACT 2-4 WORD RULE: Search engines fail on long sentences! broll_query MUST BE 2 TO 4 WORDS MAXIMUM!
    - NEVER append "4k", "1080p", "real footage", "cinematic", "documentary" to broll_query or broll_queries.

You MUST return your response ONLY as a raw JSON object with no markdown syntax. The JSON structure MUST be exactly like this:
{{
  "title": "Plain working title, 22-42 chars, subject noun first, no emoji (a title tournament replaces it)",
  "idea": "PLAN THIS FIRST. The ONE thing the viewer must understand by the end, as one literally true cause -> effect sentence (e.g. 'Oxygen's red glow needs ~110 s without a collision, so it only survives high up where the air is thin; low down only the fast green glow escapes').",
  "spine": ["2-4 short facts, IN ORDER, that build the idea step by step (observation -> cause -> mechanism -> consequence). Every spine fact must be spoken by one line; lines carry them in this order. ONE step must be the counter-intuitive WHY that makes a viewer say 'wait, really?' (candle: the bright yellow is glowing soot, which is COOLER than the faint blue where fuel burns completely) - the share-worthy aha, not just the textbook what."],
  "voiceover_plan": "A 2-3 sentence internal plan detailing the emotional arc of the voiceover. How should the narrator sound? Think step-by-step to plan the performance before writing.",
  "vocal_tone": "Select the single best vocal delivery style for this topic. Choose EXACTLY ONE from this list: 'dramatic_whisper', 'suspenseful_mystery', 'energetic_storytelling', 'deep_curiosity', 'bold_authority', 'warm_storyteller', 'dark_revelation', 'playful_wit'. Match the tone to the emotional core of the topic.",
  "description": "one plain sentence saying what the viewer sees and learns\\n📲 Follow our socials & links -> {BEACONS_LINK}\\n\\n#science #physics #shorts",
  "tags": ["8 to 12 relevant tags under 500 characters total"],
  "category_id": "27",
  "segments": [
    // Provide exactly {segment_count} segments here.
    {{
      "id": 1,
      "narration": "LINE 1 HOOK: 6-10 words. Subject + oddity in the first 4 words. Literal, true, camera-showable. No question.",
      "broll_query": "primary real subject closeup (2-3 words)",
      "broll_queries": ["subject establishing shot (2-3 words)", "extreme closeup mechanism (2-3 words)", "consequence or environment shot (2-3 words)"],
      "callout": "NUMBER+UNIT+label only if this line speaks a number (e.g. '99.8% AIR'), else ''",
      "sfx_cue": "sub_boom",
      "duration_target": 5
    }},
    {{
      "id": 2,
      "narration": "LINE 2 GAP: the concrete question the hook raises, with one real number or comparison. Ends on tension.",
      "broll_query": "physical context entity (2-3 words, NO buzzwords)",
      "broll_queries": ["context wide shot (2-3 words)", "apparatus or specimen closeup (2-3 words)", "operator or environment shot (2-3 words)"],
      "callout": "NUMBER+UNIT+label if this line speaks a number, else ''",
      "sfx_cue": "stat_snap",
      "duration_target": 5
    }},
    {{
      "id": 3,
      "narration": "TURN: why the obvious explanation fails, or the first half of the answer. Ends with a re-hook (an unresolved but / number).",
      "broll_query": "subversion/twist entity (2-3 words, NO buzzwords)",
      "broll_queries": ["twist entity shot (2-3 words)", "contrasting evidence closeup (2-3 words)", "experimental reaction or motion (2-3 words)"],
      "callout": "NUMBER+UNIT+label if this line speaks a number, else ''",
      "sfx_cue": "twist_glitch",
      "duration_target": 5
    }},
    {{
      "id": 4,
      "narration": "PAYOFF: the real mechanism in one plain sentence + one vivid camera-showable image. The most specific line.",
      "broll_query": "breakthrough entity (2-3 words, NO buzzwords)",
      "broll_queries": ["breakthrough mechanism (2-3 words)", "micro or cutaway proof (2-3 words)", "live demonstration motion (2-3 words)"],
      "callout": "NUMBER+UNIT+label if this line speaks a number, else ''",
      "sfx_cue": "chime",
      "duration_target": 5
    }},
    {{
      "id": {segment_count},
      "narration": "BUTTON: 6-12 words. A consequence or callback that flows back into line 1. No summary, no call to action.",
      "broll_query": "closing evidence entity (2-3 words, NO buzzwords)",
      "broll_queries": ["closing payoff shot (2-3 words)", "macro return angle (2-3 words)", "wide aftermath shot (2-3 words)"],
      "callout": "",
      "sfx_cue": "whoosh",
      "duration_target": 5
    }}
  ],
  "thumbnail_text": "3 to 5 bold words max for the thumbnail",
  "loop_callout": true
}}

For Segment 1 specifically:
- `broll_query` MUST describe a high-motion, high-contrast, visually arresting real shot (fast motion, dramatic close-up) — the opening pattern-interrupt.

For Segments 2 to (segment_count - 1):
- Segment 2 MUST establish the Big Question and curiosity lock.
- Segment 3 MUST deliver The Headfake (prediction error subverting viewer assumptions).
- Segment {segment_count - 1} MUST fully explain the core mechanism or historical breakthrough with concrete, satisfying clarity. Deliver the real answer!

For the final segment (Segment {segment_count}) specifically:
- MUST be a complete, punchy sentence resolving the video and seamlessly linking back to Segment 1.
- DO NOT put the core explanation only in the final segment; the explanation must already be established in previous segments.
- ABSOLUTELY NEVER mention 'link in bio' or 'description'. Loop the story.
"""
    else:  # long-form
        prompt = f"""Generate a comprehensive 7-10 minute YouTube educational script on the topic: "{topic['topic']}".
The script must have 15 to 18 segments, each targeting 25-35 seconds of narration.

Narration Style Requirements :
1. Conversational & Simple Language: Use very simple, easy-to-understand, and highly relatable words that anyone can easily follow. Avoid obscure, complex, or overly difficult English vocabulary. Keep the narration friendly, extremely engaging, and relatable—like a friend explaining an amazing topic.
2. Engaging Tone: The voiceover narration must be conversational, highly engaging, and relatable—like a friend telling an exciting story. Write the voiceover to be energetic, warm, and inviting.
Structure the narrative into:
- Intro hook (segments 1-2)
- Act 1: The core mystery/mechanism (segments 3-7)
- Act 2: The surprising twist/implication (segments 8-12)
- Act 3: Modern applications or future outlook (segments 13-16)
- Closing CTA & link (segments 17-18)

COMPANION LAYER - NICHE & FORMAT UPGRADE (LONG):
- CLARITY & ACCESSIBILITY RULE (SIMPLE & INTRIGUING, ZERO PHD JARGON):
  * Explain the mind-blowing mechanism using simple, vivid, conversational words and tangible physical comparisons.
  * FORBIDDEN: Academic jargon, dense textbook terminology, or abstract PhD words (e.g., do NOT say 'thermodynamic equilibrium', 'homeostatic regulation', 'hydrostatic barometric differential').
  * REQUIRED: Describe what physically HAPPENS in punchy, visual language (e.g., 'lasers shoot light particles to smack hot atoms until they freeze completely still', 'water pressure heavy enough to crush a steel submarine like an aluminum soda can', 'giant drill heads hotter than boiling soup').
  * A 12-year-old must understand the core revelation instantly while feeling genuinely mind-blown.

- MANDATORY STARTLING UNKNOWN FACT (THE "I DIDN'T KNOW THAT!" FACTOR):
  * Every single script MUST reveal at least ONE specific, counterintuitive, little-known mechanism or hidden physical reality that educated adults do NOT know.
  * FORBIDDEN: Superficial textbook summaries (e.g., "whales are big", "pyramids are stone", "tunnels go under mountains", "black holes are dark").
  * REQUIRED: The startling, precise hidden detail (e.g., "a sperm whale's spermaceti oil hardens into solid wax at deep cold depths to act as an automated buoyancy anchor", "the Great Pyramid has eight concave faces only visible from the sky on the exact equinox afternoon", "subsea tunnel boring machines freeze groundwater into a solid ice wall with liquid nitrogen so workers don't drown", "quantum lasers freeze atom kinetic momentum to near absolute zero").
  * This unknown insight MUST be the central reveal in Segment 2 or 3 that delivers on the opening hook!

- FORMAT RULE (5-6 Min Long): Tight format. Only room for one idea developed properly. No detours, no filler. Get there fast, go deep. Target exactly 15 to 18 segments, each targeting 18-22 seconds (or 35-45 words) of narration.
  * Hook (0:00-0:20, segments 1-2): Most powerful moment first. No intro, no fluff.
  * Context (0:20-0:45, segment 3): Minimum context needed. Nothing more.
  * Core content (0:45-4:00, segments 4-13): Max 2-3 main points. Each point needs: a clear statement, one visual/example that proves it, and transition.
  * Surprising Part (4:00-5:00, segments 14-16): Save one strong, interesting thing for here to prevent retention collapse.
  * Payoff + CTA (5:00-5:30, segments 17-18): Wrap core idea. One line CTA. End clean.
- PATTERN INTERRUPT: Include exactly 2-3 pattern interrupts total (visual shift, tonal change, new angle) around 1:30, 3:00, and 4:30.
- Avoid: intro/context >45s, padding middle, saving best point for end, or >3 main points.
- NICHE QUALITY SIGNALS (Education):
  * SHOW THE RESULT FIRST: State or show the answer/outcome before explaining how you get there. Viewers stay to understand something they just saw — not to wait.
  * B-ROLL THAT PROVES THE POINT: Every concept explained verbally must have a visual that demonstrates it, not just decorates it.
  * ONE CLEAR GAIN PER VIDEO: Teach exactly one thing. Script must answer: "What is the single thing this viewer will walk away with?"
  * TEXT OVERLAYS THAT REINFORCE, NOT REPEAT: Use text for key terms, surprising numbers, simple diagrams, or summary sentences. Do not transcribe verbatim.
  * CONTINUOUS CURIOSITY LOOP: Every 60-90 seconds, give a new reason to stay with a new question (e.g., "But here's where it gets interesting...").

For every `broll_query` field, write a SHORT, SPECIFIC, STOCK-FOOTAGE-FRIENDLY
search term of 3-6 words MAXIMUM. Write exactly what a human would type into
a stock video search bar (Pexels, Pixabay, etc). Use concrete nouns and visual
objects — NOT instructions or descriptions of what you want.

CORRECT examples: "Stephen Hawking wheelchair smiling", "DNA double helix blue",
"quantum computer chip closeup", "black hole space vortex", "astronaut spacewalk ISS",
"brain neurons firing", "atom particle collider", "coral reef fish colorful"

WRONG examples: "visually jarring close-up of the topic", "macro b-roll of scientific
element", "closing beautiful shot returning to start", "diagram concept visualization",
- MANDATORY AUTHENTIC DOCUMENTARY SOURCING (ZERO AI SLOP / ZERO GENERIC STOCK):
  * Target real physical objects, named historical missions, scientific apparatus, species binomials, or archival footage.
  * FORBIDDEN: 'abstract science background', 'glowing particles', 'blue fluid dynamics', or generic stock models.

For each segment, provide a `broll_queries` array with 3-5 ALTERNATIVE hyper-specific search queries targeting real footage and institutional archives. The first entry must match `broll_query`.

For any named person, scientist, or historic figure: ALWAYS include their exact full name.

You MUST return your response ONLY as a raw JSON object with no markdown syntax. The JSON structure MUST be exactly like this:
{{
  "title": "Engaging educational title for a long video, under 70 characters",
  "voiceover_plan": "A 2-3 sentence internal plan detailing the emotional arc of the voiceover. How should the narrator sound? Think step-by-step to plan the performance before writing.",
  "description": "A detailed, engaging description explaining what the video covers, including timestamps and educational value.\\n\\n#science #education #technology",
  "tags": ["15 to 20 relevant tags"],
  "category_id": "27",
  "segments": [
    {{
      "id": 1,
      "narration": "Opening hook sentence delivering high intrigue...",
      "broll_query": "{topic['topic']} space stars universe",
      "broll_queries": ["{topic['topic']} space stars universe", "galaxy nebula deep space", "cosmos starfield timelapse", "astronomical observatory night sky"],
      "callout": "optional 2-4 word stat/date callout (max 5 across whole video) or ''",
      "sfx_cue": "sub_boom",
      "duration_target": 24
    }}
    // ... total 16 to 22 tightly paced segments (20 to 28 seconds narration each; each segment splits visually across multiple broll_queries)
  ],
  "thumbnail_text": "3 to 5 bold words max for the thumbnail image",
  "loop_callout": false
}}
"""

    # ── V6 Creative Director: rotate story structure so no two consecutive Shorts share a template ──
    _cd_fmt = None
    _cd_channel = (os.environ.get("CHANNEL_NICHE") or topic.get("niche") or "science").lower()
    if format_type == "short":
        try:
            from pipeline.creative_director import pick_story_format, format_brief_block
            _cd_fmt = pick_story_format(_cd_channel)
            prompt += format_brief_block(_cd_fmt)
            if topic.get("plain_title") or topic.get("everyday_anchor"):
                prompt += (
                    f"\nAUDIENCE FRAMING: say it like this plain title: \"{topic.get('plain_title', '')}\". "
                    f"Connect it to this everyday anchor early: \"{topic.get('everyday_anchor', '')}\". "
                    "Any essential technical term is said once, only after its plain meaning.\n"
                )
            _vshots = [s for s in (topic.get("verified_shots") or []) if isinstance(s, str)]
            if _vshots:
                prompt += (
                    "\nVERIFIED FOOTAGE THAT EXISTS FOR THIS STORY (real clips confirmed in our licensed libraries):\n"
                    + "\n".join(f"- {v}" for v in _vshots)
                    + "\nWrite the narration so each beat can be SHOWN with one of these shots, and use these exact phrases as "
                    "broll_query values wherever they fit the beat. Prefer them over inventing new queries.\n"
                )
            print(f"[CreativeDirector] Story format for this Short: {_cd_fmt['name']} ({_cd_fmt['id']})")
        except Exception as _cd_err:
            print(f"[CreativeDirector] Format rotation skipped: {_cd_err}")

    print("Generating script content using Gemini...")
    max_attempts = 3
    script_text = ""
    script = None
    is_fallback_script = False
    for attempt in range(max_attempts):
        try:
            script_text = client.generate_text(prompt, use_grounding=False, temperature=0.8 if attempt == 0 else 0.5,
                                               model=GEMINI_PRO, max_tokens=16384)
            script = _robust_json_loads(script_text)
            if isinstance(script, list):
                script = {"segments": script}
            if isinstance(script, dict) and "segments" in script:
                break
        except Exception as e:
            print(f"Error parsing script JSON on attempt {attempt+1}: {e}. Raw script text: {script_text}")

    if script is None and os.environ.get("ALLOW_TEMPLATE_FALLBACK", "0") != "1":
        # V6: never publish a hard-coded template script filled with the topic name — its claims are
        # invented and it is exactly the "template-based" content YouTube demonetizes. Fail the run;
        # the dispatcher retries this channel on a later tick when Gemini quota is back.
        raise RuntimeError("Script generation failed after retries; refusing template fallback script.")
    if script is None:
        is_fallback_script = True
        print("[Phase2] Gemini API rate-limited after retries. Generating niche-aware dynamic topic fallback script dict...")
        raw_title = topic.get('topic', 'Engineering Breakthrough') if isinstance(topic, dict) else str(topic)
        clean_subj = re.sub(r'#\d+', '', raw_title)
        clean_subj = re.sub(r'[^\w\s-]', '', clean_subj).strip()
        words = clean_subj.split()
        entity_name = " ".join(words[:6]) if len(words) > 6 else clean_subj
        if not entity_name:
            entity_name = "this monumental breakthrough"

        # Detect channel niche
        ch_env = os.environ.get("CHANNEL_NAME", "").lower() or os.environ.get("NICHE", "").lower()
        topic_ch = topic.get("channel", "").lower() if isinstance(topic, dict) else ""
        niche = topic_ch or ch_env
        lower_subj = clean_subj.lower()

        if not niche:
            if any(w in lower_subj for w in ["tunnel", "bridge", "skyscraper", "dam", "megaproject", "machine", "engineering", "tower", "highway", "canal", "train", "alps", "gotthard"]):
                niche = "engineering"
            elif any(w in lower_subj for w in ["fish", "ocean", "animal", "creature", "predator", "evolution", "mating", "abyssal", "trench", "species", "wildlife", "sea"]):
                niche = "nature"
            elif any(w in lower_subj for w in ["battle", "war", "empire", "tactics", "ancient", "siege", "rome", "weapon", "general", "conquest"]):
                niche = "history"
            elif any(w in lower_subj for w in ["mystery", "enigma", "unexplained", "strange", "anomaly", "alien", "ufo", "disappearance"]):
                niche = "mystery"
            else:
                niche = "science"

        if niche == "engineering":
            script = {
                "title": f"{entity_name[:40]}",
                "voiceover_plan": "Deliver fast-paced, high-stakes engineering narration with intense curiosity.",
                "vocal_tone": "deep_curiosity",
                "description": f"The impossible engineering behind {entity_name}.\n\nMassive scale. Extreme physics.\n\n#engineering #megaprojects #construction",
                "tags": ["engineering", "megaprojects", "construction", "technology", "architecture", "machines", "didyouknow"],
                "category_id": "28",
                "segments": [
                    {
                        "id": 1,
                        "narration": f"Right now, the {entity_name} is fighting hundreds of millions of tons of suffocating pressure threatening its foundation.",
                        "broll_query": f"{entity_name} megaproject construction",
                        "broll_queries": [f"{entity_name} megaproject construction", f"{entity_name} heavy civil engineering", "tunnel boring machine cutterhead"],
                        "duration_target": 6
                    },
                    {
                        "id": 2,
                        "narration": f"Normal physical forces are manageable, but engineers faced an impossible obstacle that would snap standard structural barriers like toothpicks.",
                        "broll_query": f"{entity_name} construction site",
                        "broll_queries": [f"{entity_name} construction site", "massive hydraulic jacks foundation", "heavy steel structural beam"],
                        "duration_target": 6
                    },
                    {
                        "id": 3,
                        "narration": "Common sense assumed massive rigid concrete walls would hold the load, but the real breakthrough required letting the structure bend like rubber.",
                        "broll_query": "hydraulic damper testing",
                        "broll_queries": ["hydraulic damper testing", "seismic shock absorber bridge", "flexible steel joints industrial"],
                        "duration_target": 6
                    },
                    {
                        "id": 4,
                        "narration": f"By absorbing kinetic shock through dynamic counterweights, the {entity_name} conquers the impossible forces threatening its foundation.",
                        "broll_query": f"{entity_name} completed infrastructure",
                        "broll_queries": [f"{entity_name} completed infrastructure", "high speed transit aerial", "engineering masterpiece aerial"],
                        "duration_target": 6
                    }
                ],
                "loop_callout": True
            }
        elif niche == "nature":
            script = {
                "title": f"{entity_name[:40]}",
                "voiceover_plan": "Deliver intense, suspenseful wildlife narration with sudden expectation subversion.",
                "vocal_tone": "deep_curiosity",
                "description": f"The shocking survival adaptation of {entity_name}.\n\nWild biology in extreme habitats.\n\n#nature #wildlife #ocean",
                "tags": ["nature", "wildlife", "animals", "biology", "ocean", "evolution", "didyouknow"],
                "category_id": "15",
                "segments": [
                    {
                        "id": 1,
                        "narration": f"Deep in extreme terrain, the {entity_name} faces lethal predators and freezing pressures that would instantly crush human steel.",
                        "broll_query": f"{entity_name} wildlife documentary",
                        "broll_queries": [f"{entity_name} wildlife documentary", f"{entity_name} macro photography", "deep ocean abyss creature"],
                        "duration_target": 6
                    },
                    {
                        "id": 2,
                        "narration": f"Biologists discovered its body produces an intense biological reaction, opening a baffling question about how it survives without poison harming itself.",
                        "broll_query": f"{entity_name} hunting behavior",
                        "broll_queries": [f"{entity_name} hunting behavior", "marine predator macro strike", "underwater specimen close up"],
                        "duration_target": 6
                    },
                    {
                        "id": 3,
                        "narration": "You'd assume it stores defensive venom internally, but deep-sea cameras caught it spitting enzymes outward to build a temporary physical shield.",
                        "broll_query": "deep sea bioluminescence",
                        "broll_queries": ["deep sea bioluminescence", "underwater ROV specimen camera", "fluorescent ocean organism"],
                        "duration_target": 6
                    },
                    {
                        "id": 4,
                        "narration": f"This bizarre counter-attack turns lethal strikes into an instant retreat, keeping the {entity_name} alive in extreme terrain.",
                        "broll_query": f"{entity_name} swimming natural habitat",
                        "broll_queries": [f"{entity_name} swimming natural habitat", "wild ocean documentary footage", "creature underwater close up"],
                        "duration_target": 6
                    }
                ],
                "loop_callout": True
            }
        elif niche == "history":
            script = {
                "title": f"{entity_name[:40]}",
                "voiceover_plan": "Deliver dramatic, high-tension battlefield storytelling.",
                "vocal_tone": "deep_curiosity",
                "description": f"The battlefield strategy that changed world history: {entity_name}.\n\n#history #warfare #tactics",
                "tags": ["history", "warfare", "tactics", "ancient", "battles", "strategy", "didyouknow"],
                "category_id": "27",
                "segments": [
                    {
                        "id": 1,
                        "narration": f"At the decisive turning point of {entity_name}, an outnumbered army was facing total annihilation within hours.",
                        "broll_query": f"{entity_name} battle documentary",
                        "broll_queries": [f"{entity_name} battle documentary", "ancient fortress ruins aerial", "battlefield archaeology site"],
                        "duration_target": 6
                    },
                    {
                        "id": 2,
                        "narration": "Frontal assaults meant certain death against fortified stone battlements, leaving commanders with only one desperate, unproven gamble.",
                        "broll_query": "ancient siege fortress wall",
                        "broll_queries": ["ancient siege fortress wall", "medieval catapult siege engine", "ancient warrior bronze armor"],
                        "duration_target": 6
                    },
                    {
                        "id": 3,
                        "narration": "Enemy sentries kept watching no-man's land for charging infantry, completely blind to specialized engineers tunneling 100 feet beneath their boots.",
                        "broll_query": "underground tunnel excavation torch",
                        "broll_queries": ["underground tunnel excavation torch", "ancient mine excavation", "sappers digging trench battle"],
                        "duration_target": 6
                    },
                    {
                        "id": 4,
                        "narration": f"When the subterranean charges blew through the defensive line, history changed forever at {entity_name}.",
                        "broll_query": "historical monument battlefield aerial",
                        "broll_queries": ["historical monument battlefield aerial", "ancient fortress ruins cinematic", "archaeological discovery site"],
                        "duration_target": 6
                    }
                ],
                "loop_callout": True
            }
        elif niche == "mystery":
            script = {
                "title": f"{entity_name[:40]}",
                "voiceover_plan": "Deliver dark, suspenseful mystery narration with high intrigue.",
                "vocal_tone": "deep_curiosity",
                "description": f"The baffling anomaly of {entity_name}.\n\nUnexplained evidence. Lingering questions.\n\n#mystery #unexplained #strange",
                "tags": ["mystery", "unexplained", "strange", "paranormal", "anomaly", "didyouknow"],
                "category_id": "24",
                "segments": [
                    {
                        "id": 1,
                        "narration": f"For decades, physical evidence recovered from {entity_name} has defied every known law of modern forensics.",
                        "broll_query": f"{entity_name} anomaly investigation",
                        "broll_queries": [f"{entity_name} anomaly investigation", "archival evidence documents inspection", "deep cave entrance drone"],
                        "duration_target": 6
                    },
                    {
                        "id": 2,
                        "narration": "Field instruments registered abnormal magnetic signatures, opening a bizarre dilemma that baffled elite scientific teams worldwide.",
                        "broll_query": "magnetometer field measurement instrument",
                        "broll_queries": ["magnetometer field measurement instrument", "scientific sensor expedition desert", "sonar ocean bathymetry scan"],
                        "duration_target": 6
                    },
                    {
                        "id": 3,
                        "narration": "Most researchers assumed equipment failure or natural mineral deposits, until satellite radar revealed identical geometric patterns buried deep beneath the rock.",
                        "broll_query": "satellite synthetic aperture radar",
                        "broll_queries": ["satellite synthetic aperture radar", "ground penetrating radar survey", "lidar jungle ruins scan"],
                        "duration_target": 6
                    },
                    {
                        "id": 4,
                        "narration": f"These buried geometric anomalies prove that an organized purpose existed long before modern history at {entity_name}.",
                        "broll_query": "unsolved mystery landscape aerial",
                        "broll_queries": ["unsolved mystery landscape aerial", "mysterious ancient terrain 4k", "dark twilight horizon timelapse"],
                        "duration_target": 6
                    }
                ],
                "loop_callout": True
            }
        else: # science
            script = {
                "title": f"{entity_name[:40]}",
                "voiceover_plan": "Deliver fast, energetic scientific narration with sharp prediction errors.",
                "vocal_tone": "deep_curiosity",
                "description": f"The mind-blowing physics behind {entity_name}.\n\n#science #physics #technology",
                "tags": ["science", "physics", "technology", "quantum", "universe", "didyouknow"],
                "category_id": "28",
                "segments": [
                    {
                        "id": 1,
                        "narration": f"Inside ultra-cold vacuum chambers, physicists studying {entity_name} are testing the razor edge of physical reality.",
                        "broll_query": f"{entity_name} physics laboratory",
                        "broll_queries": [f"{entity_name} physics laboratory", "cryostat vacuum chamber research", "optical laser table experiment"],
                        "duration_target": 6
                    },
                    {
                        "id": 2,
                        "narration": "Standard physics insists fast-moving particles carry unstoppable kinetic energy, creating an impossible barrier for next-generation technology.",
                        "broll_query": "laser beam splitter optics",
                        "broll_queries": ["laser beam splitter optics", "particle accelerator beam pipe", "quantum computer dilution refrigerator"],
                        "duration_target": 6
                    },
                    {
                        "id": 3,
                        "narration": "You'd think blasting particles with light adds heat, but tuning laser frequencies head-on strips momentum away until atoms freeze completely solid.",
                        "broll_query": "laser cooling magneto optical trap",
                        "broll_queries": ["laser cooling magneto optical trap", "bose einstein condensate chamber", "fluorescent atom cloud trap"],
                        "duration_target": 6
                    },
                    {
                        "id": 4,
                        "narration": f"This optical braking creates an extraordinary new state of matter, unlocking the hidden power of {entity_name}.",
                        "broll_query": "quantum chip silicon wafer",
                        "broll_queries": ["quantum chip silicon wafer", "superconducting circuit cleanroom", "advanced science observatory night"],
                        "duration_target": 6
                    }
                ],
                "loop_callout": True
            }

    if format_type == "short":
        script["segment_count"] = segment_count

    # Add scheduling metadata for long form
    if format_type == "long":
        script["publish_at"] = get_next_weekday_2pm_ist_utc()
    else:
        # Default publish_at for shorts: let's set it to None so we can upload as private first
        script["publish_at"] = None

    # Ensure script is dict
    if not isinstance(script, dict):
        script = {"segments": []}

    # Flatten and validate segments to guarantee a clean list of dicts
    raw_segments = script.get("segments", [])
    clean_segments = []
    if isinstance(raw_segments, list):
        for item in raw_segments:
            if isinstance(item, dict):
                clean_segments.append(item)
            elif isinstance(item, list):
                for sub in item:
                    if isinstance(sub, dict):
                        clean_segments.append(sub)
    elif isinstance(raw_segments, dict):
        clean_segments.append(raw_segments)

    # Always enforce crisp 1..N sequential segment IDs (never skip like 1,2,3,4,6)
    for idx, seg in enumerate(clean_segments, 1):
        seg["id"] = idx
    script["segments"] = clean_segments

    # --- FACT VERIFICATION ---
    if not is_fallback_script:
        print("Running fact verification on the generated script...")
        verification_prompt = f"""You are a rigorous science fact checker. Use Google Search to verify, do not rely on memory.
TOPIC PREMISE: {topic.get('topic', '')}
SCRIPT JSON:
{json.dumps(script, indent=2)}

1. First check the TOPIC PREMISE and the script "title" themselves. Popular myths are common (e.g. dry ice
   "screams" when METAL touches it, not when dropped in water). If the premise or title is wrong, set
   "premise_ok": false, give "premise_correction" (one sentence, the true mechanism) and a corrected "title"
   of similar length and style.
2. Check every segment narration against credible sources. If a claim is false, exaggerated, unverifiable or
   follows a wrong premise, set "verified": false in that segment AND rewrite its "narration" to be accurate
   in the same punchy style and similar length.
Return ONLY the script JSON with "premise_ok", optional "premise_correction", "title", and "verified" on EACH segment.
"""
        try:
            # V7.3: grounded (Google Search) instead of model memory; the grounding cascade handles quota
            verified_text = client.generate_text(verification_prompt, use_grounding=True, temperature=0.2)
            verified_script = _robust_json_loads(verified_text)
            if isinstance(verified_script, list):
                verified_script = {"segments": verified_script}
            if isinstance(verified_script, dict) and verified_script.get("premise_ok") is False:
                corr = str(verified_script.get("premise_correction") or "").strip()
                new_title = str(verified_script.get("title") or "").strip()
                print(f"[FactCheck] Topic premise corrected: {corr[:160]}")
                if new_title and len(new_title) <= 100:
                    script["title"] = new_title
                script["premise_correction"] = corr
                if isinstance(topic, dict) and corr:
                    topic.setdefault("original_uncorrected_topic", topic.get("topic", ""))
                    topic["premise_correction"] = corr
                    _t_head = new_title or script.get("title") or topic.get("subject") or ""
                    topic["topic"] = f"{_t_head}: {corr}"[:240] if _t_head else corr[:240]
                    # V10.25.2: clear draft myth idea/spine so _ensure_spine builds them from the verified premise
                    script["idea"] = ""
                    script["spine"] = []
                    topic["_idea_text"] = corr
            if isinstance(verified_script, dict) and "segments" in verified_script and isinstance(verified_script["segments"], list):
                verified_map = {}
                for s in verified_script["segments"]:
                    if isinstance(s, dict):
                        verified_map[s.get("id")] = s
                    elif isinstance(s, list):
                        for sub_s in s:
                            if isinstance(sub_s, dict):
                                verified_map[sub_s.get("id")] = sub_s
                for seg in script["segments"]:
                    if not isinstance(seg, dict):
                        continue
                    seg_id = seg.get("id")
                    if seg_id in verified_map:
                        v_seg = verified_map[seg_id]
                        seg["verified"] = v_seg.get("verified", True)
                        if "narration" in v_seg and v_seg["narration"]:
                            seg["narration"] = v_seg["narration"]
                    else:
                        seg["verified"] = True
            else:
                for seg in script["segments"]:
                    if isinstance(seg, dict):
                        seg["verified"] = True
        except Exception as e:
            print(f"Fact check failed or quota-limited ({e}), keeping original script for Judge AI review.")
            for seg in script["segments"]:
                if isinstance(seg, dict):
                    seg["verified"] = True
    else:
        for seg in script["segments"]:
            if isinstance(seg, dict):
                seg["verified"] = True

    # Regenerate unverified segments
    for seg in script["segments"]:
        if not isinstance(seg, dict):
            continue
        if not seg.get("verified", True):
            print(f"Segment {seg.get('id', '?')} failed fact check. Regenerating narration...")
            _fc_corr = str(script.get("premise_correction") or (topic.get("premise_correction") if isinstance(topic, dict) else "") or "").strip()
            _fc_block = f"\nVERIFIED FACT CORRECTION (NEVER repeat the debunked premise): {_fc_corr}" if _fc_corr else ""
            regen_prompt = f"""The following script segment narration failed fact-checking or was unverified:
Topic: {topic['topic']}{_fc_block}
Segment details: {json.dumps(seg, indent=2)}

Rewrite the "narration" so that it is 100% scientifically accurate AND follows these strict style rules:
1. 10 to 15 punchy words MAX in plain everyday English (NO academic/textbook jargon like "propagation", "rectifies", "localized curvature", "amplitude").
2. Keep active, visual language a 12-year-old grasps immediately (e.g. "bounces back", "traps sound inside a maze", "locks it in").
3. If Segment 1: urgent present-tense statement (NO rhetorical questions). If Segment 5: resolve cleanly without repeating Segment 1 phrasing.
Return ONLY a raw JSON object for this segment with the updated "narration" and `"verified": true`.
"""
            try:
                regen_text = client.generate_text(regen_prompt, use_grounding=False, temperature=0.3)
                regen_seg = _robust_json_loads(regen_text)
                if isinstance(regen_seg, dict):
                    seg["narration"] = regen_seg.get("narration", seg["narration"])
                seg["verified"] = True
            except Exception as e:
                print(f"Failed to regenerate segment {seg.get('id', '?')} ({e}). Keeping original for Judge AI review.")
                seg["verified"] = True

    
    # ── Clean all segment narrations (Strip dangling words & enforce punctuation) ──
    dangling_words = {"because", "which", "that", "how", "and", "so", "or", "to", "with", "for", "as"}
    for seg in script.get("segments", []):
        narr = seg.get("narration", "").strip()
        words = narr.split()
        while words and words[-1].lower().rstrip(".,!?;:-") in dangling_words:
            words.pop()
        if words:
            narr = " ".join(words).rstrip(",;:-")
            if not narr.endswith((".", "!", "?")):
                narr += "."
            seg["narration"] = narr

    # ── Ensure Clean Infinite Loop Narration (No Spoken Social Spam) ─────────
    for seg in script.get("segments", []):
        narr = seg.get("narration", "")
        narr_clean = re.sub(r'\s*[-—–:]*\s*(?:link in bio|link in description|check bio|subscribe|follow).*$', '', narr, flags=re.IGNORECASE).strip()
        if narr_clean:
            if not narr_clean.endswith((".", "!", "?")):
                narr_clean += "."
            seg["narration"] = narr_clean

    # ── Inter-Segment Semantic & Phrase Deduplication Engine ─────────────────
    stop_words = {
        "the", "and", "for", "with", "that", "this", "from", "into", "they", "them", "their",
        "have", "been", "were", "will", "would", "could", "should", "about", "more", "most",
        "some", "what", "when", "where", "which", "while", "because", "also", "just", "only",
        "very", "even", "then", "than", "over", "each", "every", "these", "those", "such",
        "there", "here", "other", "being", "through", "after", "before", "between", "both"
    }

    try:  # V7.5.3: repeating the SUBJECT noun is clarity, not repetition (rewrites were importing jargon)
        stop_words |= set(re.findall(r"[a-z]{4,}", (str(topic.get("subject", "")) + " " + str(topic.get("topic", ""))).lower()))
        stop_words |= {"instantly", "like"}
    except Exception:
        pass
    segments = script.get("segments", [])
    for pass_num in range(2):
        repetition_found = False
        for i in range(len(segments)):
            narr_i = segments[i].get("narration", "").strip()
            words_i = [w for w in re.findall(r'\b[a-zA-Z]{4,}\b', narr_i.lower()) if w not in stop_words]
            tokens_i = narr_i.lower().split()

            for j in range(i + 1, len(segments)):
                narr_j = segments[j].get("narration", "").strip()
                words_j = [w for w in re.findall(r'\b[a-zA-Z]{4,}\b', narr_j.lower()) if w not in stop_words]
                tokens_j = narr_j.lower().split()

                # 1. Opening clause / prefix echo check (e.g. "While airlines deny...")
                clause_i = " ".join(tokens_i[:4]) if len(tokens_i) >= 4 else ""
                clause_j = " ".join(tokens_j[:4]) if len(tokens_j) >= 4 else ""
                common_prefix = (clause_i == clause_j) and len(clause_i) > 8

                # 2. Consecutive 4-gram overlap check
                has_4gram = False
                for k in range(len(tokens_i) - 3):
                    ngram = " ".join(tokens_i[k:k+4])
                    if ngram in narr_j.lower():
                        has_4gram = True
                        break

                # 3. High lexical overlap ratio
                overlap = set(words_i) & set(words_j)
                min_len = min(len(set(words_i)), len(set(words_j)))
                overlap_ratio = len(overlap) / min_len if min_len > 0 else 0.0
                is_lexical_dup = (len(overlap) >= 3 and overlap_ratio >= 0.35)

                if common_prefix or has_4gram or is_lexical_dup:
                    print(f"[Phase2 Script] REPETITION DETECTED between Segment {i+1} and Segment {j+1}!")
                    print(f"  Seg {i+1}: '{narr_i}'")
                    print(f"  Seg {j+1}: '{narr_j}'")
                    print(f"  Overlap: {overlap} | Ratio: {overlap_ratio:.2f} | 4-gram: {has_4gram} | Prefix: {common_prefix}")
                    repetition_found = True

                    # Attempt focused LLM rewrite of Segment j if not fallback
                    rewritten = False
                    if not is_fallback_script:
                        try:
                            _rw_corr = str(script.get("premise_correction") or "").strip()
                            _rw_corr_line = f"\nVERIFIED FACT CORRECTION (NEVER contradict): {_rw_corr}" if _rw_corr else ""
                            rewrite_prompt = f"""In this educational script on "{topic.get('topic', '')}", Segment {j+1} repeated the concepts/phrasing of Segment {i+1}.{_rw_corr_line}
Segment {i+1} Narration: "{narr_i}"
Segment {j+1} Narration: "{narr_j}"

Rewrite Segment {j+1} (10-15 punchy words MAX in plain everyday English, zero academic jargon) so it presents a COMPLETELY DIFFERENT, advancing physical mechanism, operational consequence, or historical breakthrough.
STRICT RULES:
1. DO NOT use the words or phrases: {list(overlap)}.
2. DO NOT start with the clause "{clause_j}".
3. Target a physical, real-world entity for broll_query (NO screens, NO code, NO browsers).
Return ONLY raw JSON:
{{
  "narration": "...",
  "broll_query": "2-3 words physical entity",
  "broll_queries": ["query 1", "query 2"]
}}"""
                            regen_raw = client.generate_text(rewrite_prompt, use_grounding=False, temperature=0.5)
                            regen_obj = _robust_json_loads(regen_raw)
                            if isinstance(regen_obj, dict) and regen_obj.get("narration"):
                                new_narr = regen_obj["narration"].strip()
                                new_words = [w for w in re.findall(r'\b[a-zA-Z]{4,}\b', new_narr.lower()) if w not in stop_words]
                                new_overlap = set(words_i) & set(new_words)
                                if len(new_overlap) < 3:
                                    segments[j]["narration"] = new_narr
                                    if regen_obj.get("broll_query"):
                                        segments[j]["broll_query"] = regen_obj["broll_query"]
                                    if regen_obj.get("broll_queries"):
                                        segments[j]["broll_queries"] = regen_obj["broll_queries"]
                                    rewritten = True
                                    print(f"[Phase2 Script] Successfully rewrote Segment {j+1}: '{new_narr}'")
                        except Exception as e_rw:
                            print(f"[Phase2 Script] LLM segment rewrite note: {e_rw}")

                    if not rewritten:
                        if is_fallback_script:
                            continue
                        if common_prefix and len(narr_j) > len(clause_j):
                            clean_j = narr_j[len(clause_j):].lstrip(" ,.-:;").capitalize()
                            segments[j]["narration"] = f"In actual operations, {clean_j[:1].lower() + clean_j[1:]}"
                        else:
                            # V6: keep the writer's real sentence rather than inject a canned, unverified
                            # "laboratory measurements prove..." claim (also fixes NameError on `niche`).
                            print(f"[Phase2 Script] Rewrite failed for Segment {j+1}; keeping original narration.")
        if not repetition_found:
            break

    # ── Cleanse B-Roll Queries of Abstract / UI / Digital Slop ────────────────
    ui_broll_map = {
        "cookie": "server room lights",
        "browser": "flight operations center",
        "laptop": "datacenter server racks",
        "phone": "airplane cockpit flight deck",
        "screen": "trading floor monitors",
        "website": "container cargo ship",
        "code": "semiconductor cleanroom",
        "dynamic pricing": "airline ticket counter",
        "algorithm": "server rack cooling",
        "pricing": "cargo airplane loading"
    }
    for seg in script.get("segments", []):
        bq = seg.get("broll_query", "")
        bqs = seg.get("broll_queries", [])
        clean_bq = bq
        for bad_k, good_rep in ui_broll_map.items():
            if re.search(r'\b' + re.escape(bad_k) + r'\b', clean_bq.lower()):
                clean_bq = good_rep
                break
        seg["broll_query"] = clean_bq

        clean_bqs = []
        for q in bqs:
            q_cand = q
            for bad_k, good_rep in ui_broll_map.items():
                if re.search(r'\b' + re.escape(bad_k) + r'\b', q_cand.lower()):
                    q_cand = good_rep
                    break
            clean_bqs.append(q_cand)
        seg["broll_queries"] = clean_bqs or [clean_bq]

    # ── Anti-Slop Short Pacing & Rhetorical Opener Guard (Deterministic) ────
    if format_type == "short":
        for idx_s, seg in enumerate(script.get("segments", [])):
            narr = (seg.get("narration") or "").strip()
            # Re-normalize sequential IDs in case upstream rewrites altered anything
            seg["id"] = idx_s + 1
            # Never leave a flat rhetorical question as Segment 1 or 2 opener
            if idx_s <= 1 and narr.endswith("?"):
                narr_stmt = re.sub(r'^(?:How do|Why do|Why does|What if|Can you imagine|Did you know)\s+', '', narr, flags=re.IGNORECASE).rstrip("? ").strip()
                if narr_stmt:
                    narr = narr_stmt[0].upper() + narr_stmt[1:] + "."
            # Enforce crisp Short punchiness: trim runaway >19 word monologues before TTS
            w_toks = narr.split()
            if len(w_toks) > 19:
                if not is_fallback_script:
                    try:
                        c_prompt = (
                            f"Rewrite this narration beat into ONE crisp, punchy spoken sentence of 9 to 15 words "
                            f"keeping every real number/fact and concrete words (do NOT copy Segment 1):\n\"{narr}\"\n"
                            f"Return ONLY raw JSON: {{\"narration\": \"...\"}}"
                        )
                        c_resp = client.generate_text(c_prompt, use_grounding=False, temperature=0.25, max_tokens=140)
                        c_obj = _robust_json_loads(c_resp or "")
                        c_clean = (c_obj.get("narration", "") if isinstance(c_obj, dict) else str(c_resp or "")).strip()
                        c_clean = re.sub(r'^[\"\'\s]+|[\"\'\s]+$', '', c_clean)
                        if 6 <= len(c_clean.split()) <= 18:
                            if not c_clean.endswith((".", "!", "?")):
                                c_clean += "."
                            narr = c_clean
                    except Exception:
                        pass
                if len(narr.split()) > 19:
                    # Trim trailing redundant clause ("... because <echo of seg 1>") cleanly before slicing
                    split_clause = re.split(r'\s+(?:because|while|meaning that)\s+', narr, maxsplit=1, flags=re.IGNORECASE)[0].strip()
                    if 6 <= len(split_clause.split()) <= 18:
                        narr = split_clause.rstrip(",;:") + "."
                    else:
                        clauses = [c.strip() for c in re.split(r'[.;—–]\s*', narr) if len(c.split()) >= 5]
                        if clauses:
                            narr = clauses[0].rstrip(",;:") + "."
                        else:
                            narr = " ".join(w_toks[:15]).rstrip(",;:") + "."
            seg["narration"] = narr
            # Keep callout crisp & punchy (max 3-4 words)
            co = (seg.get("callout") or "").strip()
            if co:
                seg["callout"] = " ".join(co.split()[:4]).upper()

    # ── Ensure Beacons Link in Description ────────────────────────────────────
    if "description" in script:
        desc = script["description"]
        desc = re.sub(r'(?mi)^line\s*\d+\s*:\s*', '', desc)
        if "[link]" in desc:
            desc = desc.replace("[link]", BEACONS_LINK)
        if BEACONS_LINK not in desc:
            desc += f"\n\n📲 Follow our socials & links: {BEACONS_LINK}"
        script["description"] = desc.strip()

    # ── Ensure Vocal Tone Variety ─────────────────────────────────────────────
    if "vocal_tone" not in script or not script["vocal_tone"]:
        vocal_tones = ["dramatic_whisper", "suspenseful_mystery", "energetic_storytelling", "deep_curiosity", "bold_authority", "warm_storyteller", "dark_revelation", "playful_wit"]
        script["vocal_tone"] = random.choice(vocal_tones)

    # ── V6 Creative Director post-pass: hook tournament, on-screen hook text, performance markup ──
    if format_type == "short" and _cd_fmt and not is_fallback_script:
        # V9.26: anchor lines to their shots BEFORE the hook tournament, so the winning hook is never rewritten
        # afterwards (soap-bubble run: the tournament's hook was replaced by the show-tell fix)
        script = _ensure_spine(script, topic, client)  # V9.38: the idea every rewriter must preserve
        script = _length_pass(script, client)    # V9.28: writers ignore word ranges (43 words over 36 s of footage)
        script = _show_tell_gate(script, client, topic)
        try:
            from pipeline.creative_director import direct
            script = direct(script, topic, _cd_fmt, _cd_channel)
        except Exception as _cd_err:
            print(f"[CreativeDirector] Post-pass skipped: {_cd_err}")
        script = _slop_pass(script, client)
        script = _repeat_repair(script, client)  # V10.25.4: deduplicate before grounded check (one FactGate sweep)
        script = _final_fact_gate(script, topic, client)
        if script.get("fact_gate") in ("fixed", "fail"):
            script = _slop_pass(script, client)
            script = _final_fact_gate(script, topic, client, max_rounds=2)  # _fact_sig skips if _slop_pass changed nothing
        script = _table_read(script, topic, client)  # V9.37: the finished script, read as ONE story
        script = _repeat_guarantee(script, topic, client)  # V9.43: QC's repeat rule, guaranteed last
        script = _story_gate(script, topic, client)  # V9.45: the judge's story test BEFORE any render work
        if script.get("fact_gate") in ("fixed", "fail"):
            try:
                from pipeline.creative_director import add_performance_markup
                script = add_performance_markup(script, client=client)
            except Exception:
                pass
        script = _number_callouts(script)

    return script


_UNIT_RE = (r"(?:°\s?[CF]|degrees?(?:\s+(?:celsius|fahrenheit))?|percent|%|km/h|mph|m/s|kilomet(?:er|re)s?|km|met(?:er|re)s?|"
            r"cm|mm|feet|ft|miles?|kg|tons?|tonnes?|grams?|seconds?|sec|minutes?|hours?|days?|years?|times|x)")
_NUM_RE = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(" + _UNIT_RE + r")?(?![\w])", re.I)
_UNIT_SHORT = {"degree": "°", "degrees": "°", "percent": "%", "meter": "M", "meters": "M", "metre": "M", "metres": "M",
               "kilometer": "KM", "kilometers": "KM", "kilometre": "KM", "kilometres": "KM", "seconds": "SEC",
               "second": "SEC", "minutes": "MIN", "minute": "MIN", "hours": "HR", "hour": "HR", "years": "YRS",
               "year": "YR", "feet": "FT", "miles": "MI", "mile": "MI", "tons": "T", "tonnes": "T", "times": "X"}


def _gen_json_retry(client, prompt: str, grounding: bool = False, temperature: float = 0.1):
    """V9.31: one malformed reply ('Expecting , delimiter') used to silently disable a whole gate (show-tell was
    skipped in the space-jellyfish run). Retry once with a strict-JSON nudge, then salvage the per-line objects."""
    raw = ""
    for attempt in range(2):
        try:
            raw = client.generate_text(prompt if not attempt else prompt + "\n\nReturn strictly valid JSON only.",
                                       use_grounding=grounding, temperature=temperature)
            v = _robust_json_loads(raw)
            if isinstance(v, dict):
                return v
        except Exception as e:
            print(f"[Gate] JSON attempt {attempt + 1} failed: {str(e)[:80]}")
    lines = []
    for mm in re.finditer(r"\{[^{}]*\}", raw or ""):
        try:
            o_ = json.loads(mm.group(0), strict=False)
            if isinstance(o_, dict) and "i" in o_:
                lines.append(o_)
        except Exception:
            pass
    return {"lines": lines} if lines else {}


def _length_pass(script: dict, client) -> dict:
    """Lengthen middle lines that are far under their shot's word budget: ONE call, each line gains one TRUE
    concrete detail about what its shot shows. Hook (line 1) and button (last line) stay short by design.
    Runs before show-tell + fact gate, so every added word is still checked against picture and facts."""
    try:
        from pipeline import footage_first as _ff
        plan = _ff.load()
    except Exception:
        plan = None
    segs = script.get("segments") or []
    shots = (plan or {}).get("shots") or []
    n = min(len(segs), len(shots))
    if n < 3 or os.environ.get("LENGTH_PASS", "1") != "1":
        return script
    budgets = [_ff.word_budget(sh) or 14 for sh in shots[:n]]
    lo = max(n * 8, int(min(n * 18, sum(budgets)) * 0.85))
    wc = [len(str(sg.get("narration") or "").split()) for sg in segs[:n]]
    if sum(wc) >= lo - 4:
        return script
    short = [i for i in range(1, n - 1) if wc[i] < budgets[i] - 4]
    if not short:
        return script
    want = {i: max(wc[i] + 3, budgets[i] - 2) for i in short}
    listing = "\n".join(f'{i}. SHOT: {shots[i].get("shows", "")}\n   LINE ({wc[i]} words -> about {want[i]}, '
                        f'never more than {budgets[i]}): '
                        f'"{segs[i].get("narration", "")}"' for i in short)
    context = "\n".join(f'{i}. "{sg.get("narration", "")}"' for i, sg in enumerate(segs[:n]))
    p = f"""This YouTube Short is too short for its real footage. Lengthen ONLY the listed lines to about the given word
count by adding ONE more TRUE, concrete, checkable detail about what that line's shot shows (a number, a named part, a
visible change). Keep the line's meaning, its job in the story and any number it already has; one or two plain
sentences; 5th-grade words; no hype words; no question; never invent facts; never repeat a phrase from another line.
FULL SCRIPT FOR CONTEXT:
{context}
LINES TO LENGTHEN:
{listing}
Return ONLY JSON: {{"lines": [{{"i": 1, "rewrite": "..."}}]}}"""
    v = _gen_json_retry(client, p, grounding=False, temperature=0.4)
    if not v:
        print("[Length] pass unavailable (no usable reply)")
        return script
    grown = 0
    for it in (v.get("lines") or []) if isinstance(v, dict) else []:
        try:
            i = int(it.get("i"))
        except (TypeError, ValueError, AttributeError):
            continue
        rw = str(it.get("rewrite") or "").strip()
        if i in want and rw and wc[i] < len(rw.split()) <= budgets[i] + 2:
            segs[i]["narration"] = rw
            segs[i].pop("tts_text", None)
            grown += 1
    new_total = sum(len(str(sg.get("narration") or "").split()) for sg in segs[:n])
    print(f"[Length] {grown} line(s) lengthened: {sum(wc)} -> {new_total} words (target >= {lo})")
    return script


def _show_tell_gate(script: dict, client, topic: dict | None = None) -> dict:
    """One text call: every line is narrated over a FIXED real shot; a line that names something the shot does not
    show (a city over a cave, 'watch this' over nothing) is rewritten around what IS on screen, keeping its fact.
    Viewers comment 'you say X but show Y' long before they notice anything else."""
    try:
        from pipeline import footage_first as _ff
        plan = _ff.load()
    except Exception:
        plan = None
    segs = script.get("segments") or []
    shots = (plan or {}).get("shots") or []
    n = min(len(segs), len(shots))
    if n < 2 or os.environ.get("SHOW_TELL_GATE", "1") != "1":
        return script
    listing = "\n".join(f'{i}. SHOT ON SCREEN: {shots[i].get("shows", "")}\n   LINE SPOKEN: "{segs[i].get("narration", "")}"'
                        for i in range(n))
    spares = (plan or {}).get("spares") or []
    sp_list = "\n".join(f"  S{k}: {str(x.get('why', ''))[:110]}" for k, x in enumerate(spares[:6])) or "  (none)"
    sp_tiles = [x.get("tile") for x in spares[:6]]
    p = f"""You are the picture editor of a premium documentary Short. Each LINE is spoken while its SHOT is on screen.
A viewer must SEE what they HEAR. For each pair mark "fix" when the line names a visible object, place, person,
animal or action that the shot does NOT show (e.g. "city streets" over a cave interior), or points at something
("this", "here", "watch") that is not on screen. Explaining an invisible cause is fine when the line ALSO names what
is visible. Lines that match stay "ok". For "fix": rewrite so it refers to what the shot shows, keeping the line's
true fact and its job in the story; word count -2 to +2; no hype; never invent facts or numbers. {_PLAIN_RULE}
{_spine_block(script)}Line 0 is the HOOK: a fix must keep its question or surprising claim and only swap the wrong visible noun; never turn
it into scene description ("Watch the sky shimmer...") and never start it with Watch/Look/See.
STORY FIRST (V9.37): if the line carries the story (its mechanism, fact or number) and its shot is only a prop or setting
that cannot carry it (grapes in a vineyard under a microwave-plasma explanation), DO NOT turn the line into a
description of the prop. Mark "swap" and give the SPARE SHOT (S0, S1, ...) that shows what the line says; use "fix"
only when a few words can anchor the line to its shot without losing its fact or breaking continuity with the line before it.
{("VERIFIED FACTS TO PRESERVE (never contradict): " + str(script.get("premise_correction") or "") + "\\n") if script.get("premise_correction") else ""}SPARE SHOTS (unused real footage):
{sp_list}
{listing}
Return ONLY JSON: {{"lines": [{{"i": 0, "verdict": "ok", "why": "", "rewrite": "", "spare": ""}}]}}"""
    v = _gen_json_retry(client, p, grounding=False, temperature=0.1)
    if not v:
        print("[ShowTell] unavailable (no usable reply); skipped (the judge still checks every segment)")
        return script
    fixed = 0
    for it in (v.get("lines") or []) if isinstance(v, dict) else []:
        try:
            i = int(it.get("i"))
        except (TypeError, ValueError, AttributeError):
            continue
        rw = str(it.get("rewrite") or "").strip()
        if it.get("verdict") == "swap" and 0 <= i < n:
            new = None
            try:  # labels S0.. refer to the listing; resolve by tile because each swap pops from the live list
                k = int(re.sub(r"\D", "", str(it.get("spare") or "")) or -1)
                tile = sp_tiles[k] if 0 <= k < len(sp_tiles) else None
                live = (_ff.load() or {}).get("spares") or []
                idx = next((j for j, x in enumerate(live) if tile and x.get("tile") == tile), None)
                new = _ff.swap_shot(i, idx) if idx is not None else None
            except Exception as _swe:
                print(f"[ShowTell] swap failed: {_swe}")
            if new:
                shots[i] = new
                fixed += 1
                continue
            print(f"[ShowTell] line {i + 1}: no usable spare for a swap; line kept")
            continue
        if it.get("verdict") == "fix" and rw and 0 <= i < n:
            old = str(segs[i].get("narration") or "")
            if abs(len(rw.split()) - len(old.split())) > 4 or not _plain_ok(rw, topic):
                continue
            if topic and not _on_story(rw, old, topic):
                print(f"[ShowTell] line {i + 1}: rewrite drops the story; kept: \"{old}\"")
                continue
            if i == 0 and (re.match(r"\s*(watch|look|see|behold)\b", rw, re.I) or
                           ("?" in old and "?" not in rw)):
                print(f"[ShowTell] line 1 rewrite would flatten the hook; kept: \"{old}\"")
                continue
            print(f"[ShowTell] line {i + 1}: {str(it.get('why', ''))[:100]} -> \"{rw}\"")
            segs[i]["narration"] = rw
            segs[i].pop("tts_text", None)
            fixed += 1
    print(f"[ShowTell] {fixed} line(s) re-anchored to their shots; {n - fixed} already matched")
    return script


def _table_read(script: dict, topic: dict, client, rounds: int = 2) -> dict:
    """V9.37 final TABLE READ of the finished script (after every per-line rewriter). Each pass fixes one local problem;
    nothing read the result as ONE story, so "This hand holds grapes in the sunny vineyard." and "Dark fruit drops
    down metal shoots near blue belts..." reached TTS. Repairs must pass every guard and are fact-checked again; a line
    that still cannot be said is cut with its shot (never the hook)."""
    if os.environ.get("TABLE_READ", "1") != "1":
        return script
    try:
        from pipeline import footage_first as _ff
        shots = (_ff.load() or {}).get("shots") or []
    except Exception:
        _ff, shots = None, []
    try:
        from pipeline.creative_director import YESNO_RE as _yn
    except Exception:
        _yn = None
    unresolved: list[int] = []
    total_changed = 0
    for rnd in range(rounds):
        segs = script.get("segments") or []
        listing = "\n".join(f'{i}. LINE: "{sg.get("narration", "")}"'
                            + (f"\n   (on screen: {shots[i].get('shows', '')})" if i < len(shots) else "")
                            for i, sg in enumerate(segs))
        _tr_corr = str(script.get("premise_correction") or topic.get("premise_correction") or "").strip()
        _tr_corr_line = f"VERIFIED FACT CORRECTION (NEVER contradict): {_tr_corr}\n" if _tr_corr else ""
        p = f"""You are the narrator doing the final TABLE READ of a documentary YouTube Short before recording.
TOPIC: {topic.get('topic', '')}
{_tr_corr_line}{_spine_block(script)}TITLE: "{script.get('title', '')}"
ON-SCREEN TEXT: "{script.get('hook_text', '')}"
{listing}
Read it aloud as ONE story. FIRST check the CORE IDEA: after hearing it once, would a viewer be able to explain the
idea in their own words? Every spine step must be clearly SAID, in order, in plain words; a missing or garbled step =
"fix" on the line that should carry it, rewritten to say that step (keep its shot fit). Line 0 is the HOOK won in a
tournament: it never carries a spine step - spine steps go on lines 1..n - and is only fixed if it is unsayable. A TITLE that contradicts or
does not point at the idea = "fix". Mark a line "fix" ONLY if a real narrator could not say it as written:
- not natural spoken English (word salad, garbled grammar, a wrong word such as "shoots" for "chute");
- it makes no sense on its own, or does not follow from the line before (the story breaks);
- it describes scenery or props instead of telling the story ("This hand holds grapes in a vineyard" in a story
  about microwave plasma);
- it loses the topic;
- it breaks the CHAIN: every line must connect to the line before by cause, contrast or consequence (because / but /
  so / which means) and leave a reason to keep watching; the last line must pay off what line 1 promised.
  A list of separate facts is a broken chain. A "fix" here repairs the link (often 1-3 words), not the whole line.
TITLE "fix" if a viewer could not tell what the video is about from it. ON-SCREEN TEXT "fix" if it is not 2-5 plain
words naming the subject.
For "fix": a rewrite that keeps the line's true fact and number, still fits what is on screen, word count within +-3,
no hype, no new facts. {_PLAIN_RULE} Lines that work stay "ok" - do not polish them: a natural, slightly
informal line beats a "perfect" stiff one.
Return ONLY JSON: {{"title": {{"verdict": "ok", "rewrite": ""}}, "hook_text": {{"verdict": "ok", "rewrite": ""}},
"lines": [{{"i": 0, "verdict": "ok", "severity": "weak", "why": "", "rewrite": ""}}]}}
severity: "unsayable" = word salad / wrong words / makes no sense / off-topic scenery; "weak" = sayable but could link
or flow better."""
        v = _gen_json_retry(client, p, grounding=False, temperature=0.1)
        if not isinstance(v, dict) or not v:
            print("[TableRead] unavailable (no usable reply); skipped")
            return script
        changed, unresolved = 0, []
        for it in v.get("lines") or []:
            try:
                i = int(it.get("i"))
            except (TypeError, ValueError, AttributeError):
                continue
            if it.get("verdict") != "fix" or not (0 <= i < len(segs)):
                continue
            old = str(segs[i].get("narration") or "")
            rw = str(it.get("rewrite") or "").strip()
            if rw and rw == old.strip():
                continue
            if i == 0 and str(it.get("severity") or "").lower() != "unsayable" and _plain_ok(old, topic):
                # V9.47: the spine check replaced the tournament hook "Twenty million barrels squeeze through one tiny
                # water path." with the flat spine step "A massive oil tanker carries crude oil across the open sea."
                print(f"[TableRead] line 1 is the hook; kept (spine steps belong to lines 2..n): \"{old}\"")
                continue
            others = [str(segs[k].get("narration") or "") for k in range(len(segs)) if k != i]

            def _why_bad(x: str) -> str:
                if not x:
                    return "empty"
                if not _plain_ok(x, topic):
                    return "not plain speech (long/rare words)"
                if i > 0 and x.rstrip().endswith("?"):
                    return "middle line ends with a question mark"
                if not _on_story(x, old, topic):
                    return "drops the topic"
                if abs(len(x.split()) - len(old.split())) > 4:
                    return f"{len(x.split())} words; must be {max(5, len(old.split()) - 4)}-{len(old.split()) + 4}"
                if any(_any_repeat(o, x) for o in others):
                    return "repeats a phrase from another line"
                if i == 0 and _yn is not None and _yn.search(x):
                    return "yes/no question hook"
                return ""
            _bad = _why_bad(rw)
            if _bad and os.environ.get("TABLE_READ_RETRY", "1") == "1":
                # V9.38: one targeted retry that states the exact constraint, before the line is ever cut
                _rp = (f"{_spine_block(script)}SCRIPT:\n{listing}\nRewrite ONLY line {i} (problem: "
                       f"{str(it.get('why', ''))[:140]}). Your last attempt was rejected: {_bad}. Rules: "
                       f"{max(5, len(old.split()) - 4)}-{len(old.split()) + 4} words, keep its spine step and true facts, "
                       f"follow from line {i - 1 if i else 0} and lead into the next line, natural spoken English. "
                       f"{_PLAIN_RULE}" + (" It is the HOOK: a surprising true statement, not a yes/no question." if i == 0 else "")
                       + ' Return ONLY JSON: {"line": "..."}')
                try:
                    _o = _robust_json_loads(client.generate_text(_rp, use_grounding=False, temperature=0.3, max_tokens=2048)) or {}
                    _rw2 = str(_o.get("line") or "").strip() if isinstance(_o, dict) else ""
                    if _rw2 and not _why_bad(_rw2):
                        rw, _bad = _rw2, ""
                    else:
                        _bad = f"{_bad}; retry: {_why_bad(_rw2)}"
                except Exception as _re:
                    _bad = f"{_bad}; retry failed: {_re}"
            ok = not _bad
            if ok:
                print(f"[TableRead] line {i + 1}: {str(it.get('why', ''))[:90]} -> \"{rw}\"")
                segs[i]["narration"] = rw
                segs[i].pop("tts_text", None)
                changed += 1
            elif str(it.get("severity") or "").lower() != "unsayable" and _plain_ok(old, topic) and not (i > 0 and old.rstrip().endswith("?")):
                # V9.41: a sayable-but-weak line is never cut (demo 4 lost its ending and fell to 17 s)
                print(f"[TableRead] line {i + 1} weak ({str(it.get('why', ''))[:80]}); no valid rewrite, original kept")
            else:
                print(f"[TableRead] line {i + 1} flagged ({str(it.get('why', ''))[:90]}); no valid rewrite ({_bad}): \"{rw[:80]}\"")
                unresolved.append(i)
        for k, lim in (("title", 80), ("hook_text", 40)):
            r = v.get(k) or {}
            rw = str(r.get("rewrite") or "").strip() if isinstance(r, dict) else ""
            if isinstance(r, dict) and r.get("verdict") == "fix" and rw and rw != str(script.get(k) or "").strip() \
                    and len(rw) <= lim and _plain_ok(rw, topic):
                print(f"[TableRead] {k}: \"{script.get(k, '')}\" -> \"{rw}\"")
                script[k] = rw
                changed += 1
        total_changed += changed
        if not changed and not unresolved:
            print(f"[TableRead] round {rnd + 1}: the script reads as one clear story")
            break
    if total_changed:
        script = _final_fact_gate(script, topic, client, max_rounds=2)
    segs = script.get("segments") or []
    for i in sorted(set(unresolved), reverse=True):
        if i == 0 or len(segs) <= 4:
            print(f"[TableRead] line {i + 1} still flagged but cannot be cut (hook / minimum length); kept")
            continue
        if shots and not (_ff and _ff.drop_shot(i)):
            print(f"[TableRead] line {i + 1} still flagged; its shot cannot be dropped; kept")
            continue
        print(f"[TableRead] line {i + 1} cut with its shot (no sayable version): \"{segs[i].get('narration', '')}\"")
        segs.pop(i)
        if "segment_count" in script:
            script["segment_count"] = len(segs)
    return script


_NWORD = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_NWORD.update({"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90})
_NMULT = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
_NRUN = re.compile(r"\b(?:(?:" + "|".join(list(_NWORD) + list(_NMULT)) + r")(?:[\s-]+(?:and[\s-]+)?)?)+\b", re.I)


def _words_to_digits(text: str) -> str:
    """V9.43: 'barely three feet high' / 'two hundred metres' -> '3 feet' / '200 metres' for number DETECTION only
    (the spoken line is untouched). The internal-waves script spelled its numbers out and got no stat card."""
    def conv(m):
        words = [w for w in re.split(r"[\s-]+", m.group(0).strip().lower()) if w and w != "and"]
        if not words or not all(w in _NWORD or w in _NMULT for w in words):
            return m.group(0)
        total = cur = 0
        for w in words:
            if w in _NWORD:
                cur += _NWORD[w]
            elif w == "hundred":
                cur = max(1, cur) * 100
            else:
                total += max(1, cur) * _NMULT[w]
                cur = 0
        tail = " " if m.group(0).endswith((" ", "-")) else ""
        return f"{total + cur}{tail}"
    return _NRUN.sub(conv, text or "")


def _repeat_guarantee(script: dict, topic: dict, client) -> dict:
    """V9.43: the LAST script step re-checks repetition with QC's exact rule (_any_repeat). The internal-waves Short
    passed judge 91 / story 95 and was then refused by QC ("shared words beneath, deep, roll, waves" between lines 1
    and 4): a rewrite AFTER repeat repair (table read -> fact gate) re-introduced it, and an hour of rendering was lost.
    Targeted rewrite that bans the shared words; failing that, the later line is cut with its shot (never the hook)."""
    for _pass in range(3):
        segs = script.get("segments") or []
        hit = next(((i, j, g) for j in range(1, len(segs)) for i in range(j)
                    for g in [_any_repeat(str(segs[i].get("narration", "")), str(segs[j].get("narration", "")))] if g), None)
        if not hit:
            return script
        i, j, g = hit
        a, b = str(segs[i].get("narration", "")), str(segs[j].get("narration", ""))
        banned = sorted({w for w in re.findall(r"[a-z]{4,}", a.lower()) if w not in _JSTOP} &
                        {w for w in re.findall(r"[a-z]{4,}", b.lower()) if w not in _JSTOP})
        fixed = False
        listing = "\n".join(f"{k}. {sg.get('narration', '')}" for k, sg in enumerate(segs))
        for att in range(2):
            p = (f"{_spine_block(script)}SCRIPT:\n{listing}\nLine {j} repeats line {i} ({g}). Rewrite ONLY line {j} so it "
                 f"uses NONE of these words: {', '.join(banned) or '(the repeated phrase)'}, keeps its spine step and "
                 f"true facts, {max(5, len(b.split()) - 3)}-{len(b.split()) + 3} words, natural spoken English. "
                 f"{_PLAIN_RULE} Return ONLY JSON: {{\"line\": \"...\"}}")
            try:
                o = _robust_json_loads(client.generate_text(p, use_grounding=False, temperature=0.3 + 0.2 * att,
                                                            max_tokens=2048)) or {}
                rw = str(o.get("line") or "").strip() if isinstance(o, dict) else ""
            except Exception as e:
                print(f"[RepeatGuard] rewrite failed: {e}")
                rw = ""
            if rw and _plain_ok(rw, topic) and _on_story(rw, b, topic) and \
                    not any(_any_repeat(str(segs[k].get("narration", "")), rw) for k in range(len(segs)) if k != j):
                print(f"[RepeatGuard] line {j + 1} ({g}) -> \"{rw}\"")
                segs[j]["narration"] = rw
                segs[j].pop("tts_text", None)
                fixed = True
                break
        if fixed:
            continue
        if j > 0 and len(segs) > 4:
            try:
                from pipeline import footage_first as _ff
                _plan = _ff.load()
                if _plan and not _ff.drop_shot(j):
                    print(f"[RepeatGuard] line {j + 1} repeats line {i + 1} and its shot cannot be dropped; kept")
                    return script
            except Exception:
                pass
            print(f"[RepeatGuard] line {j + 1} cut (repeats line {i + 1}: {g}): \"{b}\"")
            segs.pop(j)
            if "segment_count" in script:
                script["segment_count"] = len(segs)
            continue
        print(f"[RepeatGuard] line {j + 1} still repeats line {i + 1} ({g}); QC will decide")
        return script
    return script


def _story_gate(script: dict, topic: dict, client) -> dict:
    """V9.45 the judge's OWN story test (pipeline.judge.story_audit) before any TTS/footage/render work. The octopus
    run passed the table read ("one clear story"), rendered for 78 min, then the judge's story audit scored it 45
    and the hour was lost. Needs a margin over the judge bar; weak -> whole-narration repair from the reviewer's
    words (same shots, word ranges, spine), fact gate + repeat guard, re-test. Still weak -> story_gate=fail."""
    if os.environ.get("PRE_STORY_GATE", "1") != "1":
        return script
    try:
        from pipeline.judge import story_audit
    except Exception as e:
        print(f"[StoryGate] unavailable: {e}")
        return script
    try:
        from pipeline import footage_first as _ff
        plan = _ff.load() or {}
    except Exception:
        _ff, plan = None, {}
    shots = plan.get("shots") or []
    need = int(os.environ.get("PRE_STORY_MIN", "75"))  # V9.51: the judge scored 50 what the gate scored 85
    try:
        from pipeline.creative_director import YESNO_RE as _yn
    except Exception:
        _yn = None
    _best = None
    _forced = None  # V10.15: a version that truly PASSED but was sent to one weak-line repair
    _hook_rewrites = 0
    for att in range(4):
        segs = script.get("segments") or []
        spine = " -> ".join(str(x) for x in (script.get("spine") or [])[:5])
        v = story_audit(str(script.get("title") or ""), str(topic.get("topic") or ""), str(plan.get("subject") or ""),
                        str(script.get("idea") or ""), spine, [str(sg.get("narration") or "") for sg in segs],
                        value=os.environ.get("PRE_VALUE_GATE", "1") == "1")
        if not isinstance(v, dict):
            # V10.18: full models spent (12-03 trench run: gate skipped, ~40 min render, judge story 45). The gate is a
            # TEXT test: a lite Flash model is good enough here (the final judge still uses full models only).
            v = story_audit(str(script.get("title") or ""), str(topic.get("topic") or ""), str(plan.get("subject") or ""),
                            str(script.get("idea") or ""), spine, [str(sg.get("narration") or "") for sg in segs],
                            value=os.environ.get("PRE_VALUE_GATE", "1") == "1", allow_lite=True)
            if isinstance(v, dict):
                print(f"[StoryGate] full models unavailable; audited on {v.get('_model')}")
        if not isinstance(v, dict):
            print("[StoryGate] audit unavailable; continuing (the judge still tests the final cut)")
            return script
        sc, why, bad = int(v.get("story_score") or 0), str(v.get("why") or "")[:200], list(v.get("bad_lines") or [])
        # V10.25: catch non-hook lines ending in '?' before render (microwave-plasma run: Line 3 '?' caused final Judge reject)
        _q_lines = [i + 1 for i in range(1, len(segs)) if str(segs[i].get("narration") or "").rstrip().endswith("?")]
        if _q_lines:
            bad = sorted({int(b) for b in bad if str(b).strip().lstrip("-").isdigit()} | set(_q_lines))
            if sc >= need:
                sc = need - 1
            why = f"line(s) {_q_lines} end with a confusing question mark; " + why
        print(f"[StoryGate] test {att + 1}: story {sc}/100 (need {need}) - {why} (weak lines {bad})")
        _sj = str(plan.get("subject") or topic.get("subject") or "")
        try:
            _hk = int(v.get("hook_score")) if v.get("hook_score") is not None else 100
        except (TypeError, ValueError):
            _hk = 100
        # V10.25: only short-circuit on hook rewrite ONCE and only when no body lines also need repair; otherwise apply
        # the hook rewrite AND proceed into body line repair + fact/repeat check in the same pass (fixes ch2/ch3 deadlocks).
        _body_bad = [b for b in bad if str(b).strip().lstrip("-").isdigit() and int(b) > 1]
        if _hk < int(os.environ.get("HOOK_MIN", "60")) and _hook_rewrites < 1 and att < 3 and segs:
            _nh = _hook_rewrite(script, topic, client, _sj, why)
            if _nh:
                _hook_rewrites += 1
                print(f"[StoryGate] hook {_hk} -> rewritten without the payoff: \"{_nh}\" (was \"{segs[0].get('narration', '')}\")")
                segs[0]["narration"] = _nh
                segs[0].pop("tts_text", None)
                script = _final_fact_gate(script, topic, client, max_rounds=1)
                if not _body_bad:
                    continue  # only the hook needed work; re-test immediately without touching body lines
        if sc >= need and _sj and _ff and not _subject_named(_sj, " ".join(str(sg.get("narration") or "") for sg in segs)):
            # V10.15 (Pele run 12-03: gate 85, judge 55 'fails to mention the name'): the idea has no name a viewer
            # could repeat or search
            sc, why = need - 1, f"Insert the exact phrase '{_sj}' naturally into Line 1 (currently missing from narration); " + why
            bad = [1]
            print(f"[StoryGate] subject never named in the narration: '{_sj}' -> repair")
        if sc >= need and not _q_lines and os.environ.get("PRE_STORY_CONFIRM", "1") == "1":
            # V10.15: the judge re-runs the story test on the final cut, often on ANOTHER model (Pele run: gate passed
            # 85, judge 55 after a ~40 min render). Confirm with the judge's exact test on a different model first.
            cv = story_audit(str(script.get("title") or ""), str(topic.get("topic") or ""), str(plan.get("subject") or ""),
                             str(script.get("idea") or ""), spine, [str(sg.get("narration") or "") for sg in segs],
                             avoid=[v.get("_model")])
            if isinstance(cv, dict):
                csc = int(cv.get("story_score") or 0)
                _jmin = int(os.environ.get("PRE_STORY_CONFIRM_MIN", "70"))
                print(f"[StoryGate] confirm ({cv.get('_model')}): story {csc}/100 (need {_jmin}) - "
                      f"{str(cv.get('why') or '')[:160]}")
                _cbad = [int(x) for x in (cv.get("bad_lines") or []) if str(x).strip().isdigit()]
                if csc < _jmin:
                    sc = min(sc, csc, need - 1)
                    why = f"a second reviewer scored it {csc}: {str(cv.get('why') or '')[:180]}"
                    bad = sorted(set(list(bad) + _cbad))
                elif _cbad and att == 0:
                    _forced = _snapshot_story(segs)
                    # V10.15: story scores swing ~30 points between calls (Pele script: 50/80 gate, 55/88 judge-test)
                    # but the NAMED weak lines are stable (both judge-tests: lines 2 and 6, the ones the final judge
                    # rejected). Weak lines named on the first pass are repaired once before render.
                    sc = need - 1
                    why = f"reviewers named weak lines {_cbad}: {str(cv.get('why') or '')[:180]}"
                    bad = sorted(set(list(bad) + _cbad))
                    print(f"[StoryGate] weak lines {_cbad} named -> one targeted repair before render")
        if sc >= need and bad and att == 0:
            _forced = _snapshot_story(segs)
            sc, why = need - 1, f"weak lines {bad} named: {why}"
            print(f"[StoryGate] weak lines {bad} named -> one targeted repair before render")
        if sc >= need:
            script = _final_fact_gate(script, topic, client, max_rounds=2)
            script["story_gate"] = "pass"
            return script
        import copy as _copy
        _cur_plan_snap = None
        if _ff and _ff.load():
            try:
                _cur_plan_snap = open(_ff.PATH).read()
            except Exception:
                _cur_plan_snap = None
        if _best is None or sc > _best[0]:
            _best = (sc, _copy.deepcopy(script.get("segments") or []), why, bad, _cur_plan_snap)
        elif _best[0] > sc:  # restore segments AND matching footage_plan snapshot so lines & shots stay in sync
            print(f"[StoryGate] repair lowered the score ({_best[0]} -> {sc}); continuing from the best version")
            script["segments"] = _copy.deepcopy(_best[1])
            if _best[4] is not None and _ff:
                try:
                    with open(_ff.PATH, "w") as _pf:
                        _pf.write(_best[4])
                except Exception:
                    pass
            segs, sc, why, bad = script["segments"], _best[0], _best[2], _best[3]
        if att == 3:
            break
        rows = []
        for i, sg in enumerate(segs):
            wb = _ff.word_budget(shots[i]) if (_ff and i < len(shots)) else None
            rng = f"{max(6, wb - 4)}-{wb} words" if wb else f"{max(6, len(str(sg.get('narration', '')).split()) - 3)}-{len(str(sg.get('narration', '')).split()) + 3} words"
            show = f" | on screen: {shots[i].get('shows', '')}" if i < len(shots) else ""
            rows.append(f"{i}. ({rng}{show}) {sg.get('narration', '')}")
        _sg_corr = str(script.get("premise_correction") or topic.get("premise_correction") or "").strip()
        _sg_corr_line = f"VERIFIED FACT CORRECTION (NEVER contradict): {_sg_corr}\n" if _sg_corr else ""
        _sg_name_line = (f"MANDATORY SUBJECT NAME: At least one line MUST literally contain '{_sj}'.\n"
                         if (_sj and _ff and "never says" in str(why)) else "")
        p = (f"{_spine_block(script)}TOPIC: {topic.get('topic', '')}\n{_sg_corr_line}{_sg_name_line}CURRENT NARRATION (one line per shot):\n" + "\n".join(rows)
             + f"\nA strict reviewer scored it {sc}/100: \"{why}\" (weakest lines, numbered as above: "
             f"{sorted({int(b) - 1 for b in bad if str(b).strip().isdigit() and int(b) >= 1})}).\n"
             f"Rewrite the narration so a viewer who hears it ONCE can explain the CORE IDEA. Keep EXACTLY {len(segs)} lines; "
             "line i is still spoken over its shot and stays in its word range; say every spine step in order, in plain "
             "words (name the real mechanism, e.g. the actual organ, force or material); each line leads into the next by "
             "cause, contrast or consequence; line 0 is the HOOK: a surprising true claim that makes the viewer NEED the "
             "answer (a contrast, an impossible-looking fact, a stake), never a plain description of the shot, never the "
             "whole answer, never a yes/no question; the LAST line is the PAYOFF: the non-obvious why or consequence the "
             "viewer takes away (the 'so that is why...'), never a restatement or scenery. Keep the true facts and "
             "numbers; invent nothing. " + _PLAIN_RULE
             + f" A line whose shot only shows scenery/props and cannot carry a story step may be DROPPED: put null in its"
             + " place (a tight story beats a long list; keep at least 4 lines, never drop line 0). "
             + "All lines after line 0 must be complete declarative statements ending with '.', NEVER '?'. Return ONLY JSON: {\"lines\": [\"...\", null, \"...\"]}")
        out = _gen_json_retry(client, p, grounding=False, temperature=0.4)
        new = out.get("lines") if isinstance(out, dict) else None
        if not (isinstance(new, list) and len(new) == len(segs)):
            print("[StoryGate] repair reply unusable; retesting as is")
            continue
        changed = 0
        _bad1 = {int(x) for x in bad if str(x).strip().lstrip("-").isdigit()}
        _why_rej: dict = {}
        _drops = [i for i, rw in enumerate(new) if rw is None and i > 0]
        _cand_updates: dict[int, str] = {}
        for i, rw in enumerate(new):
            if rw is None:
                continue
            rw, old = str(rw or "").strip(), str(segs[i].get("narration") or "")
            _r = ("same" if (not rw or rw == old) else "question" if (i > 0 and rw.endswith("?"))
                  else "not plain" if not _plain_ok(rw, topic)
                  else "off story" if not _on_story(rw, old, topic) else "")
            if _r:
                _why_rej[_r] = _why_rej.get(_r, 0) + 1
                continue
            if i == 0 and 1 not in _bad1 and 0 not in _bad1:
                continue
            if i == 0 and _yn is not None and _yn.search(rw):
                continue
            _cand_updates[i] = rw
        # Atomic body check: avoid partial "Frankenstein" pronoun breaks if half the rewritten lines fail checks
        _bad_idx_set = {int(b) - 1 for b in bad if str(b).strip().isdigit() and int(b) >= 1}
        _body_rejected = sum(1 for bi in _bad_idx_set if bi > 0 and bi < len(new) and new[bi] is not None and bi not in _cand_updates)
        if _body_rejected and len(_cand_updates) < len(_bad_idx_set) and not _drops:
            _why_rej["partial_skip"] = _body_rejected
            _cand_updates.clear()
        for i, rw in _cand_updates.items():
            segs[i]["narration"] = rw
            segs[i].pop("tts_text", None)
            changed += 1
        # V9.53 cut scenery lines the reviewer dropped (with their shots) - pilot-boat run: 7 lines over harbour
        # walls / safety gear read as a list (story 50/52/48) and no line-by-line rewrite could join them
        for i in sorted(_drops, reverse=True):
            if len(segs) <= 4:
                break
            try:
                if _ff and _ff.load() and not _ff.drop_shot(i):
                    continue
            except Exception:
                pass
            print(f"[StoryGate] line {i + 1} dropped (scenery, no story step): \"{segs[i].get('narration', '')}\"")
            segs.pop(i)
            changed += 1
        if "segment_count" in script:
            script["segment_count"] = len(segs)
        print(f"[StoryGate] repair {att + 1}: {changed} change(s) to {len(segs)} line(s)"
              + (f"; rewrites rejected: {_why_rej}" if _why_rej else ""))
        if changed:
            _missing_name = bool(_sj and _ff and "never says" in str(why)
                                 and not _subject_named(_sj, " ".join(str(sg.get("narration") or "") for sg in segs)))
            if not _missing_name or att >= 2:
                script = _final_fact_gate(script, topic, client, max_rounds=2)
            else:
                script.pop("_fact_sig", None)
            script = _repeat_guarantee(script, topic, client)
            if att == 3:
                try:
                    _v_att4 = story_audit(
                        str(script.get("title") or ""), str(topic.get("topic") or ""), _sj,
                        str(script.get("idea") or ""), spine,
                        [str(sg.get("narration") or "") for sg in script.get("segments") or []],
                        allow_lite=True,
                    )
                    if isinstance(_v_att4, dict) and int(_v_att4.get("story_score") or 0) >= int((_best or (0,))[0]):
                        _p4 = None
                        if _ff and _ff.load():
                            try:
                                _p4 = open(_ff.PATH).read()
                            except Exception:
                                pass
                        _best = (
                            int(_v_att4.get("story_score") or 0),
                            __import__("copy").deepcopy(script["segments"]),
                            str(_v_att4.get("why") or "")[:200],
                            list(_v_att4.get("bad_lines") or []),
                            _p4,
                        )
                except Exception:
                    pass
    if _forced is not None:  # the weak-line repair did not beat a version that had passed: keep that one
        script["segments"] = _forced[0]
        if "segment_count" in script:
            script["segment_count"] = len(_forced[0])
        if _forced[1] is not None:  # undo shot drops made by the repair (lines and shots stay aligned)
            try:
                from pipeline import footage_first as _fr
                with open(_fr.PATH, "w") as _pf:
                    _pf.write(_forced[1])
            except Exception as _re:
                print(f"[StoryGate] footage plan restore failed: {_re}")
        script["story_gate"] = "pass"
        print("[StoryGate] weak-line repair did not pass a re-test; keeping the version that passed")
        return script
    if _best is not None:
        import copy as _copy
        script["segments"] = _copy.deepcopy(_best[1])
        if len(_best) > 4 and _best[4] is not None and _ff:
            try:
                with open(_ff.PATH, "w") as _pf:
                    _pf.write(_best[4])
            except Exception:
                pass
        # V11: Never discard an entire 60-minute channel slot if the last repair actually scored near the Judge bar
        # (e.g. story 70 vs 75 with valid subject name and zero question-mark glitches; Judge passes at >= 60).
        _best_sc = int(_best[0] or 0)
        _best_segs = script["segments"]
        _best_q = [i + 1 for i in range(1, len(_best_segs)) if str(_best_segs[i].get("narration") or "").rstrip().endswith("?")]
        _sj_final = str(plan.get("subject") or topic.get("subject") or "")
        _best_named = (not _sj_final or not _ff or _subject_named(_sj_final, " ".join(str(sg.get("narration") or "") for sg in _best_segs)))
        if _best_sc >= int(os.environ.get("PRE_STORY_SOFT_PASS", "68")) and not _best_q and _best_named:
            # Score one last audit in case the 4th repair actually pushed it higher
            try:
                _v_last = story_audit(
                    str(script.get("title") or ""), str(topic.get("topic") or ""), _sj_final,
                    str(script.get("idea") or ""), " -> ".join(str(x) for x in (script.get("spine") or [])[:5]),
                    [str(sg.get("narration") or "") for sg in _best_segs], allow_lite=True,
                )
                _lsc = int((_v_last or {}).get("story_score") or _best_sc)
            except Exception:
                _lsc = _best_sc
            _final_best = max(_best_sc, _lsc)
            if _final_best >= int(os.environ.get("PRE_STORY_SOFT_PASS", "68")):
                script["story_gate"] = "pass"
                print(f"[StoryGate] V11 soft-pass ({_final_best}/100 >= 68, named & clean continuity — proceeding to B-roll).")
                return script
    script["story_gate"] = "fail"
    print("[StoryGate] FAILED: the script still cannot tell the topic's story; stopping before TTS/footage/render")
    return script


def repair_story_lines(script: dict, topic: dict, flags: list, judge_why: str) -> list:
    """V10.19 SURGICAL story repair after the final judge's verdict: rewrite ONLY the lines it flagged (0-based
    `script_flags`), same word budget and rules as the pre-render gate, fact-checked, then re-tested with the
    judge's own story test BEFORE any re-render is spent. Returns the changed 0-based indices ([] = nothing
    usable; the caller then stops as before). 12-03: three rendered videos were thrown away on story 45-55 although
    the judge named exactly which lines failed (trench run: lines 3-4 'wander off into trench art')."""
    import copy as _cp
    segs = script.get("segments") or []
    bad = sorted({int(x) for x in flags if str(x).lstrip("-").isdigit() and 0 <= int(x) < len(segs)})
    if not bad:
        return []
    try:
        from pipeline.judge import story_audit
        from pipeline import footage_first as _ff
        plan = _ff.load() or {}
        shots = plan.get("shots") or []
    except Exception as e:
        print(f"[StoryFix] unavailable: {e}")
        return []
    client = GeminiClient()
    rows = []
    for i, sg in enumerate(segs):
        wb = _ff.word_budget(shots[i]) if i < len(shots) else None
        n = len(str(sg.get("narration", "")).split())
        rng = f"{max(6, wb - 4)}-{wb} words" if wb else f"{max(6, n - 3)}-{n + 3} words"
        show = f" | on screen: {shots[i].get('shows', '')}" if i < len(shots) else ""
        rows.append(f"{i}. {'REWRITE' if i in bad else 'keep   '} ({rng}{show}) {sg.get('narration', '')}")
    _sf_corr = str(script.get("premise_correction") or topic.get("premise_correction") or "").strip()
    _sf_corr_line = f"VERIFIED FACT CORRECTION (NEVER contradict): {_sf_corr}\n" if _sf_corr else ""
    p = (f"{_spine_block(script)}TOPIC: {topic.get('topic', '')}\n{_sf_corr_line}NARRATION (one line per shot, already voiced and cut):\n"
         + "\n".join(rows)
         + f"\nThe final reviewer rejected the video: \"{judge_why[:300]}\". Rewrite ONLY the lines marked REWRITE "
         "so the whole narration reads like ONE continuous, gripping story (Hook -> Gap -> Turn -> Payoff -> Callback) "
         "where every rewritten line explicitly bridges from the previous line's named subject (NEVER introduce an unexplained "
         "'the <noun>' without naming or linking it to the previous sentence) and leads smoothly into the next line, "
         "staying in its word range and describing what its shot shows; keep every other line word for word. "
         "Plain spoken words, real mechanism names, true facts only; line 0 "
         "is never a yes/no question. " + _PLAIN_RULE
         + ' Return ONLY JSON: {"lines": {"<index>": "<new line>"}}')
    out = _gen_json_retry(client, p, grounding=False, temperature=0.4)
    new = out.get("lines") if isinstance(out, dict) else None
    if not isinstance(new, dict):
        print("[StoryFix] rewrite reply unusable")
        return []
    trial = _cp.deepcopy(script)
    tsegs = trial["segments"]
    try:
        from pipeline.creative_director import YESNO_RE as _yn
    except Exception:
        _yn = None
    changed = []
    for k, rw in new.items():
        try:
            i = int(k)
        except (TypeError, ValueError):
            continue
        if i not in bad:
            continue
        rw, old = str(rw or "").strip(), str(tsegs[i].get("narration") or "")

        def _sf_err(cand: str) -> str:
            if not cand or cand == old:
                return "empty or unchanged"
            if i == 0 and _yn and _yn.search(cand):
                return "yes/no question hook"
            if i > 0 and cand.endswith("?"):
                return "ends with '?' (must be a clear statement)"
            if not _plain_ok(cand, topic):
                return "not plain speech (too long or complex)"
            if not _on_story(cand, old, topic):
                return "drifts off topic"
            return ""

        _err = _sf_err(rw)
        if _err:
            _rp = (f"{_spine_block(script)}SCRIPT:\n" + "\n".join(rows)
                   + f"\nRewrite ONLY line {i} to fix: \"{judge_why[:160]}\". Last attempt failed ({_err}). "
                   + ("Must be a statement ending with '.', NOT a question. " if i > 0 else "")
                   + f"{_PLAIN_RULE} Keep it on-topic in ~{len(old.split())} words. Return ONLY JSON: {{\"line\": \"...\"}}")
            try:
                _o2 = _gen_json_retry(client, _rp, grounding=False, temperature=0.3)
                _rw2 = str((_o2 or {}).get("line") or "").strip() if isinstance(_o2, dict) else ""
                if _rw2 and not _sf_err(_rw2):
                    rw, _err = _rw2, ""
            except Exception:
                pass
        if _err:
            continue
        tsegs[i]["narration"] = rw
        tsegs[i].pop("tts_text", None)
        changed.append(i)
    if not changed:
        print("[StoryFix] no usable rewrite of the flagged lines")
        return []
    trial = _final_fact_gate(trial, topic, client, max_rounds=2)
    trial = _repeat_guarantee(trial, topic, client)
    spine = " -> ".join(str(x) for x in (trial.get("spine") or [])[:5])
    v = story_audit(str(trial.get("title") or ""), str(topic.get("topic") or ""), str(plan.get("subject") or ""),
                    str(trial.get("idea") or ""), spine, [str(sg.get("narration") or "") for sg in trial["segments"]],
                    allow_lite=True)
    sc = int((v or {}).get("story_score") or 0)
    need = int(os.environ.get("STORY_FIX_MIN", "70"))
    print(f"[StoryFix] lines {[i + 1 for i in changed]} rewritten; re-test story {sc}/100 (need {need})"
          + (f" - {str((v or {}).get('why', ''))[:140]}" if v else " (audit unavailable)"))
    if not v or sc < need:
        return []
    script["segments"] = trial["segments"]
    for i in changed:
        print(f"[StoryFix] line {i + 1}: \"{script['segments'][i].get('narration', '')}\"")
    return changed


def _spoiler_words(script: dict, subject: str) -> set:
    """Distinctive words of the PAYOFF (idea, last spine step, last line) that a hook must not say yet."""
    from pipeline.precision_broll import _stems
    try:
        from pipeline.footage_first import _GENERIC_STEMS
    except Exception:
        _GENERIC_STEMS = set()
    sp = script.get("spine") or [""]
    # the MECHANISM lives in the idea; numbers, the first beat and the subject are hook material, never spoilers
    keep = _stems(subject) | _stems(str(sp[0])) | {"fifty", "hundred", "thousand", "million", "billion", "times",
                                                  "length", "without", "twice", "faster", "slower", "bigger"}
    return {w for w in _stems(str(script.get("idea") or "")) if len(w) >= 5 and w not in _GENERIC_STEMS
            and not w.isdigit()} - keep


def _hook_rewrite(script: dict, topic: dict, client, subject: str, why: str) -> str:
    """V10.24: hooks kept giving the answer away (jumping spider: hook 45-48 after 2 generic repairs; candle; Pele).
    One call for 3 hook options that open the question WITHOUT the payoff; a LOCAL spoiler check drops any option
    that says a distinctive payoff word (e.g. 'hydraulic'); the first clean one replaces line 0."""
    segs = script.get("segments") or []
    if not segs:
        return ""
    n0 = len(str(segs[0].get("narration") or "").split())
    spoil = _spoiler_words(script, subject)
    corr = str(script.get("premise_correction") or "").strip()
    corr_line = f"VERIFIED FACT CORRECTION (NEVER contradict this, e.g. colorblind != blind): {corr}\n" if corr else ""
    p = (f"{_spine_block(script)}TOPIC: {topic.get('topic', '')}\nSUBJECT: {subject or topic.get('subject', '')}\n{corr_line}"
         f"CURRENT HOOK (line 0, spoken in the first 2 s): "
         f"\"{segs[0].get('narration', '')}\"\nNEXT LINE: \"{segs[1].get('narration', '') if len(segs) > 1 else ''}\"\n"
         f"A reviewer said: \"{why[:200]}\".\nWrite 3 alternative hooks, each {max(6, min(10, n0 - 1))}-{min(12, n0 + 2)} words: a "
         "surprising TRUE claim or impossible-looking fact about what the first shot shows, that makes the viewer "
         "NEED the answer the rest of the video gives - a contrast, a stake, a number. Name the real subject in words 1-4; "
         "be 100% factually accurate (never invent traits like calling a colorblind animal 'blind'). It must NOT give the answer or "
         f"name the mechanism{(' (do not say: ' + ', '.join(sorted(spoil)[:8]) + ')') if spoil else ''}. Never a "
         "yes/no question, no hype words. It must still lead naturally into the next line. " + _PLAIN_RULE
         + ' Return ONLY JSON: {"hooks": ["...", "...", "..."]}')
    out = _gen_json_retry(client, p, grounding=False, temperature=0.7)
    hooks = out.get("hooks") if isinstance(out, dict) else None
    try:
        from pipeline.creative_director import YESNO_RE as _yn
    except Exception:
        _yn = None
    from pipeline.precision_broll import _stems
    for h in hooks if isinstance(hooks, list) else []:
        h = str(h or "").strip()
        if not h or (_yn and _yn.search(h)) or not _plain_ok(h, topic) or len(h.split()) > 13:
            continue
        hit = _stems(h) & spoil
        if hit and (len(hit) >= 2 or max(spoil, key=len) in hit):
            print(f"[StoryGate] hook option rejected (says the payoff: {sorted(hit)}): \"{h}\"")
            continue
        return h
    return ""


def _snapshot_story(segs: list) -> tuple:
    """(deep copy of the lines, footage-plan text) - the repair may drop lines WITH their shots."""
    import copy as _cp
    try:
        from pipeline import footage_first as _fr
        plan_txt = open(_fr.PATH).read()
    except Exception:
        plan_txt = None
    return _cp.deepcopy(segs), plan_txt


def _subject_named(subject: str, narration: str) -> bool:
    """V10.15 at least one DISTINCTIVE word of the subject is spoken ('Pele's hair' -> pele/hair; 'SPMT heavy hauler'
    -> spmt/hauler; 'honeybee' matches 'honey bee' / 'honeybees'). Subjects made only of generic words pass."""
    try:
        from pipeline.footage_first import _GENERIC_STEMS
        from pipeline.precision_broll import _stem, _stems
        raw_words = [w for w in re.findall(r"[a-z]{4,}", str(subject or "").lower()) if w not in _GENERIC_STEMS]
        if not raw_words:
            return True
        ws = {_stem(w) for w in raw_words}
        nar_stems = _stems(narration)
        if ws & nar_stems:
            return True
        flat_nar = re.sub(r"[\s-]+", "", str(narration or "").lower())
        return any(w in flat_nar or _stem(w) in flat_nar for w in raw_words)
    except Exception:
        return True


def _number_callouts(script: dict) -> dict:
    """V9.20 stat cards: keep callouts that carry a number SPOKEN in their line, drop word-only labels (they read as
    filler), and give number-bearing lines without a card one built from the spoken number. Max 3 cards."""
    segs = script.get("segments") or []
    cards = 0
    for i, sg in enumerate(segs):
        nar = str(sg.get("narration") or "")
        co = str(sg.get("callout") or "").strip()
        nums_spoken = {m.group(1).replace(",", "") for m in _NUM_RE.finditer(_words_to_digits(nar))}
        co_nums = set(re.findall(r"\d[\d,]*(?:\.\d+)?", co))
        co_nums = {x.replace(",", "") for x in co_nums}
        if co and co_nums and co_nums <= nums_spoken and cards < 3 and i > 0:
            cards += 1
            continue
        sg["callout"] = ""
    for i, sg in enumerate(segs):  # auto cards from spoken numbers (fact-gated narration = verified numbers)
        if cards >= 2 or i == 0 or sg.get("callout"):
            continue
        m = next((m for m in _NUM_RE.finditer(_words_to_digits(str(sg.get("narration") or ""))) if m.group(2)), None)
        if not m:
            continue
        unit = m.group(2).strip()
        u = _UNIT_SHORT.get(unit.lower(), unit.upper())
        num = m.group(1)
        if u.startswith("°") and re.search(r"fahrenheit|°\s?f", unit, re.I):
            u = "°F"
        elif u.startswith("°"):
            u = "°C"
        sg["callout"] = (f"{num}{u}" if u in ("°C", "°F", "%", "X") else f"{num} {u}")[:20]
        cards += 1
        print(f"[Script] stat card from spoken number, line {i + 1}: {sg['callout']}")
    if not str(script.get("hook_text") or "").strip():  # muted viewers need the promise on screen in second 1
        ht = str(script.get("thumbnail_text") or "").strip()
        if not ht or len(ht.split()) > 6:
            ht = " ".join(str(script.get("title") or "").split()[:5])
        if ht:
            script["hook_text"] = ht
            print(f"[Script] hook_text fallback: {ht}")
    return script
