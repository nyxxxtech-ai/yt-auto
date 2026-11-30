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
        queries.append(f"{topic} {clean_base}".strip())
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
    for q_cand in [seg_q] + list(extra_queries or []):
        qc = (q_cand or "").strip()
        if qc and qc.lower() not in {x.lower() for x in search_pool}:
            search_pool.append(qc)

    # Priority 1: Verified Wikipedia / Pexels Photo / Pixabay Photo / Openverse / Wikimedia archival photos
    if search_pool:
        try:
            from pipeline.phase4_broll import (
                _wikipedia_hd_image, _wikimedia_image, _openverse_image, _pexels_photo, _pixabay_photo,
                _validate_and_normalize_image, _verify_image_file_with_vision, _save_broll_source_meta,
            )
            from pipeline.editorial_overlays import render_archival_print_lift
            import requests as _req
            orient = "portrait" if w < h else "landscape"
            for q_try in search_pool[:4]:
                if frame_extracted:
                    break
                print(f"  [Surgical Fallback] Searching institutional & stock photo archives for '{q_try}'...")
                if _wikipedia_hd_image(q_try, donor_frame, topic=topic, narration=seg_narr):
                    if os.path.exists(donor_frame) and os.path.getsize(donor_frame) > 10_000:
                        print(f"  [Surgical Fallback] Acquired verified Wikipedia archival image for segment {seg_idx}!")
                        _save_broll_source_meta(seg_idx, "WIKIPEDIA // ARCHIVAL PHOTO", q_try)
                        frame_extracted = True
                        break
                for src_lbl, src_fn in (
                    ("PEXELS // DOCUMENTARY PHOTO", lambda q: _pexels_photo(q, orientation=orient, used_urls=used_urls)),
                    ("PIXABAY // DOCUMENTARY PHOTO", lambda q: _pixabay_photo(q, used_urls=used_urls)),
                    ("OPENVERSE // ARCHIVAL PHOTO", _openverse_image),
                    ("WIKIMEDIA // ARCHIVAL PHOTO", _wikimedia_image),
                ):
                    cand_u = src_fn(q_try)
                    if cand_u and str(cand_u).startswith("http") and (used_urls is None or cand_u not in used_urls):
                        r_s = _req.get(cand_u, timeout=15, headers={"User-Agent": "yt-auto-fleet/2.0"})
                        if r_s.status_code == 200 and len(r_s.content) > 10_000:
                            with open(donor_frame, "wb") as df:
                                df.write(r_s.content)
                            if _validate_and_normalize_image(donor_frame):
                                is_ok_v, v_msg = _verify_image_file_with_vision(donor_frame, narration=seg_narr, query=q_try, topic=topic)
                                if not is_ok_v:
                                    print(f"  [Surgical Fallback] Rejected mismatched photo ({src_lbl}): {v_msg}")
                                    try: os.remove(donor_frame)
                                    except Exception: pass
                                    continue
                                if used_urls is not None:
                                    used_urls.add(cand_u)
                                _save_broll_source_meta(seg_idx, src_lbl, cand_u)
                                print(f"  [Surgical Fallback] Acquired verified photo ({src_lbl}) for segment {seg_idx}!")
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

    # Priority 2: Extract a real sharp high-res frame from an adjacent approved segment at extreme offset crop
    if not frame_extracted:
        candidate_donors = []
        if seg_idx > 0:
            candidate_donors.append(seg_idx - 1)
        if seg_idx + 1 < num_segs:
            candidate_donors.append(seg_idx + 1)
        for j in range(num_segs):
            if j not in candidate_donors and j != seg_idx:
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
                    if _validate_and_normalize_image(donor_frame):
                        print(f"  [Surgical Fallback] Extracted sharp alternate macro angle from approved seg {d_idx} -> seg {seg_idx}.")
                        frame_extracted = True
                        break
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

        # Parse from issues or reason if empty
        if not failed_segs:
            issues_text = " ".join(report.get("issues", [])) + " " + report.get("reason", "")
            found_indices = re.findall(r'[Ss]egment\s*(\d+)', issues_text)
            if found_indices:
                failed_segs = list(set(int(x) for x in found_indices if int(x) < num_segs))

        # Check for static synthetic images
        if not failed_segs:
            for i in range(num_segs):
                if os.path.exists(f"output/broll_{i}.jpg"):
                    failed_segs.append(i)

        if not failed_segs:
            print("[Surgical Action] No specific failed segments flagged. Auditing all segments for weak matches.")
            failed_segs = list(range(num_segs))

        print(f"[Surgical Action] Targeting failed segments: {failed_segs}")

        # 2. Surgically replace each failed segment
        for seg_idx in failed_segs:
            if seg_idx < 0 or seg_idx >= num_segs:
                continue

            seg = segments[seg_idx]
            narration = seg.get("narration") or seg.get("text") or ""
            base_query = seg.get("broll_query") or ""
            tts_path = f"output/tts_{seg_idx}.wav"
            dur = get_wav_duration(tts_path) if os.path.exists(tts_path) else 6.0
            out_path = f"output/broll_{seg_idx}.mp4"

            if time.time() - repair_start_time > 8 * 60:
                print(f"  [Surgical Action] Runtime budget reached 8m. Fast-fallback to authentic donor frame for Segment {seg_idx}.")
                _apply_donor_frame_fallback(seg_idx, script, out_path, w, h, dur, channel, topic=topic)
                continue

            # Remove previous bad files
            for f_old in [
                out_path, f"output/broll_{seg_idx}_b.mp4", f"output/broll_{seg_idx}_b_src.jpg",
                f"output/broll_{seg_idx}.jpg", f"output/broll_{seg_idx}_norm.mp4",
                f"output/broll_{seg_idx}_normalized.mp4", f"output/broll_{seg_idx}_temp.mp4",
                f"output/broll_{seg_idx}_credit.json", f"output/broll_{seg_idx}_source.json",
                f"output/broll_{seg_idx}_winner.json"
            ]:
                if os.path.exists(f_old):
                    try: os.remove(f_old)
                    except Exception: pass

            surgical_queries = _generate_surgical_queries(seg, topic, channel, report)
            print(f"\n[Surgical Action] Segment {seg_idx}: Sourcing replacement footage...")
            print(f"  Queries to try: {surgical_queries[:4]}")

            repaired = False
            try:
                from pipeline.phase4_broll import (
                    is_youtube_dl_disabled as _yt_dl_off,
                    _score_candidate,
                    _verify_image_file_with_vision,
                    _validate_and_normalize_image,
                    _save_broll_source_meta,
                )
                yt_off = _yt_dl_off()
            except Exception:
                yt_off = False
                _score_candidate = None
                _verify_image_file_with_vision = None
                _validate_and_normalize_image = None
                _save_broll_source_meta = None

            def _try_commercial_stock_repair(src_label: str, cands_fn, temp_prefix: str) -> bool:
                import requests as _req
                downloads_done = 0
                for sq in surgical_queries[:2]:
                    if time.time() - repair_start_time > 150:
                        return False
                    try:
                        cands = cands_fn(sq) or []
                        scored = []
                        for cand in cands:
                            sc = _score_candidate(cand, sq, topic=topic, channel=channel) if _score_candidate else 100.0
                            if sc >= 55.0:
                                scored.append((sc, cand))
                        scored.sort(key=lambda x: x[0], reverse=True)
                        for sc, cand in scored[:3]:
                            v_url = cand.get("video_url")
                            if not v_url or v_url in used_urls or downloads_done >= 2:
                                continue
                            # Pre-screen tiny thumbnail with vision before burning CPU/bandwidth on MP4 download
                            thumb_u = cand.get("thumb_url")
                            if thumb_u and _verify_image_file_with_vision and _validate_and_normalize_image:
                                tmp_th = f"output/surgical_thumb_{seg_idx}.jpg"
                                try:
                                    rt = _req.get(thumb_u, timeout=10, headers={"User-Agent": "yt-auto-fleet/2.0"})
                                    if rt.status_code == 200 and len(rt.content) > 2000:
                                        with open(tmp_th, "wb") as tf:
                                            tf.write(rt.content)
                                        if _validate_and_normalize_image(tmp_th):
                                            ok_th, _ = _verify_image_file_with_vision(tmp_th, narration=narration, query=sq, topic=topic)
                                            if not ok_th:
                                                used_urls.add(v_url)
                                                continue
                                except Exception:
                                    pass
                                finally:
                                    if os.path.exists(tmp_th):
                                        try: os.remove(tmp_th)
                                        except Exception: pass
                            temp_v = f"output/surgical_temp_{temp_prefix}_{seg_idx}.mp4"
                            downloads_done += 1
                            if _download_video_robust(v_url, temp_v, f"surg_{temp_prefix}_{seg_idx}", candidate_info=cand):
                                passed, rsn = _deep_inspect_video_frames(temp_v, query=sq, narration=narration, topic=topic)
                                if passed:
                                    print(f"  ✅ [Surgical {src_label} Match] Segment {seg_idx} verified!")
                                    _image_to_ken_burns_video(temp_v, out_path, w, h, dur, niche=channel)
                                    used_urls.add(v_url)
                                    if _save_broll_source_meta:
                                        _save_broll_source_meta(seg_idx, f"{src_label.upper()} // FOOTAGE", v_url)
                                    if os.path.exists(temp_v):
                                        try: os.remove(temp_v)
                                        except Exception: pass
                                    return True
                                if os.path.exists(temp_v):
                                    try: os.remove(temp_v)
                                    except Exception: pass
                    except Exception as e:
                        print(f"  [Surgical {src_label} Error]: {e}")
                return False

            # Search priority 1: Wikimedia Commons video (max 2 queries)
            if not repaired:
                for sq in surgical_queries[:2]:
                    if time.time() - repair_start_time > 150:
                        break
                    try:
                        wm_url = _wikimedia_video(sq, used_urls=used_urls)
                        if wm_url and wm_url not in used_urls:
                            temp_v = f"output/surgical_temp_wm_{seg_idx}.mp4"
                            if _download_video_robust(wm_url, temp_v, f"surg_wm_{seg_idx}"):
                                passed, rsn = _deep_inspect_video_frames(temp_v, query=sq, narration=narration, topic=topic)
                                if passed:
                                    print(f"  ✅ [Surgical Wikimedia Match] Segment {seg_idx} verified via Wikimedia!")
                                    _image_to_ken_burns_video(temp_v, out_path, w, h, dur, niche=channel)
                                    used_urls.add(wm_url)
                                    repaired = True
                                    if os.path.exists(temp_v):
                                        try: os.remove(temp_v)
                                        except Exception: pass
                                    break
                    except Exception as e:
                        print(f"  [Surgical Wikimedia Error]: {e}")

            # Search priority 2: Pre-scored & thumbnail-verified Pexels / Pixabay video (capped 2 downloads each)
            orient = "portrait" if format_type == "short" else "landscape"
            if not repaired:
                repaired = _try_commercial_stock_repair(
                    "Pexels", lambda sq: _pexels_candidates(sq, orientation=orient, n=4), "pex"
                )
            if not repaired:
                repaired = _try_commercial_stock_repair(
                    "Pixabay", lambda sq: _pixabay_candidates(sq, n=4), "pix"
                )

            # Search priority 3: Fast Curated Documentary & Archival Photography (2.5D Print-Lift) before slow scrapers
            if not repaired:
                repaired = _apply_donor_frame_fallback(
                    seg_idx, script, out_path, w, h, dur, channel,
                    topic=topic, extra_queries=surgical_queries, used_urls=used_urls, allow_donor_crop=False,
                )

            # Search priority 4: Archive.org moving image video (1 query, bounded budget)
            if not repaired and time.time() - repair_start_time <= 150:
                for sq in surgical_queries[:1]:
                    try:
                        arch_url = _archive_video(sq, used_urls=used_urls)
                        if arch_url and arch_url not in used_urls:
                            temp_v = f"output/surgical_temp_arch_{seg_idx}.mp4"
                            if _download_video_robust(arch_url, temp_v, f"surg_arch_{seg_idx}"):
                                passed, rsn = _deep_inspect_video_frames(temp_v, query=sq, narration=narration, topic=topic)
                                if passed:
                                    print(f"  ✅ [Surgical Archive.org Match] Segment {seg_idx} verified via Archive.org!")
                                    _image_to_ken_burns_video(temp_v, out_path, w, h, dur, niche=channel)
                                    used_urls.add(arch_url)
                                    repaired = True
                                    if os.path.exists(temp_v):
                                        try: os.remove(temp_v)
                                        except Exception: pass
                                    break
                    except Exception as e:
                        print(f"  [Surgical Archive Error]: {e}")

            # Search priority 5: YouTube authentic footage (skipped if runner transport blocked or >150s budget)
            if not repaired and not yt_off:
                for sq in surgical_queries[:2]:
                    if time.time() - repair_start_time > 150:
                        print(f"  [Surgical Action] Reached 150s search budget. Final fallback for Segment {seg_idx}.")
                        break
                    try:
                        cands = _youtube_candidates(sq, n=2)
                        for cand in cands:
                            v_url = cand.get("video_url")
                            if not v_url or v_url in used_urls:
                                continue
                            temp_v = f"output/surgical_temp_{seg_idx}.mp4"
                            if _download_video_robust(v_url, temp_v, f"surg_{seg_idx}", candidate_info=cand):
                                passed, rsn = _deep_inspect_video_frames(temp_v, query=sq, narration=narration, topic=topic)
                                if passed:
                                    print(f"  ✅ [Surgical YouTube Match] Segment {seg_idx} verified with '{cand.get('title', '')}'!")
                                    _image_to_ken_burns_video(temp_v, out_path, w, h, dur, niche=channel)
                                    used_urls.add(v_url)
                                    repaired = True
                                    if os.path.exists(temp_v):
                                        try: os.remove(temp_v)
                                        except Exception: pass
                                    break
                                else:
                                    print(f"  ❌ Candidate rejected by vision inspection: {rsn}")
                                    if os.path.exists(temp_v):
                                        try: os.remove(temp_v)
                                        except Exception: pass
                        if repaired:
                            break
                    except Exception as e:
                        print(f"  [Surgical YouTube Error]: {e}")

            # Final Fail-safe: Adjacent donor angle / documentary evidence plate
            if not repaired:
                print(f"  [Surgical Fallback] External search exhausted for Segment {seg_idx}. Applying donor/evidence failsafe...")
                _apply_donor_frame_fallback(
                    seg_idx, script, out_path, w, h, dur, channel,
                    topic=topic, extra_queries=surgical_queries, used_urls=used_urls, allow_donor_crop=True,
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
