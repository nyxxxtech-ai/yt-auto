import os
import re
import json
from pipeline.config import (
    TOPIC_LOG_SIZE,
    CHANNEL_BOUNDARY,
    CHANNEL_SUBCLUSTERS,
    RICH_FALLBACK_TOPICS,
    CHANNEL_NICHE,
)
from pipeline.gemini import GeminiClient, _robust_json_loads


def get_keywords(text: str) -> set:
    text = text.lower()
    words = re.findall(r'\b[a-z0-9-]{3,}\b', text)
    stopwords = {
        "the", "and", "for", "with", "from", "that", "this", "these", "those",
        "how", "why", "what", "who", "whom", "which", "where", "when", "actually",
        "about", "would", "could", "should", "your", "them", "they", "their",
        "into", "than", "more", "most", "over", "under", "uses", "used", "using",
        "make", "makes", "making", "made", "just", "only", "even", "every", "other",
        "real", "true", "inside", "outside", "around", "without", "during", "through",
        "against", "before", "after", "within", "across", "between", "its", "his", "her",
        "out", "off", "are", "was", "were", "can", "will", "not", "all", "one", "two",
        "very", "such", "like", "then", "also", "extreme", "faster", "slower", "tiny",
        "huge", "giant", "force", "forces", "forcing", "turn", "turns", "turning",
        "reveals", "bizarre", "counterinteractive", "counterintuitive", "little-known", "fact", "science",
        "people", "scientists", "discovered", "discovery", "reveal", "unlocks",
        "unlocked", "unlocking", "understanding", "mechanism", "theory", "phenomenon"
    }
    return {w for w in words if w not in stopwords}


def validate_topic_boundary(topic_text: str, boundary: dict) -> tuple[bool, str]:
    """
    Strictly validates that topic_text belongs to the channel's designated niche
    and does not contain forbidden keywords from other channel domains.
    """
    if not topic_text or len(topic_text.strip()) < 10:
        return False, "Topic text is empty or too short (<10 chars)"

    clean_text = " " + re.sub(r'[^a-z0-9\s-]', ' ', topic_text.lower()) + " "

    for kw in boundary.get("negative_keywords", []):
        kw_clean = kw.lower().strip()
        if not kw_clean:
            continue
        pattern = r'\b' + re.escape(kw_clean) + r'\b'
        if re.search(pattern, clean_text):
            return False, f"Matched forbidden keyword: '{kw}'"

    return True, ""


def is_duplicate(new_topic: str, published: list[str]) -> bool:
    new_keys = get_keywords(new_topic)
    if not new_keys:
        return False

    new_norm = re.sub(r'[^a-z0-9]', '', new_topic.lower())
    for old_topic in published:
        old_norm = re.sub(r'[^a-z0-9]', '', old_topic.lower())
        if new_norm in old_norm or old_norm in new_norm:
            print(f"[Similarity Check] Rejecting topic '{new_topic}' — substring match with: '{old_topic}'")
            return True

        old_keys = get_keywords(old_topic)
        overlap = new_keys.intersection(old_keys)
        if len(overlap) >= 3 or (len(new_keys) > 0 and len(overlap) / len(new_keys) >= 0.4):
            print(f"[Similarity Check] Rejecting topic '{new_topic}' due to overlap {overlap} with: '{old_topic}'")
            return True
    return False


def get_next_fallback_topic(format_type: str, current_subcluster: str, published: list[str], start_idx: int = 0) -> tuple[dict, int]:
    """
    Rotates through RICH_FALLBACK_TOPICS to find a fresh, non-duplicate topic.
    Guarantees no infinite repeating of a single topic.
    """
    # V7: stock-verified FILMABLE pool first (every entry has a literal subject + >=3 shots that
    # really exist on Pexels/Pixabay). The legacy abstract pool (quantum Zeno, time crystals...)
    # produced unmatched B-roll whenever Gemini was down.
    try:
        import json as _json
        _fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "filmable_topics.json")
        with open(_fp) as _f:
            _pool = _json.load(_f).get(os.environ.get("CHANNEL_NICHE") or CHANNEL_NICHE, [])
        _fresh = [t for t in _pool if not is_duplicate(t["topic"], published)]
        if not _fresh and _pool:
            # all used once: the least-recently-used FILMABLE topic beats any abstract legacy topic
            def _last_use(t):
                return max((i for i, x in enumerate(published) if x == t["topic"]), default=-1)
            _fresh = [min(_pool, key=_last_use)]
        if _fresh:
            import random as _r
            try:
                from pipeline import topic_ledger as _tlp
                _fresh_ledger = _tlp.keep(_fresh)
                if _fresh_ledger:
                    _fresh = _fresh_ledger
            except Exception:
                pass
            pick = dict(_r.choice(_fresh))
            pick.setdefault("subcluster", current_subcluster)
            print(f"[Phase1] Filmable fallback pool -> {pick['topic'][:70]} (subject={pick['subject']})")
            return pick, (start_idx + 1) % max(1, len(_pool))
    except Exception as _fe:
        print(f"[Phase1] filmable pool note: {_fe}")

    total = len(RICH_FALLBACK_TOPICS)
    for offset in range(total):
        idx = (start_idx + offset) % total
        cand = RICH_FALLBACK_TOPICS[idx]
        if cand.get("for_format", "both") in (format_type, "both"):
            if not is_duplicate(cand["topic"], published):
                next_idx = (idx + 1) % total
                cand_copy = dict(cand)
                if not cand_copy.get("subcluster"):
                    cand_copy["subcluster"] = current_subcluster
                return cand_copy, next_idx

    # If all appear in published history, select the one whose MOST RECENT use is oldest.
    # V6 FIX: the old code compared FIRST appearance (list.index), which re-appending never
    # changes -> the same topic won every run (e.g. one topic picked 42x out of 90 on ch5).
    best_idx = start_idx % total
    oldest_last = float('inf')
    for idx in range(total):
        cand = RICH_FALLBACK_TOPICS[idx]
        if cand.get("for_format", "both") not in (format_type, "both"):
            continue
        topic_str = cand["topic"]
        last = max((i for i, t in enumerate(published) if t == topic_str), default=-1)
        if last < oldest_last:
            oldest_last = last
            best_idx = idx

    cand_copy = dict(RICH_FALLBACK_TOPICS[best_idx])
    next_idx = (best_idx + 1) % total
    return cand_copy, next_idx


def novelty_filter(items: list, niche: str, client=None) -> list:
    """V9.51 INDEPENDENT novelty check. The generator grades its own 'common_knowledge' (lenient), and the static pool
    is never graded at all - a candle's blue base (school chemistry) reached a demo. A separate skeptical editor
    judges every candidate; school-level or widely-known facts are dropped. Unavailable -> items unchanged."""
    items = [it for it in (items or []) if isinstance(it, dict) and it.get("topic")]
    if not items or os.environ.get("NOVELTY_CHECK", "1") != "1":
        return items
    try:
        client = client or GeminiClient()
        listing = "\n".join(f"{i}. {it['topic']}" for i, it in enumerate(items))
        p = (f"You are a skeptical editor for a {niche} YouTube Shorts channel for curious ADULTS. Judge each topic's CORE "
             "FACT honestly:\n- school: true if it is taught in a typical school curriculum up to age 16, or appears on "
             "common 'did you know' / kids' trivia lists.\n- known_pct: % of adults who already know the core fact (be "
             "strict: 'blue base of a candle flame is hottest' ~55, 'ice floats because it is less dense' ~90, "
             "'water droplets skate on a very hot pan' ~25).\n- wow: 1-10, would an educated adult say 'wait, really?' "
             f"and send it to a friend.\n{listing}\n"
             'Return ONLY JSON: {"items": [{"i": 0, "school": false, "known_pct": 20, "wow": 7}]}')
        v = _robust_json_loads(client.generate_text(p, use_grounding=False, temperature=0.1)) or {}
        _its = v if isinstance(v, list) else (v.get("items") or [])  # V10.19: models sometimes return the bare list
        verdict = {int(x.get("i")): x for x in _its if isinstance(x, dict) and str(x.get("i", "")).isdigit()}
    except Exception as e:
        print(f"[Novelty] check unavailable: {e}")
        return items
    if not verdict:
        return items
    keep = []
    max_known = float(os.environ.get("NOVELTY_MAX_KNOWN", "30"))
    for i, it in enumerate(items):
        x = verdict.get(i) or {}
        try:
            kp, wow = float(x.get("known_pct", 0)), float(x.get("wow", 10))
        except (TypeError, ValueError):
            kp, wow = 0.0, 10.0
        school = str(x.get("school")).lower() == "true"
        if school or kp > max_known or wow < 6:
            print(f"[Novelty] dropped ({'school' if school else ''} {kp:.0f}% know it, wow {wow:.0f}): {it['topic'][:80]}")
            continue
        it["novelty"] = {"known_pct": kp, "wow": wow}
        keep.append(it)
    return keep


def select_topic(format_type: str) -> dict:
    # ── 1. Load published topics log ─────────────────────────────────────────
    topic_log_path = "published_topics.json"
    if os.path.exists(topic_log_path):
        try:
            with open(topic_log_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                published = data.get("topics", [])
                subcluster_idx = data.get("subcluster_idx", 0)
                fallback_idx = data.get("fallback_idx", 0)
                call_count = data.get("call_count", 0)
        except Exception as e:
            print(f"Warning: Failed to load published topics: {e}")
            published = []; subcluster_idx = 0; fallback_idx = 0; call_count = 0
    else:
        published = []; subcluster_idx = 0; fallback_idx = 0; call_count = 0

    recent_topics = published[-TOPIC_LOG_SIZE:]
    call_count += 1

    # ── 2. Determine active subcluster + trending vs evergreen ──────────────
    current_subcluster = CHANNEL_SUBCLUSTERS[subcluster_idx % len(CHANNEL_SUBCLUSTERS)]
    # V6: 1 in 4 calls is trending. 2-of-3 "last 24-48h" searches inside academic sub-clusters
    # produced lab-paper jargon topics with no everyday hook and no filmable footage.
    is_trending = (call_count % 4 == 0)

    boundary = CHANNEL_BOUNDARY
    niche_name = boundary["name"]
    allowed_desc = boundary["niche_description"]
    strict_negatives = "\n".join(f"- {rule}" for rule in boundary["strict_negative_constraints"])

    if is_trending:
        topic_instruction = (
            f"Use Google Search to find mind-blowing, verified recent discoveries, breakthroughs, or events from the last 24-48 hours specifically about '{current_subcluster}'. "
            f"Generate 5 TRENDING topics that reveal a startling reality normal people did NOT know but DEEPLY WANT TO KNOW. "
            f"STRICT RULES: Must be a concrete, verified true subject with massive visual curiosity. "
            f"FORBIDDEN: Dry municipal logistics, pavement/freight axle load limits, routine regulatory paperwork, or boring corporate filings. "
            f"Every topic must make an average person say: 'Wait, is that actually real?!'"
        )
    else:
        topic_instruction = (
            f"Generate 5 fascinating, real-world EVERGREEN topics specifically about '{current_subcluster}'. "
            f"CRITICAL REQUIREMENTS: "
            f"1. HIGH-CURIOSITY SECRET: Must reveal something surprising but literally true that most people do not know; the strongest claim must survive a fact-checker unchanged, and real footage of it must exist. "
            f"2. FORBIDDEN: Boring bureaucratic logistics (e.g. airport tarmac pavement degradation, freight axle weight limits, routine municipal maintenance) and generic textbook summaries. "
            f"3. REQUIRED: A specific real-world anomaly, unbelievable physical fact, corporate trade secret, or mind-bending paradox. "
            f"4. For curious ADULTS: an adult with no special background instantly grasps why it is surprising, but the fact itself is NOT taught in school and is NOT on 'did you know' kids' trivia lists (V9.51: a candle's hot blue base is school science - rejected). Zero academic jargon."
        )

    # V9.35: the "can it be filmed TODAY" rule depends on the niche. Science/nature/engineering: a recurring thing.
    # History/business: the story may be in the past, but the SUBJECT on screen must exist and be filmed today.
    _nk = (os.environ.get("CHANNEL_NICHE") or CHANNEL_NICHE or "").lower()
    if _nk in ("history", "business"):
        filmable_rule = (
            "- V9.35 FILMABLE TODAY: the story may be about the past, but the SUBJECT on screen must be a thing that\n"
            "  EXISTS NOW and is filmed often (a building, ruin, bridge, ship, artefact, coin, product, factory, port,\n"
            "  city, landscape, machine). Never a story told only through one past event with no surviving footage\n"
            "  (a battle, a lost ship, a meeting, a deal): only paintings and movie re-creations exist for it.")
    else:
        filmable_rule = (
            "- V9.34: the subject must be something that HAPPENS AGAIN and is filmed today. Never ONE past event,\n"
            "  disaster or record (\"the 1958 Lituya Bay mega-tsunami\", \"the Tunguska blast\"): only movie\n"
            "  re-creations exist. Never an effect no camera sees (a supersonic shockwave inside an avalanche); tell the\n"
            "  fact through what cameras DO show.")

    # ── 3. Build Gemini prompt with airtight channel boundaries ──────────────
    try:  # V10: subjects whose real footage recently could not carry a Short (topic ledger)
        from pipeline import topic_ledger as _tl
        _nf = _tl.avoid_hint()
    except Exception:
        _nf = ""
    _nf_line = (f"\nThese subjects were recently tried and had NO usable real footage; do not propose them or close "
                f"variants: {_nf}\n") if _nf else ""
    try:  # V10.11 footage-led topics: subjects whose real footage is PROVEN in our libraries
        _pv = _tl.proven_hint()
    except Exception:
        _pv = ""
    if _pv:
        _nf_line += (f"\nPROVEN-FOOTAGE SUBJECTS (real licensed footage of these already carried a full storyboard): {_pv}\n"
                     "At least 3 of your 6 topics must be a NEW, surprising, non-school angle on one of these subjects "
                     "(a different fact from the recently published topics above). Rare phenomena almost nobody filmed "
                     "(e.g. snow rollers, a one-off lab effect) produce no video: put the surprise in the ANGLE, on a "
                     "subject cameras love.\n")
    prompt = f"""You are the Lead Curiosity & Topic Discovery Specialist for YouTube Channel: '{niche_name}'.
Your absolute mandate is to discover INCREDIBLY COOL, UNKNOWN, HIGH-INTRIGUE secrets that ordinary people DEEPLY want to know about.

CHANNEL NICHE SCOPE:
{allowed_desc}

ACTIVE TARGET SUB-CLUSTER:
"{current_subcluster}"

{topic_instruction}

STRICT CHANNEL BOUNDARY & NEGATIVE CONSTRAINTS (MANDATORY — ZERO TOLERANCE):
{strict_negatives}

THE "MIND-BLOWN" TOPIC MANDATE (ZERO GENERIC SLOP):
1. ZERO COMMON KNOWLEDGE: Absolutely reject topics taught in standard school textbooks or widely known internet trivia (e.g. "honey never spoils", "sharks don't sleep", "whales are big", "how bridges are built"). The topic MUST reveal something most educated adults do not know, and must be literally true.
2. THE PHYSICAL PARADOX: The best topics pit two seemingly impossible physical realities against each other:
   - "The organism that snaps its own bones to use them as external claws"
   - "The glass teardrop that shatters a bullet but turns to powder with a tiny scratch"
   - "The machine so precise that a 1-nanometer mirror shift halts global smartphone supply"
   - "Why airlines deliberately sell 10% more tickets than physical seats on every flight"
   - "The ancient sword alloy that modern supercomputers still cannot replicate"
3. CONCRETE NAMED ANCHOR: Always name the exact real-world organism (with common or binomial name), specific machine, alloy, cartel, or event. Never use vague generalities like 'an animal' or 'scientists found a machine'.
4. INSTANT CURIOSITY TEST: Would someone scrolling TikTok or YouTube Shorts at 1 AM immediately stop and text this to a friend? If no, DISCARD IT.
5. ZERO DRY LOGISTICS: Strictly forbidden are municipal pavement reports, airport tarmac weight regulations, dry corporate filings, or generic textbook definitions.
6. FILMABILITY (MANDATORY): A Short is a VISUAL medium. Only propose topics whose story can be told with REAL video footage that exists in stock/archival libraries (animals, machines, places, materials, processes, weather, people working). Reject topics that are mostly invisible (abstract theory, quantum states, internal corporate deals, legal rulings) unless every beat can still be shown with concrete footage. Strongly prefer subjects that many people have FILMED and shared openly: NASA/ESA/NOAA/USGS footage, well-known wildlife behaviour, famous machines and places, classic experiments educators film (slow motion, macro, timelapse). Avoid "newly discovered"/"breakthrough" lab results: nobody has filmed them yet.

Do NOT suggest any topic similar to these recently published topics:
{json.dumps(recent_topics, indent=2)}
{_nf_line}
BROAD APPEAL (MANDATORY): The audience is ordinary people scrolling at 1 AM, not specialists. Prefer stories with a visible ACTION or RESULT on camera over abstract properties of materials. Reject topics that only matter inside a lab.

Return ONLY a raw JSON array of 6 objects. No markdown, no preamble.
Each object must have exactly these fields:
- "topic": specific, punchy curiosity subject naming the real anomaly or object (15-25 words max)
- "short_hook": one bold declarative statement, 8 words or less, subject + oddity in the first 4 words (never a question, no hype adjectives)
- "surprise_metric": one verified jaw-dropping number/scale anchor if available (e.g. "99.8% AIR", "-273.15°C", "100x STEEL") or short 2-word metric
- "hook_type": one of "curiosity_gap", "contrarian", "time_pressure", "self_identification", "narrative_pull"
- "for_format": "short", "long", or "both"
- "subcluster": "{current_subcluster}"
- "everyday_anchor": the ordinary object or experience a 12-year-old already knows that this story connects to (e.g. "your phone battery", "a frying pan", "a supermarket receipt"). Empty = reject.
- "plain_title": the topic restated in <= 8 words with ZERO technical terms (no element names, no Latin, no acronyms).
- "appeal": integer 1-10, how likely a NON-enthusiast stops scrolling. Be harsh: lab-only phenomena with no everyday consequence score <= 4.
- "share": integer 1-10, would a viewer SEND this to a friend ("you have to see this")? High = a jaw-drop visual + a fact
  that changes how they see something they meet in daily life or in the news. Low = interesting but forgettable.
- TOPIC LEVEL (V9.22): the topic is a surprising, TRUE fact about a subject that thousands of people have filmed
  (thermite, lightning, a hummingbird, a sinkhole). Never pin it to ONE specific staged setup the footage must match
  ("thermite through an ENGINE BLOCK", "a goldfish frozen in a LAB"): name the phenomenon, not one experiment.
- SUBJECT = something ordinary viewers have SEEN filmed many times (an animal, a plant, weather, a place, a famous
  machine or building, a kitchen/household thing, the sky). A named lab effect, instability or specialty material
  ("Kaye effect", "Saffman-Taylor instability", "magnetorheological fluid") is NOT a subject - almost nobody has filmed
  it. Put the surprising fact on an everyday subject instead ("shampoo poured on a plate can jump back up").
{filmable_rule}
- NEVER a topic that harms or endangers an animal or a person for show (no freezing/burning/shocking live animals).
- "common_knowledge": integer 0-100, honest % of adults who ALREADY know the core fact (school-textbook facts like "ice floats because it is less dense", "the moon illusion", "fireworks colors come from metals" score >= 60). Aim for <= 25: a surprising twist on a familiar, filmable thing.
- "subject": the 1-3 word physical subject the whole video is about (e.g. "mantis shrimp", "ferrofluid", "Bagger 293").
- "shot_list": 4 strings, each a 2-4 word stock-footage search query that LITERALLY shows the subject itself doing the thing in the story. At least 3 of the 4 must contain the subject word(s) (e.g. "mantis shrimp strike", "mantis shrimp close up", "ferrofluid spikes magnet"). NO metaphor or stand-in shots (no "alarm clock" for time, no "smartphone" for signals, no "surprised face").
"""

    print(f"[Phase1] Requesting topics for {niche_name} — subcluster: '{current_subcluster}' | trending: {is_trending}")
    client = GeminiClient()
    topics_list = []
    try:
        # Real Google Search grounding works natively on gemini-2.5-flash when is_trending=True
        response_text = client.generate_text(
            prompt,
            use_grounding=is_trending,
            temperature=0.75,
            model=("gemini-2.5-flash" if is_trending else None),
        )
        parsed = _robust_json_loads(response_text)
        if isinstance(parsed, list) and parsed:
            topics_list = parsed
    except Exception as e:
        print(f"[Phase1] Error fetching or parsing topics from Gemini: {e}")

    # ── 4. Filter generated topics: boundary validation + deduplication ───────
    selected_topic = None
    # V6: rank valid candidates by how many of their planned shots have real licensed footage
    try:
        from pipeline.visual_feasibility import rank_candidates
        # V9.11 (user: no 6th/7th-grade topics): drop facts most adults already know
        def _ck(it):
            try:
                return float(it.get("common_knowledge"))
            except (TypeError, ValueError):
                return 30.0
        _obvious = [it for it in topics_list if isinstance(it, dict) and _ck(it) > 40]
        for it in _obvious:
            print(f"[Phase1] too obvious ({_ck(it):.0f}% already know it): {str(it.get('topic', ''))[:70]}")
        topics_list = [it for it in topics_list if isinstance(it, dict) and _ck(it) <= 40]
        _novel = novelty_filter(topics_list, niche_name, client) if topics_list else []
        if not _novel:  # all candidates were obvious or dropped as school-level: one deeper batch before giving up
            try:
                _deeper = prompt + ("\nCRITICAL: the previous batch was school-level / widely known. Go DEEPER: facts "
                                    "fewer than 1 in 4 adults know, still literally true and filmable.")
                _p2 = _robust_json_loads(client.generate_text(_deeper, use_grounding=False, temperature=0.8))
                if isinstance(_p2, list):
                    _p2 = [it for it in _p2 if isinstance(it, dict) and _ck(it) <= 45]
                    _novel = novelty_filter(_p2, niche_name, client)
            except Exception as _de:
                print(f"[Novelty] deeper batch failed: {_de}")
        if _novel:
            topics_list = _novel
        for it in topics_list:
            if isinstance(it, dict):
                try:
                    _sh = max(1.0, min(10.0, float(it.get("share", 5))))
                    it["appeal"] = float(it.get("appeal", 5)) * (1.0 - min(60.0, _ck(it)) / 150.0) * (0.7 + 0.06 * _sh)
                except (TypeError, ValueError):
                    pass
        _valid = [it for it in topics_list if isinstance(it, dict)
                  and it.get("for_format", "both") in (format_type, "both")
                  and validate_topic_boundary(it.get("topic", "").strip(), boundary)[0]
                  and not is_duplicate(it.get("topic", "").strip(), published)]
        try:  # V10: never re-scout a topic whose footage already failed (topic ledger)
            from pipeline import topic_ledger as _tl
            _valid = _tl.keep(_valid)
        except Exception:
            pass
        if _valid:
            topics_list = rank_candidates(_valid)
    except Exception as _vf_err:
        print(f"[Feasibility] ranking skipped: {_vf_err}")
    _weak_pick = None
    for item in topics_list:
        if not isinstance(item, dict):
            continue
        if item.get("for_format", "both") not in (format_type, "both"):
            continue
        topic_title = item.get("topic", "").strip()
        is_valid, reason = validate_topic_boundary(topic_title, boundary)
        if not is_valid:
            print(f"[Phase1 Boundary Filter] Dropping off-niche candidate '{topic_title}': {reason}")
            continue
        if is_duplicate(topic_title, published):
            continue
        if "visual_score" in item and float(item.get("visual_score") or 0) < 0.25 and not (item.get("census") or {}).get("ok"):
            _weak_pick = _weak_pick or item
            continue
        selected_topic = item
        # V8.7: keep the other vetted finalists; if the storyboard rejects this one, run_generate tries these
        # (already census-ranked, on-niche, non-duplicate, not blocked by ledger) before the static filmable pool.
        try:
            from pipeline import topic_ledger as _tl_alt
        except Exception:
            _tl_alt = None
        selected_topic["_alternates"] = [
            dict((k, v) for k, v in it.items() if k != "_alternates") for it in topics_list
            if isinstance(it, dict) and it is not item and it.get("for_format", "both") in (format_type, "both")
            and validate_topic_boundary(it.get("topic", "").strip(), boundary)[0]
            and not is_duplicate(it.get("topic", "").strip(), published)
            and (not _tl_alt or not _tl_alt.blocked(it.get("topic", ""), it.get("subject", "")))][:3]
        break

    # Retry loop if all candidate topics were off-niche or duplicates
    attempts = 0
    while not selected_topic and attempts < 2:
        attempts += 1
        print(f"[Phase1] Retrying topic generation with stricter boundary enforcement (Attempt {attempts}/2)...")
        retry_prompt = prompt + "\nCRITICAL: The previous candidates were rejected for being off-niche or duplicates. Stay 100% strictly within " + current_subcluster
        try:
            response_text = client.generate_text(retry_prompt, use_grounding=False, temperature=0.75 + (attempts * 0.05))
            new_list = _robust_json_loads(response_text)
            if isinstance(new_list, list):
                try:
                    from pipeline import topic_ledger as _tl_r
                except Exception:
                    _tl_r = None
                _cand_retry = [
                    it for it in new_list
                    if isinstance(it, dict)
                    and it.get("for_format", "both") in (format_type, "both")
                    and validate_topic_boundary(it.get("topic", "").strip(), boundary)[0]
                    and not is_duplicate(it.get("topic", "").strip(), published)
                    and (not _tl_r or not _tl_r.blocked(it.get("topic", ""), it.get("subject", "")))
                ]
                if _cand_retry:
                    _cand_retry = novelty_filter(_cand_retry, niche_name, client) or _cand_retry
                    try:
                        from pipeline.visual_feasibility import rank_candidates
                        _cand_retry = rank_candidates(_cand_retry)
                    except Exception:
                        pass
                    if _cand_retry:
                        selected_topic = _cand_retry[0]
        except Exception as e:
            print(f"[Phase1] Error during retry topic generation: {e}")

    if not selected_topic and _weak_pick:
        selected_topic = _weak_pick
    # ── 5. Rich fallback pool if Gemini failed or produced off-niche output ───
    if not selected_topic:
        print(f"[Phase1] Using verified non-duplicate topic from {niche_name} RICH_FALLBACK_TOPICS pool...")
        selected_topic, next_fallback_idx = get_next_fallback_topic(
            format_type=format_type,
            current_subcluster=current_subcluster,
            published=published,
            start_idx=fallback_idx
        )
        fallback_idx = next_fallback_idx
    else:
        fallback_idx = (fallback_idx + 1) % len(RICH_FALLBACK_TOPICS)

    print(f"[Phase1] Final Selected Topic: {selected_topic['topic']}")

    # ── 6. Persist state ──────────────────────────────────────────────────────
    published.append(selected_topic["topic"])
    published = published[-TOPIC_LOG_SIZE:]
    next_subcluster_idx = (subcluster_idx + 1) % len(CHANNEL_SUBCLUSTERS)

    with open(topic_log_path, "w", encoding="utf-8") as f:
        json.dump({
            "topics": published,
            "subcluster_idx": next_subcluster_idx,
            "fallback_idx": fallback_idx,
            "call_count": call_count
        }, f, indent=2)
        f.write("\n")

    return selected_topic


def record_published_topic(topic_title: str) -> None:
    """Append an adopted alternate/retargeted topic to published_topics.json so future deduplication sees it."""
    t = str(topic_title or "").strip()
    if not t:
        return
    topic_log_path = "published_topics.json"
    try:
        data = json.load(open(topic_log_path, encoding="utf-8")) if os.path.exists(topic_log_path) else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    topics = list(data.get("topics") or [])
    if t not in topics[-10:]:
        topics.append(t)
        data["topics"] = topics[-TOPIC_LOG_SIZE:]
        tmp = topic_log_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, topic_log_path)
