"""
pipeline/surgical_repair.py
High-precision surgical clip replacement, video re-edition, and Judge AI re-verification engine.

Guarantees:
1. NEVER fully discard a video over a single unmatched or rejected clip.
2. Surgically isolate only the failed segments.
3. Search for alternative matching documentary video clips across YouTube, Wikimedia, Archive, and Pexels.
4. Gate every candidate with Gemini Flash Vision (rejecting anime, fantasy, text watermarks).
5. If external search fails, extract an authentic 1080p frame from an adjacent approved segment with opposing Ken Burns motion.
6. Surgically re-assemble the video track via FFmpeg.
7. Re-verify the overall video with Judge AI to confirm score >= 85 and status == 'PASSED'.
"""

import os
import sys
import json
import time
import re
import subprocess
from typing import Tuple, List, Dict, Any, Optional

from pipeline.phase7_assemble import get_wav_duration, get_video_duration, assemble_video
from pipeline.phase4_broll import (
    _youtube_candidates,
    _wikimedia_video,
    _archive_video,
    _pexels_candidates,
    _pixabay_candidates,
    _coverr_video,
    _download_video_robust,
    _deep_inspect_video_frames,
    _verify_image_file_with_vision,
    _image_to_ken_burns_video,
    _sanitize_broll_query,
    _candidate_fingerprint
)


def _generate_surgical_queries(seg: Dict[str, Any], topic: str, channel: str, report: Optional[Dict[str, Any]]) -> List[str]:
    """
    Generate high-precision, concrete physical entity search queries targeting authentic documentary footage.
    """
    narration = seg.get("narration") or seg.get("text") or ""
    base_query = seg.get("broll_query") or (seg.get("broll_queries")[0] if seg.get("broll_queries") else "")
    queries = []

    # 1. High-precision LLM query repair if Gemini is reachable
    try:
        from pipeline.gemini import GeminiClient
        client = GeminiClient()
        critique = ""
        if report:
            critique = " ".join(report.get("issues", [])) or report.get("reason", "")
        
        prompt = f"""You are an elite archival documentary researcher surgically repairing an unmatched video clip.
DOCUMENTARY TOPIC: "{topic}"
NICHE: "{channel}"
SEGMENT NARRATION: "{narration}"
PREVIOUS QUERY THAT FAILED: "{base_query}"
JUDGE AI CRITIQUE: "{critique}"

Generate 4 CONCRETE, PHYSICAL OBJECT search queries (2-4 words each) that directly match what the voiceover describes.
Rules:
- STRICTLY target real-world physical machinery, natural organisms, historical artifacts, or scientific experiments visible on camera.
- NO abstract metaphors, NO anime, NO conceptual buzzwords (NO 'mystery unfolds', 'unprecedented breakthrough', 'secret key').
Return ONLY a valid JSON list of 4 string queries."""
        resp = client.generate_text(prompt, temperature=0.1)
        m = re.search(r'\[.*\]', resp, re.DOTALL)
        if m:
            smart_list = json.loads(m.group(0))
            for item in smart_list:
                if isinstance(item, str) and item.strip() and item.strip() not in queries:
                    queries.append(item.strip())
    except Exception as e:
        print(f"[Surgical Action] LLM query synthesis note: {e}")

    # 2. Add alternative queries already in script
    for alt in (seg.get("broll_queries") or []):
        sq = _sanitize_broll_query(alt)
        if sq and sq not in queries:
            queries.append(sq)

    # 3. Core physical noun heuristics
    stop_words = {
        "this", "that", "these", "those", "when", "where", "which", "what", "how", "why",
        "about", "above", "across", "after", "again", "against", "because", "before", "being",
        "below", "between", "both", "during", "each", "every", "first", "from", "further",
        "here", "into", "more", "most", "other", "some", "such", "than", "then", "there",
        "through", "under", "until", "very", "with", "without", "could", "would", "should",
        "might", "must", "shall", "will", "video", "footage", "real", "authentic", "4k", "hd"
    }
    clean_narration = re.sub(r'[^a-zA-Z0-9\s]', ' ', narration).lower()
    words = [w for w in clean_narration.split() if len(w) > 3 and w not in stop_words]

    if len(words) >= 2:
        queries.append(f"{words[0]} {words[1]}")
        queries.append(f"{words[0]} {words[-1]}")
    if len(words) >= 3:
        queries.append(f"{words[0]} {words[1]} {words[2]}")

    # 4. Documentary anchor combinations
    if base_query:
        clean_base = _sanitize_broll_query(base_query)
        if clean_base and clean_base not in queries:
            queries.append(clean_base)
        queries.append(f"{_sanitize_broll_query(topic)} {clean_base}".strip())
        queries.append(f"documentary {clean_base}".strip())

    return [q for q in queries if q and len(q.split()) >= 1][:8]


def _apply_donor_frame_fallback(
    seg_idx: int,
    script: Dict[str, Any],
    out_path: str,
    w: int,
    h: int,
    dur: float,
    channel: str,
    topic: str = "",
    extra_queries: Optional[List[str]] = None,
    used_urls: Optional[set] = None,
    allow_donor_crop: bool = True,
    failed_segs: Optional[List[int]] = None,
) -> bool:
    """
    Source a curated archival/stock photograph for the repaired segment with vision verification,
    generating paired 2.5D depth Shot B parallax. Falls back to adjacent donor crop or evidence
    plate only when allow_donor_crop=True and all photo archives miss.
    """
    segments = script.get("segments", [])
    num_segs = len(segments)

    donor_frame = f"output/surgical_donor_{seg_idx}.jpg"
    frame_extracted = False

    seg = segments[seg_idx] if seg_idx < num_segs else {}
    seg_q = (
        seg.get("broll_query")
        or (seg.get("broll_queries")[0] if seg.get("broll_queries") else "")
        or seg.get("narration", "")
    )
    seg_narr = seg.get("narration", "")
    search_pool = []
    # V11: prioritize fresh surgical queries ahead of stale failed seg_q (avoid searching 'iron slag hand' again)
    raw_cands = list(extra_queries or []) + ([] if extra_queries else [seg_q])
    for q_cand in raw_cands:
        qc = (q_cand or "").strip()
        if qc and qc.lower() not in {x.lower() for x in search_pool}:
            search_pool.append(qc)

    # Priority 1: Verified Wikipedia / Pexels Photo / Pixabay Photo / Openverse / Wikimedia archival photos
    if search_pool:
        try:
            from pipeline.phase4_broll import (
                _wikipedia_hd_image, _save_broll_source_meta, fetch_best_open_image_batch, _sanitize_broll_query,
            )
            from pipeline.editorial_overlays import render_archival_print_lift
            _fb_deadline = time.monotonic() + 35.0
            for q_try in search_pool[:2]:
                if frame_extracted or time.monotonic() > _fb_deadline:
                    break
                _sq_try = _sanitize_broll_query(q_try) or q_try
                print(f"  [Surgical Fallback] Batch web photo scan for '{_sq_try}'...")
                # Encyclopedia articles rarely hold dynamic action shots (waves/impact -> Lexie Hull); reserve Wiki for named entities.
                _has_named = bool(re.search(r"(?<=\s)[A-Z][a-z]{2,}", q_try.strip()))
                if not _has_named:
                    _subj_src = ""
                    if os.path.exists("output/footage_plan.json"):
                        try:
                            _subj_src = str(json.load(open("output/footage_plan.json")).get("subject") or "")
                        except Exception:
                            pass
                    if not _subj_src and topic and len(topic.split()) <= 4:
                        _subj_src = topic
                    if _subj_src:
                        _has_named = any(len(w) >= 4 and w in q_try.lower() for w in re.findall(r"[a-z]+", _subj_src.lower()))
                if _has_named and _wikipedia_hd_image(_sq_try, donor_frame, used_urls=used_urls, topic=_sanitize_broll_query(topic), narration=seg_narr):
                    if os.path.exists(donor_frame) and os.path.getsize(donor_frame) > 10_000:
                        print(f"  [Surgical Fallback] Acquired verified Wikipedia archival image for segment {seg_idx}!")
                        _save_broll_source_meta(seg_idx, "WIKIPEDIA // ARCHIVAL PHOTO", _sq_try)
                        frame_extracted = True
                        break
                if time.monotonic() > _fb_deadline:
                    break
                batch_win = fetch_best_open_image_batch(
                    query=_sq_try, img_path=donor_frame, segment_index=seg_idx,
                    narration=seg_narr, topic=_sanitize_broll_query(topic), channel=channel,
                    format_type="short" if w < h else "long", used_urls=used_urls, min_score=68,
                )
                if batch_win and os.path.exists(donor_frame) and os.path.getsize(donor_frame) > 10_000:
                    frame_extracted = True
                    break
            # Generate crisp 2.5D print-lift Shot B companion from the verified photo
            if frame_extracted and os.path.exists(donor_frame) and os.environ.get("ALLOW_PRINT_LIFT", "0") == "1":
                try:
                    _accent = "#E5483B"
                    try:
                        from pipeline.config import get_channel_profile as _gcp
                        _accent = _gcp(channel).get("badge_border", _accent)
                    except Exception:
                        pass
                    # V6 FIX: arguments were in the wrong order (TypeError silently swallowed -> no Shot B)
                    render_archival_print_lift(donor_frame, _accent, w, h, f"output/broll_{seg_idx}_b_src.jpg", kicker="")
                except Exception:
                    pass
        except Exception as e_wm:
            print(f"  [Surgical Fallback] Archival fallback note: {e_wm}")

    if not frame_extracted and not allow_donor_crop:
        return False

    # Priority 2: Extract a real sharp high-res frame ONLY from an approved, non-failed segment that passes visual dedup
    if not frame_extracted:
        bad_set = set(failed_segs or ())
        candidate_donors = []
        if seg_idx > 0 and (seg_idx - 1) not in bad_set:
            candidate_donors.append(seg_idx - 1)
        if seg_idx + 1 < num_segs and (seg_idx + 1) not in bad_set:
            candidate_donors.append(seg_idx + 1)
        for j in range(num_segs):
            if j not in candidate_donors and j != seg_idx and j not in bad_set:
                candidate_donors.append(j)
        for d_idx in candidate_donors:
            cand_mp4 = f"output/broll_{d_idx}.mp4"
            if os.path.exists(cand_mp4) and os.path.getsize(cand_mp4) > 20_000:
                try:
                    subprocess.run([
                        "ffmpeg", "-y", "-threads", "2", "-ss", "1.2", "-i", cand_mp4,
                        "-vf", "crop=iw*0.64:ih*0.64:iw*0.18:ih*0.16", "-vframes", "1", "-q:v", "2", donor_frame
                    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                    from pipeline.phase4_broll import _validate_and_normalize_image
                    if _validate_and_normalize_image(donor_frame) and _passes_visual_dedup(donor_frame, seg_idx, f"donor seg {d_idx}"):
                        print(f"  [Surgical Fallback] Extracted unique alternate macro angle from approved seg {d_idx} -> seg {seg_idx}.")
                        frame_extracted = True
                        break
                    if os.path.exists(donor_frame):
                        os.remove(donor_frame)
                except Exception:
                    pass

    # Priority 3: High-contrast Vox-style technical blueprint / evidence frame (NEVER dark featureless void!)
    if not frame_extracted:
        try:
            from pipeline.editorial_overlays import render_documentary_evidence_plate
            from pipeline.phase4_broll import _sanitize_broll_query
            clean_head = _sanitize_broll_query(seg_q or topic or "") or f"EXHIBIT 0{seg_idx + 1}"
            render_documentary_evidence_plate(
                headline_text=clean_head, accent_hex="#00E5FF", w=w, h=h,
                out_path=donor_frame, kicker="DOCUMENTARY RECORD",
            )
            if os.path.exists(donor_frame) and os.path.getsize(donor_frame) > 4000:
                print(f"  [Surgical Fallback] Rendered high-contrast evidence plate for seg {seg_idx}.")
                frame_extracted = True
        except Exception as e_ep:
            print(f"  [Surgical Fallback] Evidence plate note: {e_ep}")

    _image_to_ken_burns_video(donor_frame, out_path, w, h, dur, niche=channel, caption="")

    for f_stale in [donor_frame, f"output/broll_{seg_idx}.jpg"]:
        if os.path.exists(f_stale):
            try: os.remove(f_stale)
            except Exception: pass

    return True


def _remove_stale_segment_files(seg_idx: int) -> None:
    """Clear stale clip and metadata artifacts for `seg_idx` prior to replacement."""
    for f_old in (
        f"output/broll_{seg_idx}.mp4", f"output/broll_{seg_idx}_b.mp4", f"output/broll_{seg_idx}_b_src.jpg",
        f"output/broll_{seg_idx}.jpg", f"output/broll_{seg_idx}_norm.mp4",
        f"output/broll_{seg_idx}_normalized.mp4", f"output/broll_{seg_idx}_temp.mp4",
        f"output/broll_{seg_idx}_credit.json", f"output/broll_{seg_idx}_source.json",
        f"output/broll_{seg_idx}_winner.json", f"output/broll_{seg_idx}_card.flag",
    ):
        if os.path.exists(f_old):
            try:
                os.remove(f_old)
            except OSError:
                pass


def _resolve_seg_duration(seg_idx: int, seg: Dict[str, Any]) -> float:
    seg_id = seg.get("id", seg_idx + 1)
    for cand in (f"output/tts_{seg_idx}.wav", f"output/tts_segment_{seg_id}.wav", f"output/tts_{seg_id}.wav"):
        if os.path.exists(cand):
            return get_wav_duration(cand)
    return float(seg.get("duration_target") or 6.0)


def _passes_visual_dedup(media_path: str, seg_idx: int, label: str = "") -> bool:
    try:
        from pipeline import visual_dedup as _vd
        is_dup, dup_i, dup_d = _vd.is_visual_duplicate(media_path, seg_idx)
        if is_dup:
            print(f"  [Surgical Dedup] Rejected {label or 'candidate'} for Seg {seg_idx + 1}: duplicate of Seg {dup_i + 1} (diff={dup_d:.1f})")
            return False
    except Exception:
        pass
    return True


def _extract_issue_for_segment(seg_idx: int, report: Optional[Dict[str, Any]]) -> str:
    if not report:
        return ""
    for iss in (report.get("issues") or []):
        s = str(iss or "")
        if f"Segment {seg_idx + 1}" in s or f"segment {seg_idx + 1}" in s:
            return s
    return str(report.get("reason") or "")[:240]


def replace_single_segment(
    seg_idx: int,
    script: Dict[str, Any],
    format_type: str = "short",
    topic: str = "",
    channel: str = "general",
    report: Optional[Dict[str, Any]] = None,
    used_urls: Optional[set] = None,
    budget_seconds: float = 135.0,
    allow_donor_fallback: bool = True,
) -> bool:
    """
    V11 single-segment surgical swap using diverse multi-angle web sources
    (Pexels, Pixabay, Coverr, Wikimedia, NASA, DVIDS, Europeana, ESO, YouTube CC, HD archives)
    plus mandatory frame inspection & cross-segment pixel-diff deduplication.
    """
    segments = script.get("segments") or []
    if seg_idx < 0 or seg_idx >= len(segments):
        return False
    if used_urls is None:
        used_urls = set()

    seg = segments[seg_idx]
    narration = seg.get("narration") or seg.get("text") or ""
    dur = _resolve_seg_duration(seg_idx, seg)
    w, h = (1080, 1920) if format_type == "short" else (1920, 1080)
    out_path = f"output/broll_{seg_idx}.mp4"
    t_seg_start = time.time()

    # Preserve old URL/source tokens & canonical provider IDs so we never re-pick the failed clip
    for meta_p in (f"output/broll_{seg_idx}_source.json", f"output/broll_{seg_idx}_credit.json"):
        if os.path.exists(meta_p):
            try:
                from pipeline import open_sources as _osrc_sr
                with open(meta_p, "r") as mf:
                    mobj = json.load(mf)
                for u_k in ("url", "source_url", "video_url", "media_url", "media_id"):
                    if mobj.get(u_k):
                        used_urls.update(_osrc_sr.media_tokens(str(mobj[u_k])))
            except Exception:
                pass

    _remove_stale_segment_files(seg_idx)

    issue = _extract_issue_for_segment(seg_idx, report)
    surgical_queries = _generate_surgical_queries(seg, topic, channel, report)
    print(f"\n[Surgical Action] Segment {seg_idx + 1}: diverse web scan...")
    print(f"  Queries: {surgical_queries[:4]}" + (f" | Fix: {issue[:120]}" if issue else ""))

    from pipeline.phase4_broll import (
        fetch_broll,
        _score_candidate,
        _save_broll_source_meta,
    )

    repaired = False
    # Step 1: Multi-angle open/stock diverse scan (Coverr + Pexels + Pixabay + Wikimedia + NASA + DVIDS + Europeana + ESO)
    try:
        from pipeline import open_sources as _osrc
        from pipeline.vision_match import vision_rank_broll_detailed
        import requests as _req

        angles, web_cands = _osrc.diverse_web_broll_scan(
            subject=topic or surgical_queries[0],
            narration=narration,
            query=surgical_queries[0],
            niche=channel,
            issue=issue,
            exclude_ids=used_urls,
            n_per=4,
        )
        for aq in angles:
            if aq not in surgical_queries:
                surgical_queries.append(aq)

        if web_cands:
            web_cands = _osrc.prescreen(
                web_cands[:20], [narration[:180], surgical_queries[0], topic or surgical_queries[0]],
                keep=8, release_after=True,
            )
        # Fetch multi-frame thumbnails/collages and rank in one batch via Gemini Vision
        thumbs, scored_cands = [], []
        for cand in web_cands:
            if _osrc.is_used(cand, used_urls):
                continue
            pfs = [u for _, u in (cand.get("preview_frames") or []) if u]
            if not pfs:
                continue
            try:
                resp = _req.get(pfs[len(pfs) // 2], timeout=8, headers={"User-Agent": _osrc.UA})
                if resp.status_code == 200 and len(resp.content) > 2000:
                    thumbs.append(resp.content)
                    scored_cands.append(cand)
            except Exception:
                continue
            if len(thumbs) >= 8:
                break

        if scored_cands:
            best_idx, match_ok, cand_scores = vision_rank_broll_detailed(
                thumbs, narration, surgical_queries[0], topic=topic,
                titles=[str(c.get("title") or "") for c in scored_cands],
            )
            order = sorted(
                range(len(scored_cands)),
                key=lambda idx: (
                    (cand_scores[idx] if cand_scores and idx < len(cand_scores) else 0),
                    1 if idx == best_idx else 0,
                ),
                reverse=True,
            )
            step1_dl_cap = min(max(budget_seconds * 0.55, 55.0), 75.0)
            dl_tries = 0
            for idx in order[:4]:
                if dl_tries >= 2 and (time.time() - t_seg_start > step1_dl_cap):
                    break
                if dl_tries >= 1 and (time.time() - t_seg_start > min(budget_seconds * 0.72, step1_dl_cap + 12.0)):
                    break
                vscore = cand_scores[idx] if cand_scores and idx < len(cand_scores) else 0
                if not match_ok and vscore < 60:
                    break
                cand = scored_cands[idx]
                v_url = cand.get("url") or cand.get("video_url")
                if not v_url or _osrc.is_used(cand, used_urls):
                    continue
                dl_tries += 1
                cand.setdefault("video_url", v_url)
                temp_v = f"output/surgical_temp_web_{seg_idx}.mp4"
                try:
                    dl_ok = _download_video_robust(
                        v_url, temp_v, f"surg_web_{seg_idx}", candidate_info=cand,
                        query=surgical_queries[0], narration=narration, topic=topic,
                    )
                    if not dl_ok:
                        print(f"  [Surgical Diverse Web] Cand {idx} ({cand.get('source', '?')}, vscore={vscore}) download failed: {str(v_url)[:70]}")
                        used_urls.update(_osrc.media_tokens(v_url))
                        used_urls.update(_osrc.media_tokens(str(cand.get("id") or "")))
                        continue
                    passed, rsn = _deep_inspect_video_frames(
                        temp_v, query=surgical_queries[0], narration=narration, topic=topic
                    )
                    if passed and _passes_visual_dedup(temp_v, seg_idx, cand.get("source", "web")):
                        _image_to_ken_burns_video(temp_v, out_path, w, h, dur, niche=channel)
                        used_urls.update(_osrc.media_tokens(v_url))
                        used_urls.update(_osrc.media_tokens(str(cand.get("id") or "")))
                        _save_broll_source_meta(seg_idx, f"{str(cand.get('source', 'WEB')).upper()} // FOOTAGE", v_url)
                        with open(f"output/broll_{seg_idx}_winner.json", "w") as wf:
                            json.dump({"matched_query": cand.get("title") or surgical_queries[0], "source": cand.get("source", "")}, wf)
                        print(f"  ✅ [Surgical Diverse Web Match] Seg {seg_idx + 1} <- {cand.get('source')} (vscore={vscore})")
                        repaired = True
                        break
                    else:
                        print(f"  [Surgical Diverse Web] Cand {idx} ({cand.get('source', '?')}, vscore={vscore}) frame/dedup rejected: {rsn if not passed else 'visual duplicate'}")
                        used_urls.update(_osrc.media_tokens(v_url))
                        used_urls.update(_osrc.media_tokens(str(cand.get("id") or "")))
                finally:
                    if os.path.exists(temp_v):
                        try:
                            os.remove(temp_v)
                        except OSError:
                            pass
    except Exception as _web_err:
        print(f"  [Surgical Diverse Web Note] Seg {seg_idx + 1}: {_web_err}")

    # Step 2: Full unified Phase 4 fetch_broll in REPAIR mode (skips stale shot_plan.shows, tries YouTube CC + Stage 2 video + reserve before photos)
    if not repaired and time.time() - t_seg_start < max(budget_seconds * 1.35, 140.0):
        prev_repair_env = os.environ.get("BROLL_REPAIR_MODE")
        prev_issue_env = os.environ.get(f"BROLL_ISSUE_{seg_idx}")
        os.environ["BROLL_REPAIR_MODE"] = "1"
        os.environ["SKIP_DUP_WEB_SCAN"] = "1"
        if issue:
            os.environ[f"BROLL_ISSUE_{seg_idx}"] = issue
        try:
            got_path = fetch_broll(
                surgical_queries[0],
                format_type,
                seg_idx,
                duration=dur,
                narration=narration,
                alt_queries=surgical_queries[1:5],
                used_urls=used_urls,
                channel=channel,
                topic=topic,
                budget_seconds=max(90, int(budget_seconds)),
            )
            if got_path and os.path.exists(got_path) and os.path.getsize(got_path) > 10_000:
                if _passes_visual_dedup(got_path, seg_idx, "phase4_repair"):
                    repaired = True
                else:
                    _remove_stale_segment_files(seg_idx)
        except Exception as _f_err:
            print(f"  [Surgical Phase4 Repair Note] Seg {seg_idx + 1}: {_f_err}")
        finally:
            os.environ.pop("SKIP_DUP_WEB_SCAN", None)
            if prev_repair_env is None:
                os.environ.pop("BROLL_REPAIR_MODE", None)
            else:
                os.environ["BROLL_REPAIR_MODE"] = prev_repair_env
            if prev_issue_env is None:
                os.environ.pop(f"BROLL_ISSUE_{seg_idx}", None)
            else:
                os.environ[f"BROLL_ISSUE_{seg_idx}"] = prev_issue_env

    # Step 3: Optional donor/archival fallback if requested
    if not repaired and allow_donor_fallback:
        print(f"  [Surgical Fallback] Web scans exhausted for Seg {seg_idx + 1}; applying archival/donor fallback...")
        repaired = _apply_donor_frame_fallback(
            seg_idx, script, out_path, w, h, dur, channel,
            topic=topic, extra_queries=surgical_queries, used_urls=used_urls,
            allow_donor_crop=True, failed_segs=(report or {}).get("failed_segments"),
        )
    ok = bool(repaired and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000)
    if ok:
        # Clear rejected legacy target (e.g. 'descending cable car') so Judge evaluates the replacement clip cleanly.
        win_p = f"output/broll_{seg_idx}_winner.json"
        new_q = surgical_queries[0] if surgical_queries else str(seg.get("broll_query") or "")
        try:
            wobj = json.load(open(win_p, "r")) if os.path.exists(win_p) else {}
            mq = str(wobj.get("matched_query") or "").strip()
            if mq and not re.fullmatch(r"id\s*\d+", mq, re.I) and not mq.startswith("hold from segment"):
                new_q = mq
            wobj["matched_query"] = new_q
            wobj["repaired"] = True
            with open(win_p, "w") as wf:
                json.dump(wobj, wf)
        except Exception:
            pass
        if new_q:
            seg["broll_query"] = new_q[:120]
    return ok


def repair_segments_batch(
    failed_segs: List[int],
    script: Dict[str, Any],
    format_type: str = "short",
    topic: str = "",
    channel: str = "general",
    report: Optional[Dict[str, Any]] = None,
    used_urls: Optional[set] = None,
    total_budget_seconds: float = 360.0,
) -> List[int]:
    """V11 batch wrapper replacing only failing segments in-place before or between renders."""
    if used_urls is None:
        used_urls = set()
    t0 = time.time()
    replaced = []
    for pos, idx in enumerate(failed_segs):
        rem = total_budget_seconds - (time.time() - t0)
        if rem <= 5.0:
            print(f"[Surgical Batch] Budget {total_budget_seconds:.0f}s reached; replaced {replaced}.")
            break
        per_seg = max(55.0, min(115.0, rem / max(1, len(failed_segs) - pos)))
        ok = replace_single_segment(
            idx, script, format_type=format_type, topic=topic, channel=channel,
            report=report, used_urls=used_urls,
            budget_seconds=per_seg,
            allow_donor_fallback=True,
        )
        if ok:
            replaced.append(idx)
    return replaced


def surgical_repair_and_reverify(
    video_path: str = "output/final_short.mp4",
    report: Optional[Dict[str, Any]] = None,
    script: Optional[Dict[str, Any]] = None,
    format_type: str = "short",
    topic: str = "",
    channel: str = "general",
    max_repair_passes: int = 2
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Surgically inspects failed segments, sources replacement matching video clips, re-assembles the video,
    and re-verifies with Judge AI. NEVER fully discards the video.
    """
    print("\n" + "=" * 70)
    print("🔬 [SURGICAL REPAIR & RE-VERIFICATION ENGINE INITIALIZED]")
    print("=" * 70)

    # Load script
    if script is None:
        if os.path.exists("output/script.json"):
            with open("output/script.json", "r") as sf:
                script = json.load(sf)
        else:
            print("Error: script.json not found. Cannot perform surgical repair.")
            return False, video_path, report or {"status": "REJECTED", "score": 50}

    # Load report
    if report is None:
        if os.path.exists("output/judge_report.json"):
            try:
                with open("output/judge_report.json", "r") as rf:
                    report = json.load(rf)
            except Exception:
                report = {}
        else:
            report = {}

    # Topic & channel resolution
    if not topic:
        if os.path.exists("output/topic.json"):
            try:
                with open("output/topic.json", "r") as tf:
                    tdata = json.load(tf)
                    topic = tdata.get("topic", "")
                    channel = tdata.get("niche") or channel
            except Exception:
                pass
        if not topic:
            topic = script.get("title", "") or script.get("topic", "")
    if channel == "general":
        channel = script.get("channel") or os.environ.get("CHANNEL_NICHE") or "general"

    segments = script.get("segments", [])
    num_segs = len(segments)
    w, h = (1080, 1920) if format_type == "short" else (1920, 1080)
    used_urls = set()
    latest_repaired_video = video_path

    repair_start_time = time.time()

    for repair_pass in range(1, max_repair_passes + 1):
        if time.time() - repair_start_time > 10 * 60:
            print(f"\n[Surgical Action] Total repair time exceeded 10m. Finalizing assembled timeline with existing repairs.")
            break
        print(f"\n--- [Surgical Pass {repair_pass}/{max_repair_passes}] ---")

        # 1. Identify failed segments
        failed_segs = report.get("failed_segments", [])
        if not isinstance(failed_segs, list):
            failed_segs = []

        # Parse 1-based "Segment N" mentions from issues/reason if failed_segments wasn't supplied
        if not failed_segs:
            issues_text = " ".join(report.get("issues", [])) + " " + report.get("reason", "")
            found_indices = re.findall(r'[Ss]egment\s*(\d+)', issues_text)
            if found_indices:
                failed_segs = sorted({
                    int(x) - 1 if 1 <= int(x) <= num_segs else int(x)
                    for x in found_indices
                    if 0 <= (int(x) - 1 if 1 <= int(x) <= num_segs else int(x)) < num_segs
                })

        # Check for static synthetic images
        if not failed_segs:
            for i in range(num_segs):
                if os.path.exists(f"output/broll_{i}.jpg"):
                    failed_segs.append(i)

        if not failed_segs:
            print("[Surgical Action] No specific failed segments flagged. Auditing all segments for weak matches.")
            failed_segs = list(range(num_segs))

        print(f"[Surgical Action] Targeting failed segments (0-based): {failed_segs}")

        # 2. Surgically replace ONLY failing segments via unified V11 diverse web engine
        repair_segments_batch(
            failed_segs,
            script,
            format_type=format_type,
            topic=topic,
            channel=channel,
            report=report,
            used_urls=used_urls,
            total_budget_seconds=max(120.0, 600.0 - (time.time() - repair_start_time)),
        )

        # 3. Surgical Re-Assembly
        broll_files = []
        for i in range(num_segs):
            cand_b = None
            for cand in [f"output/broll_{i}.mp4", f"output/broll_{i}.jpg", f"output/broll_{i}_normalized.mp4"]:
                if os.path.exists(cand):
                    cand_b = cand
                    break
            broll_files.append(cand_b or f"output/broll_{i}.mp4")

        audio_files = []
        for i in range(num_segs):
            seg_id = segments[i].get("id", i + 1)
            cand_a = None
            for cand in [f"output/tts_segment_{seg_id}.wav", f"output/tts_{i}.wav", f"output/tts_{seg_id}.wav"]:
                if os.path.exists(cand):
                    cand_a = cand
                    break
            audio_files.append(cand_a or f"output/tts_segment_{seg_id}.wav")

        captions_ass = "output/captions.ass"
        if not os.path.exists(captions_ass):
            for cand in ["output/subtitles.ass", "output/captions.srt"]:
                if os.path.exists(cand):
                    captions_ass = cand
                    break
        if not os.path.exists(captions_ass):
            try:
                from pipeline.phase5_captions import generate_captions
                captions_ass = generate_captions(audio_files, script, format_type)
            except Exception as cap_err:
                print(f"[Surgical Action] Note: Could not regenerate captions ({cap_err})")

        music_path = ""
        for candidate_music in ["output/music.wav", "output/music.mp3", "output/background_music.mp3"]:
            if os.path.exists(candidate_music) and os.path.getsize(candidate_music) > 1000:
                music_path = candidate_music
                break
        if not music_path:
            try:
                from pipeline.phase6_music import generate_music
                music_path = generate_music(topic or script.get("topic", "science"), duration_seconds=35 if format_type == "short" else 300)
            except Exception as mus_err:
                print(f"[Surgical Action] Note: Could not regenerate music ({mus_err})")

        repaired_video = assemble_video(broll_files, audio_files, captions_ass, music_path, script, format_type)
        print(f"[Surgical Edition] Timeline re-assembly complete: {repaired_video}")
        latest_repaired_video = repaired_video

        # 4. Re-verification with Judge AI
        print("\n[Surgical Re-verification] Submitting repaired video to Judge AI for comprehensive re-evaluation...")
        from pipeline.judge import JudgeClient
        judge = JudgeClient()
        review_metadata = {
            "title": script.get("title", topic),
            "segments": [
                {
                    "id": seg.get("id", i),
                    "narration": seg.get("narration", ""),
                    "broll_query": seg.get("broll_query", "")
                }
                for i, seg in enumerate(segments)
            ]
        }

        try:
            new_report = judge.review_video(repaired_video, review_metadata)
        except Exception as jerr:
            print(f"[Surgical Re-verification] Judge AI review call error: {jerr}.")
            new_report = {
                "score": 60,
                "status": "REJECTED",
                "reason": f"Surgical review API failure: {jerr}",
                "cohesiveness_score": 60,
                "failed_segments": list(range(num_segs))
            }

        new_status = new_report.get("status", "REJECTED")
        new_score = int(new_report.get("score", 0) or 0)
        new_cohesiveness = int(new_report.get("cohesiveness_score", 100) or 0)
        new_failed = new_report.get("failed_segments", [])

        print(f"[Surgical Re-verification] Review Result -> Status: {new_status} | Score: {new_score}/100 | Cohesiveness: {new_cohesiveness}/100")
        if new_failed:
            print(f"[Surgical Re-verification] Remaining failed segments: {new_failed}")

        # Check if passed threshold
        if new_status == "PASSED" and new_score >= 85 and not new_failed:
            print(f"\n🎉 [SURGICAL SUCCESS] Video 100% repaired and passed Judge AI quality review!")
            with open("output/judge_report.json", "w") as rf:
                json.dump(new_report, rf, indent=2)
            return True, repaired_video, new_report

        # Update report for next pass if needed
        report = new_report

    # Strict quality gate: No score inflation or fake approval permitted
    final_score = int(report.get("score", 0) or 0)
    final_failed = report.get("failed_segments", [])
    # Verify video health (black screen check and valid streams)
    try:
        from pipeline.phase7_assemble import _video_health_ok
    except ImportError:
        from run_generate import _video_health_ok
    ok, health_reason = _video_health_ok(latest_repaired_video)
    if report.get("status") == "PASSED" and final_score >= 85 and not final_failed and ok:
        with open("output/judge_report.json", "w") as rf:
            json.dump(report, rf, indent=2)
        print(f"\n🎉 [SURGICAL APPROVAL] Video genuinely passed Judge AI ({final_score}/100) + health verification!")
        return True, latest_repaired_video, report

    print(f"\n⚠️ [Surgical Rejection] Video score {final_score}/100, failed_segments={final_failed}, health={ok} ({health_reason}). Halting publish (quality gate enforced).")
    return False, latest_repaired_video, report
