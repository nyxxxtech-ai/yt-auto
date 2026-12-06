import argparse
import json
import os
import re
import shutil
import sys
import traceback
import subprocess
import time

os.environ["DISABLE_HYPERFRAMES"] = "1"

from pipeline.config import validate_config
import pipeline.phase1_topics as phase1
import pipeline.phase2_script as phase2
import pipeline.phase3_tts as phase3
import pipeline.phase4_broll as phase4
import pipeline.phase5_captions as phase5
import pipeline.phase6_music as phase6
import pipeline.phase7_assemble as phase7
import pipeline.phase8_thumbnail as phase8


def _video_health_ok(video_path: str) -> tuple[bool, str]:
    if not os.path.exists(video_path):
        return False, "final video missing"
    if os.path.getsize(video_path) < 500_000:
        return False, "final video too small"
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video_path,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        duration = float(result.stdout.strip())
    except Exception as exc:
        return False, f"ffprobe failed: {exc}"
    if duration < 10:
        return False, f"duration too short: {duration:.1f}s"
    
    cmd_chk = ["ffmpeg", "-i", video_path, "-vf", "blackdetect=d=0.8:pic_th=0.99:pix_th=0.03", "-f", "null", "-"]
    res_chk = subprocess.run(cmd_chk, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, errors="ignore")
    black_durations = [float(d) for d in re.findall(r"black_duration:([0-9.]+)", res_chk.stderr or "")]
    if any(bd > 0.8 for bd in black_durations):
        max_bd = max(black_durations)
        return False, f"black screen section detected: {max_bd:.2f}s > 0.8s"

    return True, f"basic video health passed: {duration:.1f}s, 0s black screen"


def _repair_queries(seg: dict, judge_reason: str, judge_issues: list = None, topic: str = "") -> list[str]:
    base = seg.get("broll_query", "")
    narration = seg.get("narration", "")
    queries: list[str] = []

    # 1. High-precision LLM repair: extract exact physical object/micrograph from critique
    try:
        from pipeline.gemini import GeminiClient
        client = GeminiClient()
        issues_str = "\n".join(judge_issues) if judge_issues else judge_reason
        repair_prompt = f"""You are an expert documentary archival researcher repairing a rejected video segment.
VIDEO TOPIC: "{topic}"
SEGMENT NARRATION: "{narration}"
PREVIOUS FAILED B-ROLL QUERY: "{base}"
JUDGE AI CRITIQUE: "{issues_str}"

Generate 4 CONCRETE, AUTHENTIC DOCUMENTARY search queries (2-4 words each) that directly fix the Judge AI critique and target real-world physical specimens, micrographs, scientific apparatus, or historical archives.
DO NOT use abstract words or metaphors (NO 'tiny warriors', 'antidote factory', 'quantum leaps all around'). Target exact physical objects visible on camera.
Return ONLY a JSON list of strings."""
        resp = client.generate_text(repair_prompt, temperature=0.2)
        import json, re
        m = re.search(r'\[.*\]', resp, re.DOTALL)
        if m:
            smart_queries = json.loads(m.group(0))
            if isinstance(smart_queries, list) and smart_queries:
                for sq in smart_queries:
                    if isinstance(sq, str) and sq.strip() and sq.strip() not in queries:
                        queries.append(sq.strip())
    except Exception as e:
        print(f"[Judge AI] Smart query repair note: {e}")

    # 2. Add fallback queries
    queries.extend(seg.get("broll_queries") or [])
    for item in [
        f"{topic} {base}",
        f"real footage {base}",
        f"documentary {base}",
        f"macro {base}",
        base
    ]:
        item = item.strip()
        if item and item not in queries:
            queries.append(item)
    return queries

class _PhaseTimer:
    """V9.42: after every '[Phase N]' / storyboard / judge marker, also print '[Timing] +<s>s' (a separate line, so
    the log patterns run_slot.sh greps keep working) - the logs then show where the 1/8-OCPU box spends its time."""
    _MARK = ("[Phase ", "[Footage] storyboard ", "[Judge AI] Score", "[TableRead] round", "[Spine]",
             "[Phase1] Final Selected", "[Footage] re-plan 1:", "[Footage] re-plan 2:", "Assembly completed",
             "[Judge AI] Review Attempt")

    def __init__(self, stream):
        self._s, self._t0, self._last = stream, time.time(), time.time()

    _pending = False

    def write(self, data):
        n = self._s.write(data)
        try:
            d = str(data)
            if any(d.startswith(m) for m in self._MARK):
                self._pending = True
            if self._pending and "\n" in d:  # print() sends the newline as its own write
                now = time.time()
                self._s.write(f"[Timing] +{now - self._t0:.0f}s total, {now - self._last:.0f}s since last mark\n")
                self._last, self._pending = now, False
        except Exception:
            pass
        return n

    def __getattr__(self, k):
        return getattr(self._s, k)


def _note_ledger(topic_obj: dict, outcome: str, why: str = "", infra: bool = False, subject: str = "") -> None:
    try:
        from pipeline import topic_ledger as _tl_mod
        _t = str((topic_obj or {}).get("original_topic") or (topic_obj or {}).get("topic") or "")
        _s = str(subject or (topic_obj or {}).get("subject") or "")
        _tl_mod.note(_t, outcome, why=why, infra=infra, subject=_s)
    except Exception:
        pass


def main():
    if os.environ.get("PHASE_TIMING", "1") == "1" and not isinstance(sys.stdout, _PhaseTimer):
        sys.stdout = _PhaseTimer(sys.stdout)
    parser = argparse.ArgumentParser(description="yt-auto Video Generator")
    parser.add_argument("--format", choices=["short", "long"], required=True, help="Video format to generate")
    parser.add_argument("--resume", action="store_true", help="Resume generation from existing files in output/")
    args = parser.parse_args()
    
    # 0. Validate Config
    try:
        validate_config()
    except ValueError as val_err:
        print(f"Configuration Error: {val_err}")
        sys.exit(1)
        
    pipeline_start_time = time.time()
    # Handle directory clearing if not resuming
    if not args.resume and os.path.exists("output"):
        print("Clearing output/ directory for a fresh run...")
        import shutil
        try:
            shutil.rmtree("output")
        except Exception as e:
            print(f"Warning: Could not clear output directory: {e}")
            
    os.makedirs("output", exist_ok=True)
    
    topic_json_path = "output/topic.json"
    script_json_path = "output/script.json"
    
    try:
        # Load or select topic
        if args.resume and os.path.exists(topic_json_path):
            print("[Phase 1] Resuming: Loading existing topic...")
            with open(topic_json_path, "r") as f:
                topic = json.load(f)
        else:
            print(f"[Phase 1] Selecting trending topic for {args.format}...")
            topic = phase1.select_topic(args.format)
            with open(topic_json_path, "w") as f:
                json.dump(topic, f, indent=2)
        # V8 footage-first: a topic is only scripted once real footage of it exists (storyboard first)
        if args.format == "short" and os.environ.get("FOOTAGE_FIRST", "1") == "1" and not os.path.exists("output/footage_plan.json"):
            from pipeline import footage_first
            _tried = []
            # V8.8: never storyboard a topic the census already found THIN; prefer census-OK finalists, then the
            # stock-verified filmable pool. Without footage there is no video (bricks before the building).
            if isinstance(topic.get("census"), dict) and not topic["census"].get("ok"):
                _ok = [a for a in (topic.get("_alternates") or []) if (a.get("census") or {}).get("ok")]
                _alt = (dict(_ok[0], _alternates=_ok[1:]) if _ok else None) or footage_first.pick_alternative_topic([topic.get("topic", "")])
                if _alt:
                    print(f"[Phase 1] Census THIN for '{topic.get('topic', '')[:60]}' -> '{_alt['topic'][:70]}'")
                    _tried.append(topic.get("topic", ""))
                    topic = _alt
                    with open(topic_json_path, "w") as f:
                        json.dump(topic, f, indent=2)
            try:  # V10: the phase-1 pick (or its static-pool fallback) already failed for footage recently
                from pipeline import topic_ledger as _tl0
                _why0 = _tl0.blocked(topic.get("topic", ""), subject=topic.get("subject", ""))
                if _why0:
                    _ok0 = _tl0.keep([a for a in (topic.get("_alternates") or [])])
                    _alt0 = (dict(_ok0[0], _alternates=_ok0[1:]) if _ok0 else None) or \
                        footage_first.pick_alternative_topic([topic.get("topic", "")])
                    if _alt0:
                        print(f"[Ledger] '{topic.get('topic', '')[:60]}' {_why0} -> '{_alt0['topic'][:70]}'")
                        _tried.append(topic.get("topic", ""))
                        topic = _alt0
                        with open(topic_json_path, "w") as f:
                            json.dump(topic, f, indent=2)
            except Exception as _le:
                print(f"[Ledger] check skipped: {_le}")
            _fp = None
            _scout_t0 = time.time()
            _scout_budget_s = float(os.environ.get("FOOTAGE_SCOUT_BUDGET_S", "660"))
            for _att in range(int(os.environ.get("FOOTAGE_TOPIC_TRIES", "3"))):
                _eff_budget_s = _scout_budget_s + (120.0 if _att == 1 and (topic.get("census") or {}).get("ok") else 0.0)
                if _att > 0 and time.time() - _scout_t0 > _eff_budget_s:
                    print(f"[Footage] Scout time budget ({int(_eff_budget_s)}s) reached; stopping topic search early.")
                    break
                try:
                    _fp = footage_first.scout(topic)
                except Exception as _fe:
                    print(f"[Footage] scout error: {_fe}")
                    _fp = None
                if _fp:
                    _rt_bad = ""
                    if _fp.get("retarget") and (_fp.get("angle") or _fp.get("story")):
                        # V9.23 reframe-not-reject: the topic follows the most surprising TRUE angle the real
                        # footage shows (storyboard 'angle'), instead of a 10-min scout being thrown away
                        _ang = _fp.get("angle") or f"{_fp.get('subject', '')}: {_fp['story']}"
                        try:  # V10.25.2: never retarget into an already-published duplicate or out-of-niche subject
                            _pub = []
                            if os.path.exists("published_topics.json"):
                                _pub = [t for t in (json.load(open("published_topics.json", encoding="utf-8")).get("topics") or [])
                                        if t != topic.get("topic", "") and t not in _tried]
                            _ok_b, _b_why = phase1.validate_topic_boundary(_ang, phase1.CHANNEL_BOUNDARY)
                            if not _ok_b:
                                _rt_bad = f"retarget out of boundary: {_b_why}"
                            elif _pub and phase1.is_duplicate(_ang, _pub):
                                _rt_bad = "retarget duplicates published topic"
                        except Exception:
                            pass
                        if not _rt_bad:
                            topic = dict(topic, original_topic=topic.get("topic", ""), topic=_ang[:240],
                                         short_hook=(_fp.get("story") or _ang)[:200], plain_title="")
                            print(f"[Footage] topic retargeted to the real footage: '{topic['topic'][:110]}'")
                            with open(topic_json_path, "w") as f:
                                json.dump(topic, f, indent=2)
                    if _rt_bad:
                        print(f"[Footage] {_rt_bad} -> rejecting retarget")
                        topic["_infeasible_why"] = _rt_bad
                        _fp = None
                if _fp:
                    try:  # V10.11: remember subjects whose real footage carried a storyboard (footage-led topics)
                        from pipeline import topic_ledger as _tlp
                        _tlp.note(topic.get("topic", ""), "feasible",
                                  f"{len(_fp.get('shots') or [])} shots from {len({x.get('id') for x in _fp.get('shots') or []})} sources",
                                  subject=str(_fp.get("subject") or topic.get("subject") or ""))
                    except Exception:
                        pass
                    break
                if topic.get("_api_down"):  # V10.4: the next topic would hit the same dead vision API (~8 min each)
                    print("[Footage] vision API unavailable on every model/key; no more topic attempts this slot")
                    break
                _tried.append(topic.get("topic", ""))
                try:  # V10 topic ledger: remember WHY (the same dead topics came back run after run)
                    from pipeline import topic_ledger as _tl
                    _tl.note(topic.get("topic", ""), "infeasible", topic.get("_infeasible_why", ""),
                             infra=bool(topic.get("_infra")), subject=str(topic.get("subject") or ""))
                except Exception:
                    _tl = None
                _alts = [a for a in (topic.get("_alternates") or []) if a.get("topic") not in _tried
                         and (a.get("census") or {}).get("ok", True)]
                if _tl:
                    _alts = _tl.keep(_alts)
                _alt = dict(_alts[0], _alternates=_alts[1:]) if _alts else None
                if not _alt and not locals().get("_regen_done"):
                    # V9.51: a FRESH, novelty-checked AI batch before the static pool (the pool held the school-level
                    # topics: candle flame, ice) - only one regeneration per run
                    _regen_done = True
                    try:
                        _t2 = phase1.select_topic(args.format)
                        if _t2 and _t2.get("topic") and _t2["topic"] not in _tried and not (_tl and _tl.blocked(_t2["topic"], subject=_t2.get("subject", ""))):
                            _alt = _t2
                            print(f"[Phase 1] alternates used up -> fresh topic batch: '{_t2['topic'][:70]}'")
                    except Exception as _re:
                        print(f"[Phase 1] fresh topic batch failed: {_re}")
                _alt = _alt or footage_first.pick_alternative_topic(_tried)
                if not _alt:
                    break
                print(f"[Phase 1] Topic rejected (no real footage): '{topic.get('topic', '')[:70]}' -> trying '{_alt['topic'][:70]}'")
                topic = _alt
                with open(topic_json_path, "w") as f:
                    json.dump(topic, f, indent=2)
        
            if not _fp and os.environ.get("FOOTAGE_REQUIRED", "1") == "1":
                print(f"[Footage] No filmable topic after {len(_tried) + 1} tries; refusing to build a video from "
                      f"unrelated stock. Exiting (no video this slot).")
                sys.exit(3)
            try:  # V10.25: ensure adopted alternates/retargeted topics also land in published_topics.json
                phase1.record_published_topic(topic.get("topic", ""))
            except Exception:
                pass
        # Load or generate script
        if args.resume and os.path.exists(script_json_path):
            print("[Phase 2] Resuming: Loading existing script...")
            with open(script_json_path, "r") as f:
                script = json.load(f)
        else:
            print(f"[Phase 2] Generating script for topic: '{topic['topic']}'...")
            script = phase2.generate_script(topic, args.format)
            with open(script_json_path, "w") as f:
                json.dump(script, f, indent=2)
            if topic.get("original_uncorrected_topic"):
                with open(topic_json_path, "w") as f:
                    json.dump(topic, f, indent=2)
            if script.get("story_gate") == "fail":  # V9.45: minutes lost, not a full render
                try:
                    from pipeline import topic_ledger as _tl
                    _tl.note(topic.get("topic", ""), "story_fail", "pre-render story gate",
                             subject=str(topic.get("subject") or ""))
                    if topic.get("original_uncorrected_topic"):
                        _tl.note(topic["original_uncorrected_topic"], "story_fail", "pre-render story gate",
                                 subject=str(topic.get("subject") or ""))
                except Exception:
                    pass
                print("[Judge AI] Quality gate FAILED (script cannot tell the topic's story; stopped before render). "
                      "Refusing low-quality publish.")
                sys.exit(1)
            try:
                from pipeline import footage_first
                footage_first.commit(script)
                with open(script_json_path, "w") as f:  # commit may fold extra lines into their neighbour
                    json.dump(script, f, indent=2)
            except Exception as _ce:
                print(f"[Footage] commit failed: {_ce}")
        from pipeline.config import CHANNEL_NICHE
        channel_niche = topic.get("niche") or os.environ.get("CHANNEL_NICHE") or CHANNEL_NICHE or "general"
        script["channel"] = channel_niche
        print(f"Generated title: '{script['title']}' [niche={channel_niche}]")
        
        print(f"[Phase 3] Generating TTS audio ({len(script['segments'])} segments)...")
        audio_files = phase3.generate_audio(script)
        
        print("[Phase 4] Fetching B-roll media...")
        from pipeline.phase7_assemble import get_wav_duration
        import threading
        from concurrent.futures import ThreadPoolExecutor

        tts_durations = [get_wav_duration(f) for f in audio_files] if audio_files else []
        used_urls = set()
        urls_lock = threading.Lock()
        broll_files = [None] * len(script["segments"])
        print(f"[Phase 4] Using channel niche priority: '{channel_niche}' (parallel 3x worker pool)")

        def _fetch_segment_broll(idx, seg):
            dur = tts_durations[idx] if tts_durations else 6.0
            seg_query = (
                seg.get("broll_query")
                or (seg.get("broll_queries")[0] if seg.get("broll_queries") else "")
                or seg.get("query")
                or seg.get("visual")
                or seg.get("narration", "")
            )
            seg_narration = seg.get("narration") or seg.get("text") or ""
            with urls_lock:
                snapshot_used = set(used_urls)
            bpath = phase4.fetch_broll(
                seg_query,
                args.format,
                idx,
                duration=dur,
                narration=seg_narration,
                alt_queries=seg.get("broll_queries"),
                used_urls=snapshot_used,
                channel=channel_niche,
                topic=topic.get("topic", "")
            )
            with urls_lock:
                used_urls.update(snapshot_used)
                try:
                    from pipeline import open_sources as _osrc_rg
                    for _mf in (f"output/broll_{idx}_credit.json", f"output/broll_{idx}_source.json"):
                        if os.path.exists(_mf):
                            _mo = json.load(open(_mf))
                            for _uk in ("url", "source_url", "video_url", "media_url", "media_id"):
                                if _mo.get(_uk):
                                    used_urls.update(_osrc_rg.media_tokens(str(_mo[_uk])))
                            _auth = str(_mo.get("uploader_name") or "").strip().lower()
                            if _auth and _auth not in ("", "pexels", "pixabay", "coverr", "nasa", "youtube"):
                                used_urls.add(f"author:{_auth}")
                except Exception:
                    pass
            return idx, bpath

        if args.format == "short":
            print(f"[Phase 4] Sequential B-roll fetching for Shorts (strictly prevents duplicate clips across segments)")
            # V9: the 35-min trigger dated from GHA's 1 h limit; on Oracle (3 h cap, judge guard 160 min) it fired just
            # because the footage-first scout ran first, forcing low-quality fast fallbacks on good storyboards.
            _fast_after = int(os.environ.get("PHASE4_FAST_AFTER_S", str(max(2100, int(os.environ.get(
                "JUDGE_RUNTIME_GUARD_SECONDS", "3300")) - 4200))))
            for i, seg in enumerate(script["segments"]):
                if time.time() - pipeline_start_time > _fast_after and os.environ.get("FAST_BROLL_FALLBACK") != "1":
                    print(f"[Phase 4] Total pipeline runtime reached {_fast_after // 60}m. Enabling fast fallback to guarantee video assembly finishes within budget.")
                    os.environ["FAST_BROLL_FALLBACK"] = "1"
                idx, bpath = _fetch_segment_broll(i, seg)
                broll_files[idx] = bpath
            # V7.5.3 card repair: a segment fetched before any real clip existed (often the HOOK) fell to a text
            # card; now that later segments have real footage, hold on one of them instead.
            for i, seg in enumerate(script["segments"]):
                if not os.path.exists(f"output/broll_{i}_card.flag"):
                    continue
                dur = tts_durations[i] if tts_durations else 6.0
                try:
                    held = phase4._real_footage_hold(i, seg.get("broll_query", ""), args.format, dur, seg.get("narration", ""),
                                                    used_urls, channel_niche, topic.get("topic", ""), 1080, 1920, donor_only=True)
                except Exception as _he:
                    held = None
                    print(f"[Phase 4] card repair failed seg {i}: {_he}")
                if held:
                    for _f in (f"output/broll_{i}_card.flag", f"output/broll_{i}.jpg", f"output/broll_{i}_b.mp4"):
                        try:
                            os.remove(_f)
                        except OSError:
                            pass
                    broll_files[i] = held
                    print(f"[Phase 4] Segment {i}: text card replaced by real-footage hold.")
        elif int(os.environ.get("BROLL_LONG_WORKERS", "1")) <= 1:
            print(f"[Phase 4] Sequential B-roll fetching for long-form (prevents duplicate URLs & 1GB OOM)")
            for i, seg in enumerate(script["segments"]):
                idx, bpath = _fetch_segment_broll(i, seg)
                broll_files[idx] = bpath
        else:
            _lw = min(int(os.environ.get("BROLL_LONG_WORKERS", "1")), len(script["segments"]))
            with ThreadPoolExecutor(max_workers=_lw) as executor:
                futures = [executor.submit(_fetch_segment_broll, i, seg) for i, seg in enumerate(script["segments"])]
                for fut in futures:
                    idx, bpath = fut.result()
                    broll_files[idx] = bpath
            
        from pipeline.judge import JudgeClient
        judge = JudgeClient()

        def _resolved_broll_target(idx_seg: int, seg_obj: dict) -> str:
            base_q = (
                seg_obj.get("broll_query")
                or (seg_obj.get("broll_queries")[0] if seg_obj.get("broll_queries") else "")
                or seg_obj.get("query")
                or seg_obj.get("visual")
                or seg_obj.get("narration", "")
            )
            win_p = f"output/broll_{idx_seg}_winner.json"
            if os.path.exists(win_p):
                try:
                    wobj = json.load(open(win_p, "r"))
                    mq = str(wobj.get("matched_query") or "").strip()
                    _is_stub_id = bool(re.fullmatch(r"id\s*\d+", mq, re.I))
                    if mq and not _is_stub_id and wobj.get("repaired"):
                        return mq[:120]
                    if mq and not _is_stub_id and wobj.get("engine") != "yt_moments" and not mq.startswith("hold from segment"):
                        return f"{base_q} ({mq[:70]})" if base_q and mq.lower() != base_q.lower() else (base_q or mq)
                except Exception:
                    pass
            return base_q

        def _build_review_metadata() -> dict:
            return {
                "title": script.get("title", ""),
                "segments": [
                    {
                        "id": seg.get("id", idx + 1),
                        "narration": seg.get("narration", ""),
                        "broll_query": _resolved_broll_target(idx, seg),
                    }
                    for idx, seg in enumerate(script.get("segments", []))
                ]
            }

        # ── V11 Pre-Render Visual & Duplicate Gate (BEFORE expensive Phase 5/6/7 FFmpeg assembly) ──
        if os.environ.get("PRE_RENDER_CLIP_GATE", "1") == "1" and broll_files:
            from pipeline import surgical_repair as _sr
            from pipeline import open_sources as _osrc_pre
            _pre_passes = int(os.environ.get("PRE_RENDER_SWAP_PASSES", "1"))
            _check_idx = None
            _pre_budget = float(os.environ.get("PRE_RENDER_GATE_BUDGET_S", "210"))
            _t_pre = time.time()
            _accum_failed: set[int] = set()
            _accum_issues: dict[int, str] = {}
            for _pp_i in range(1, _pre_passes + 2):
                if _pp_i > _pre_passes and not _check_idx:
                    break
                if not _check_idx and time.time() - _t_pre > _pre_budget:
                    break
                try:
                    _pre_rep = judge.audit_pre_render_clips(_build_review_metadata(), only_indices=_check_idx)
                except Exception as _pre_err:
                    print(f"[Pre-Render Clip Gate] audit note (proceeding to render): {_pre_err}")
                    break
                _cur_fail = list((_pre_rep or {}).get("failed_segments") or [])
                if _check_idx is None:
                    _accum_failed = set(_cur_fail)
                    _pre_budget = max(_pre_budget, min(320.0, 95.0 * max(1, len(_accum_failed))))
                    for _iss in ((_pre_rep or {}).get("issues") or []):
                        _m_i = re.match(r"Segment\s+(\d+)\b", str(_iss))
                        if _m_i:
                            _accum_issues[int(_m_i.group(1)) - 1] = str(_iss)
                else:
                    for _ci in _check_idx:
                        if _ci in _cur_fail:
                            _accum_failed.add(_ci)
                        else:
                            _accum_failed.discard(_ci)
                            _accum_issues.pop(_ci, None)
                    for _iss in ((_pre_rep or {}).get("issues") or []):
                        _m_i = re.match(r"Segment\s+(\d+)\b", str(_iss))
                        if _m_i and (int(_m_i.group(1)) - 1) in _check_idx:
                            _accum_issues[int(_m_i.group(1)) - 1] = str(_iss)
                    if _accum_failed and _pre_rep is not None:
                        _pre_rep["failed_segments"] = sorted(_accum_failed)
                        _pre_rep["issues"] = [_accum_issues[k] for k in sorted(_accum_issues) if k in _accum_failed] or _pre_rep.get("issues", [])
                        _pre_rep["status"] = "REJECTED"
                _pre_fail = sorted(_accum_failed)
                if not _pre_fail:
                    print(f"✅ [Pre-Render Clip Gate] All {len(script['segments'])} raw B-roll clips verified unique & clean before FFmpeg assembly!")
                    break
                if _pp_i > _pre_passes or time.time() - _t_pre > _pre_budget:
                    if len(_pre_fail) > 2 or time.time() - _t_pre > _pre_budget:
                        _pre_fail = _pre_fail[:2]
                    print(f"[Pre-Render Clip Gate] Clip(s) {sorted(_accum_failed)} still unverified/weak; quick final swap {_pre_fail} before assembly...")
                print(f"[Pre-Render Clip Gate] Pass {_pp_i}/{_pre_passes}: replacing failing clip(s) {_pre_fail} BEFORE assembly...")
                # Ban systemic slop/anachronism/cartoon YouTube sources found before wasting render time
                try:
                    from pipeline import yt_moments as _ym_pre
                    _bad_slop_ids = []
                    _iss_txt = " ".join(_pre_rep.get("issues") or []).lower()
                    for _fi in _pre_fail:
                        for _sp_p in (f"output/broll_{_fi}_credit.json", f"output/broll_{_fi}_source.json"):
                            if os.path.exists(_sp_p):
                                _so = json.load(open(_sp_p, "r"))
                                for _uk in ("url", "source_url", "video_url", "media_url", "media_id"):
                                    if _so.get(_uk):
                                        used_urls.update(_osrc_pre.media_tokens(str(_so[_uk])))
                                _su = str(_so.get("video_url") or _so.get("url") or _so.get("source_url") or "")
                                if "youtube.com" in _su and any(k in _iss_txt for k in ("slop", "backyard", "domestic", "anachron", "cable car", "cgi", "cartoon", "blur")):
                                    _bad_slop_ids.append(_su.split("v=")[-1].split("&")[0])
                    if _bad_slop_ids:
                        _ym_pre.ban_sources(list(dict.fromkeys(_bad_slop_ids)))
                except Exception:
                    pass
                _swapped = _sr.repair_segments_batch(
                    _pre_fail, script, format_type=args.format, topic=topic.get("topic", ""),
                    channel=channel_niche, report=_pre_rep, used_urls=used_urls,
                    total_budget_seconds=max(90.0, _pre_budget - (time.time() - _t_pre)),
                )
                for _si in _swapped:
                    if os.path.exists(f"output/broll_{_si}.mp4"):
                        broll_files[_si] = f"output/broll_{_si}.mp4"
                if not _swapped:
                    break
                _check_idx = list(_swapped)
                if _pp_i > _pre_passes:
                    break

        try:
            from pipeline import clip_rank as _cr, word_align as _wa, phase7_assemble as _p7, yt_moments as _ym_rel, precision_broll as _pb_rel
            _cr.release()  # V7.3: free local CLIP (~250 MB) before captions/music/render
            _wa.release()
            _p7._SM_CACHE.clear(); _p7._MOTION_CACHE.clear()
            _ym_rel._SCENE_CACHE.clear(); _ym_rel._BARS.clear()
            _pb_rel._SEARCH_CACHE.clear(); _pb_rel._RESERVE.clear(); _pb_rel._SEG_BAD_MEDIA.clear()
            import gc as _gc, ctypes as _ctypes
            _gc.collect()
            _ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass
        print("[Phase 5] Generating captions with word-level timing...")
        # Pass args.format to customize resolution/style
        captions_ass = phase5.generate_captions(audio_files, script, args.format)
        
        print("[Phase 6] Generating background music...")
        # Determine music duration. Shorts = 35s, Long-form = total duration + padding
        if args.format == "short":
            music_duration = 35
        else:
            # For long-form, calculate total audio duration and pad it
            from pipeline.phase7_assemble import get_wav_duration
            total_audio = sum(get_wav_duration(f) for f in audio_files)
            music_duration = int(total_audio) + 15
            
        music_path = phase6.generate_music(topic["topic"], duration_seconds=music_duration)
        
        print("[Phase 7] Assembling final video with FFmpeg...")
        final_video = phase7.assemble_video(broll_files, audio_files, captions_ass, music_path, script, args.format)
        
        # ── Judge AI Quality Review Loop ──────────────────────────────────────
        review_metadata = _build_review_metadata()
        
        max_attempts = int(os.environ.get("JUDGE_MAX_ATTEMPTS", "3"))
        attempt = 1
        judge_start_time = time.time()
        
        runtime_guard_s = int(os.environ.get("JUDGE_RUNTIME_GUARD_SECONDS", "3300"))
        while attempt <= max_attempts:
            if attempt > 1 and time.time() - pipeline_start_time > runtime_guard_s:
                # V7.1: the guard may stop further REPAIR attempts, but it never approves anything.
                # (It used to write PASSED/85 after an ffprobe-only check -> unreviewed uploads on slow runs.)
                print(f"\n[Judge AI] Runtime guard ({runtime_guard_s // 60}m) reached after {attempt - 1} review(s); keeping the last real verdict.")
                break

            review_metadata = _build_review_metadata()
            print(f"\n[Judge AI] Review Attempt {attempt}/{max_attempts} for video: {final_video}...")
            try:
                review_result = judge.review_video(final_video, review_metadata)
                # V9.25: "judge could not look" (quota/overload) is not "judge rejected the footage": wait for a
                # full model (overload clears in minutes) instead of tearing down b-roll nobody judged
                _waits = int(os.environ.get("JUDGE_UNAVAILABLE_RETRIES", "3"))
                while review_result.get("unavailable") and _waits > 0 and \
                        time.time() - pipeline_start_time < runtime_guard_s - 600:
                    _waits -= 1
                    print(f"[Judge AI] judge unavailable (no full model answering); retrying in 5 min "
                          f"({_waits} retries left). The video is kept as is.")
                    time.sleep(int(os.environ.get("JUDGE_UNAVAILABLE_WAIT_S", "300")))
                    review_result = judge.review_video(final_video, review_metadata)
                if review_result.get("unavailable"):
                    print("[Judge AI] judge still unavailable: video kept, NOT approved (fail closed, no publish).")
                    with open("output/judge_report.json", "w") as rf:
                        json.dump(review_result, rf, indent=2)
                    try:  # V9.39: judge_only.py reviews THIS video later instead of regenerating it
                        if os.path.exists(final_video) and os.path.abspath(final_video) != os.path.abspath("output/final_short.mp4"):
                            shutil.copy(final_video, "output/final_short.mp4")
                        with open("output/.judge_pending", "w") as pf:
                            json.dump(review_metadata, pf)
                        print("[Judge AI] marked output/.judge_pending for a judge-only review on a later tick")
                    except Exception as _pe:
                        print(f"[Judge AI] could not mark judge pending: {_pe}")
                    sys.exit(1)
            except Exception as judge_err:
                ok, health_reason = _video_health_ok(final_video)
                print(f"[Judge AI] System error during review: {judge_err}")
                review_result = {
                    "score": 50,
                    "status": "REJECTED",
                    "reason": f"Judge AI review error: {judge_err}. Basic health: {health_reason}.",
                    "cohesiveness_score": 50,
                    "hook_score": 50,
                    "retention_score": 50,
                    "failed_segments": list(range(len(script.get("segments", [])))),
                    "issues": [f"Judge review system error: {judge_err}"],
                    "system_fallback": True,
                }
                with open("output/judge_report.json", "w") as rf:
                    json.dump(review_result, rf, indent=2)
                sys.exit(1)
            
            status = review_result.get("status", "PASSED")
            score = review_result.get("score", 100)
            reason = review_result.get("reason", "")
            failed_segs = review_result.get("failed_segments", [])
            
            print(f"[Judge AI] Score: {score}, Status: {status}")
            print(f"[Judge AI] Reason: {reason}")
            
            # Genuine quality gate: status == PASSED, score >= 85, zero failed segments
            if status == "PASSED" and score >= 85 and not failed_segs:
                print(f"[Judge AI] Video PASSED the quality review with authentic score {score}/100.")
                try:
                    from pipeline import topic_ledger as _tlm
                    _tlm.note(topic.get("topic", ""), "made", f"judge {score}", subject=str(topic.get("subject") or ""))
                except Exception:
                    pass
                with open("output/judge_report.json", "w") as rf:
                    json.dump(review_result, rf, indent=2)
                break
            
            if review_result.get("story_rejected"):  # V9.37: new footage cannot fix a script
                # V10.19 SURGICAL story fix: the judge names the failing lines (script_flags). Rewrite only those,
                # re-test the story BEFORE spending a render, re-voice (one take), re-cut only lines that changed or
                # grew, reuse all other footage + music, re-render, re-judge. Once per video.
                if not getattr(main, "_story_fix_done", False) and attempt < max_attempts and \
                        os.environ.get("JUDGE_STORY_FIX", "1") == "1":
                    main._story_fix_done = True
                    try:
                        _chg = phase2.repair_story_lines(script, topic, review_result.get("script_flags") or [], reason)
                    except Exception as _sfe:
                        print(f"[StoryFix] failed: {_sfe}")
                        _chg = []
                    if _chg:
                        try:
                            with open(script_json_path, "w") as f:
                                json.dump(script, f, indent=2)
                            _old_d = list(tts_durations or [])
                            print(f"[StoryFix] re-voicing the narration (one take); re-cutting changed lines {[i + 1 for i in _chg]}")
                            audio_files = phase3.generate_audio(script)
                            tts_durations = [get_wav_duration(f) for f in audio_files] if audio_files else []
                            _recut = sorted(set(_chg) | {i for i, d in enumerate(tts_durations)
                                                          if i < len(_old_d) and d > _old_d[i] + 0.35})
                            try:  # the cutting plan serves each planned shot once: release the lines to re-cut
                                from pipeline import yt_moments as _ymx
                                _pl = _ymx.build_plan()
                                _pl["served"] = [x for x in (_pl.get("served") or []) if str(x).split("_")[0] not in {str(i) for i in _recut}]
                                _ymx._save_plan(_pl)
                            except Exception as _ue:
                                print(f"[StoryFix] plan release skipped: {_ue}")
                            for idx in _recut:
                                for f_old in [f"output/broll_{idx}.mp4", f"output/broll_{idx}_b.mp4", f"output/broll_{idx}_a_norm.mp4",
                                              f"output/broll_{idx}_b_norm.mp4", f"output/broll_{idx}_normalized.mp4"]:
                                    if os.path.exists(f_old):
                                        os.remove(f_old)
                                os.environ["BROLL_REPAIR_MODE"] = "0"
                                seg = script["segments"][idx]
                                broll_files[idx] = phase4.fetch_broll(
                                    seg.get("broll_query", ""), args.format, idx,
                                    duration=tts_durations[idx] if idx < len(tts_durations) else 6.0,
                                    narration=seg.get("narration", ""), alt_queries=seg.get("broll_queries"),
                                    used_urls=used_urls, channel=channel_niche, topic=topic.get("topic", ""))
                            os.environ.pop("BROLL_REPAIR_MODE", None)
                            captions_ass = phase5.generate_captions(audio_files, script, args.format)
                            final_video = phase7.assemble_video(broll_files, audio_files, captions_ass, music_path, script, args.format)
                            for _k, _sg in enumerate(review_metadata.get("segments") or []):
                                if _k < len(script["segments"]):
                                    _sg["narration"] = script["segments"][_k].get("narration", "")
                            attempt += 1
                            continue
                        except Exception as _sfe2:
                            print(f"[StoryFix] rebuild failed: {_sfe2}")
                print("[Judge AI] narration does not tell the topic's story; footage repair cannot fix it. Not approved.")
                _note_ledger(topic, "story_fail", reason[:140])
                break
            if not failed_segs:
                print(f"[Judge AI] Video rejected or score {score} < 85 with no specific failed segments. Flagging all segments for repair.")
                failed_segs = list(range(len(script["segments"])))
            # V9.30 / V10.25 best-of repair: snapshot both broll_* AND assembled final_video + report so a lower-scoring
            # repair cleanly restores the exact best cut before the next repair or surgical fallback.
            try:
                import glob as _gl
                _bdir = "output/_best_broll"
                _bvid = "output/_best_video.mp4"
                if not hasattr(main, "_best"):
                    main._best = {"score": -1, "failed": [], "report": None, "broll": []}
                _better = (score > main._best["score"]) or (
                    score == main._best["score"] and main._best["failed"] and len(failed_segs) < len(main._best["failed"])
                )
                if _better:
                    shutil.rmtree(_bdir, ignore_errors=True)
                    os.makedirs(_bdir, exist_ok=True)
                    for _f in _gl.glob("output/broll_[0-9]*.mp4") + _gl.glob("output/broll_[0-9]*_*.json"):
                        if re.fullmatch(r"output/broll_\d+(\.mp4|_(credit|winner|source)\.json)", _f):
                            shutil.copy2(_f, _bdir)
                    if final_video and os.path.exists(final_video):
                        shutil.copy2(final_video, _bvid)
                    main._best = {"score": score, "failed": list(failed_segs), "report": dict(review_result), "broll": list(broll_files)}
                elif score < main._best["score"] and os.path.isdir(_bdir):
                    for _f in os.listdir(_bdir):
                        shutil.copy2(os.path.join(_bdir, _f), os.path.join("output", _f))
                    if os.path.exists(_bvid) and final_video:
                        shutil.copy2(_bvid, final_video)
                    if main._best.get("broll"):
                        broll_files = list(main._best["broll"])
                    if main._best.get("report"):
                        review_result = dict(main._best["report"])
                        reason = review_result.get("reason", reason)
                    print(f"[Judge AI] repair scored {score} < best {main._best['score']}: restored the best b-roll set & cut; "
                          f"repairing its failed segments {main._best['failed']} instead")
                    failed_segs = list(main._best["failed"])
            except Exception as _be:
                print(f"[Judge AI] best-of snapshot skipped: {_be}")
                
            if attempt == max_attempts:
                print(f"\n[Judge AI] Review loop reached max attempts ({max_attempts}). Invoking advanced Surgical Action & Re-edition Engine...")
                from pipeline.surgical_repair import surgical_repair_and_reverify
                repaired_ok, repaired_path, new_report = surgical_repair_and_reverify(
                    video_path=final_video,
                    report=review_result,
                    script=script,
                    format_type=args.format,
                    topic=topic.get("topic", ""),
                    channel=channel_niche
                )
                if repaired_ok:
                    print("[Surgical Action] Video successfully self-healed, re-assembled, and approved!")
                    final_video = repaired_path
                    review_result = new_report
                    _note_ledger(topic, "made", f"surgical {new_report.get('score', 85)}")
                    with open("output/judge_report.json", "w") as rf:
                        json.dump(review_result, rf, indent=2)
                    break
                else:
                    print(f"[Surgical Action] Quality gate FAILED (score={new_report.get('score', 0)}/100, failed={new_report.get('failed_segments')}). Refusing low-quality publish.")
                    _nr_unavail = bool(new_report.get("unavailable") or "unavailable" in str(new_report.get("reason", "")).lower())
                    _note_ledger(
                        topic,
                        "story_fail" if new_report.get("story_rejected") else ("infeasible" if _nr_unavail or len(new_report.get("failed_segments") or []) >= 2 else "judge_fail"),
                        str(new_report.get("reason") or f"surgical score={new_report.get('score')}")[:140],
                        infra=_nr_unavail,
                    )
                    with open("output/judge_report.json", "w") as rf:
                        json.dump(new_report, rf, indent=2)
                    sys.exit(1)
                
            repair_guard_s = int(os.environ.get("JUDGE_REPAIR_GUARD_SECONDS", str(max(2400, runtime_guard_s - 900))))
            # Always record & ban the rejected sources BEFORE either surgical swap or rehunt
            _ban_yt = []
            for idx in failed_segs:
                if idx < 0 or idx >= len(script["segments"]):
                    continue
                for _sp_file in (f"output/broll_{idx}_credit.json", f"output/broll_{idx}_source.json"):
                    try:
                        from pipeline import open_sources as _osrc_fn
                        with open(_sp_file) as _cf:
                            _cr = json.load(_cf)
                        for _uk in ("url", "source_url", "video_url", "media_url", "media_id"):
                            if _cr.get(_uk):
                                used_urls.update(_osrc_fn.media_tokens(str(_cr[_uk])))
                        _vu = str(_cr.get("video_url") or _cr.get("source_url") or "")
                        if _vu:
                            used_urls.add(_vu)
                            _fp_ban = phase4._candidate_fingerprint({"video_url": _vu, "title": _cr.get("title", "")})
                            used_urls.add(_fp_ban)
                            if _fp_ban.startswith("yt:"):
                                _ban_yt.append(_fp_ban.split(":", 1)[1])
                            _ban_yt.append(_vu)
                    except Exception:
                        pass
            try:
                if _ban_yt:
                    from pipeline import yt_moments as _ym_ban
                    _ym_ban.ban_sources(_ban_yt)
            except Exception:
                pass

            # V11.4 Surgical-First Swap: when only 1-2 segments failed visually (story clean), swap ONLY those
            # segments in ~45-90s via diverse web B-roll scan instead of spending 10-15m in full-video rehunt.
            _surg_swapped = set()
            if (not review_result.get("story_rejected")) and 1 <= len(failed_segs) <= 2 and os.environ.get("SURGICAL_FIRST_POST_RENDER", "1") == "1":
                try:
                    from pipeline import surgical_repair as _sr_post
                    print(f"[Judge AI] V11.4 Fast Surgical Swap for {len(failed_segs)} failed segment(s) {failed_segs} (skipping slow rehunt)...")
                    _sw = _sr_post.repair_segments_batch(
                        list(failed_segs), script, format_type=args.format, topic=topic.get("topic", ""),
                        channel=channel_niche, report=review_result, used_urls=used_urls,
                        total_budget_seconds=240.0,
                    )
                    for _si in _sw:
                        _cand_p = f"output/broll_{_si}.mp4"
                        if os.path.exists(_cand_p) and os.path.getsize(_cand_p) > 10_000:
                            broll_files[_si] = _cand_p
                            _surg_swapped.add(_si)
                except Exception as _sre:
                    print(f"[Judge AI] Surgical-first note: {_sre}")

            _rem_failed = [i for i in failed_segs if i not in _surg_swapped]
            # Fallback to YouTube CC rehunt ONLY for remaining unswapped failures or wide (>=3) rejections
            _rehunted = set()
            if _rem_failed:
                try:
                    from pipeline import footage_first as _ffr
                    _rehunted = _ffr.rehunt(list(_rem_failed), script, topic,
                                            f"{reason} " + " ".join(map(str, review_result.get("issues") or [])))
                except Exception as _rhe:
                    print(f"[Rehunt] skipped: {_rhe}")
                _nseg = len(script.get("segments") or [])
                if attempt == 1 and len(failed_segs) >= 3 and len(failed_segs) >= float(os.environ.get(
                        "JUDGE_FAILFAST_SHARE", "0.6")) * max(1, _nseg) and len(_rehunted) * 2 < len(failed_segs):
                    print(f"[Judge AI] {len(failed_segs)}/{_nseg} segments rejected and the fresh hunt re-shot only "
                          f"{len(_rehunted)}: real footage for this story does not exist. Not approved.")
                    _note_ledger(topic, "infeasible", f"judge rejected {len(failed_segs)}/{_nseg} segs (rehunt {len(_rehunted)})")
                    break
            print(f"[Judge AI] Post-rejection repair summary: surgical={sorted(_surg_swapped)}, re-hunted={sorted(_rehunted)}, rem={_rem_failed}")
            for idx in _rem_failed:
                if time.time() - pipeline_start_time > repair_guard_s:
                    break
                if idx < 0 or idx >= len(script["segments"]):
                    continue
                seg = script["segments"][idx]
                dur = tts_durations[idx] if tts_durations else 6.0

                # Delete existing failed broll files to ensure a fresh clip is sourced
                for f_old in [
                    f"output/broll_{idx}.mp4", f"output/broll_{idx}_b.mp4",
                    f"output/broll_{idx}_a_norm.mp4", f"output/broll_{idx}_b_norm.mp4",
                    f"output/broll_{idx}.jpg", f"output/broll_{idx}_normalized.mp4",
                    f"output/broll_{idx}_credit.json", f"output/broll_{idx}_winner.json", f"output/broll_{idx}_temp.mp4"
                ]:
                    if os.path.exists(f_old):
                        try:
                            os.remove(f_old)
                        except Exception:
                            pass
                
                if idx in _rehunted:  # V10.14: its new hunted shot is in the plan; cut it like a planned shot
                    repair_queries = list(seg.get("broll_queries") or [])
                    primary_query = seg.get("broll_query", "") or (repair_queries[0] if repair_queries else "")
                    print(f"[Judge AI] Segment {idx}: cutting its NEW hunted shot")
                    os.environ["BROLL_REPAIR_MODE"] = "0"
                else:
                    repair_queries = _repair_queries(seg, reason, judge_issues=review_result.get("issues"), topic=topic.get("topic", ""))
                    primary_query = repair_queries[0] if repair_queries else seg.get("broll_query", "")
                    print(f"[Judge AI] Re-fetching Segment {idx} with primary query '{primary_query}' and {len(repair_queries)} repair queries...")
                    os.environ["BROLL_REPAIR_MODE"] = "1"
                bpath = phase4.fetch_broll(
                    primary_query,
                    args.format,
                    idx,
                    duration=dur,
                    narration=seg.get("narration", ""),
                    alt_queries=repair_queries,
                    used_urls=used_urls,
                    channel=channel_niche,
                    topic=topic.get("topic", "")
                )
                broll_files[idx] = bpath
                if primary_query and idx not in _rehunted:
                    seg["broll_query"] = primary_query[:120]
            os.environ.pop("BROLL_REPAIR_MODE", None)
            try:
                from pipeline import clip_rank as _cr
                _cr.release()  # repair re-fetch reloads CLIP (~250 MB); free it before re-assembly
            except Exception:
                pass

            print("[Judge AI] Re-assembling video after updating failed B-roll clips...")
            final_video = phase7.assemble_video(broll_files, audio_files, captions_ass, music_path, script, args.format)
            attempt += 1

        # V7.1 hard gate: only a real, passing Judge verdict on the FINAL video may continue to publish.
        _rr = locals().get("review_result") or {}
        if not (_rr.get("status") == "PASSED" and int(_rr.get("score") or 0) >= 85 and not _rr.get("failed_segments")):
            print(f"[Judge AI] Quality gate FAILED (no passing review of the final cut: score={_rr.get('score')}, "
                  f"status={_rr.get('status')}). Refusing low-quality publish.")
            _unav = bool(_rr.get("unavailable") or _rr.get("system_fallback"))
            _n_fail = len(_rr.get("failed_segments") or [])
            _note_ledger(
                topic,
                "story_fail" if _rr.get("story_rejected") else ("infeasible" if _unav or _n_fail >= 2 else "judge_fail"),
                str(_rr.get("reason") or f"judge score={_rr.get('score')}")[:140],
                infra=_unav,
            )
            with open("output/judge_report.json", "w") as rf:
                json.dump({**_rr, "status": "REJECTED"}, rf, indent=2)
            sys.exit(1)

        # Verify final video health before proceeding
        ok, health_reason = _video_health_ok(final_video)
        if not ok:
            print(f"[Generate] Warning: Final video health issue ({health_reason}). Re-assembling with authentic documentary visual recovery...")
            from pipeline.phase7_assemble import _harvest_emergency_visual
            for idx in range(len(script["segments"])):
                old_b = f"output/broll_{idx}.mp4"
                if os.path.exists(old_b):
                    try:
                        os.remove(old_b)
                    except Exception:
                        pass
                seg = script["segments"][idx]
                dur = tts_durations[idx] if tts_durations else 6.0
                _harvest_emergency_visual(
                    seg.get("broll_query", ""),
                    seg.get("narration", ""),
                    old_b,
                    1080 if args.format == "short" else 1920,
                    1920 if args.format == "short" else 1080,
                    duration=dur,
                    script_topic=script.get("title", "") or script.get("topic", ""),
                    channel=channel_niche
                )
                broll_files[idx] = old_b
            final_video = phase7.assemble_video(broll_files, audio_files, captions_ass, music_path, script, args.format)

        # ── Attach Rotating Interactive Enterprise Portfolio Bumper (4.0s) ──
        bumpers_dir = "assets/bumpers"
        bumper_files = []
        if os.path.exists(bumpers_dir):
            bumper_files = sorted([
                os.path.join(bumpers_dir, f) for f in os.listdir(bumpers_dir)
                if f.endswith(".mp4") and not f.endswith(".temp.mp4")
            ])
        
        bumper_path = None
        if bumper_files:
            import secrets
            bumper_path = secrets.choice(bumper_files)
            print(f"[Phase 7b] Selected outro ad with zero pattern from {len(bumper_files)} candidates: {os.path.basename(bumper_path)}")
        elif os.path.exists("assets/ad_bumper_ch1.mp4"):
            bumper_path = "assets/ad_bumper_ch1.mp4"
            print(f"[Phase 7b] Fallback outro ad selected: {os.path.basename(bumper_path)}")

        # ── Shorts Outro Bumper: disabled by default so 9:16 Shorts keep an unbroken infinite loop & full -14 LUFS loudness ──
        if bumper_path and os.path.exists(bumper_path) and args.format == "short" and os.environ.get("ENABLE_SHORTS_BUMPER") == "1":
            print(f"[Phase 7b] Appending Interactive Enterprise Bumper ({os.path.basename(bumper_path)})...")
            try:
                concat_list = "output/concat_bumper_list.txt"
                with open(concat_list, "w") as f:
                    f.write(f"file '{os.path.abspath(final_video)}'\n")
                    f.write(f"file '{os.path.abspath(bumper_path)}'\n")
                final_with_ad = "output/final_short_with_ad.mp4"
                cmd_cat = [
                    "ffmpeg", "-y", "-f", "concat", "-safe", "0",
                    "-i", concat_list, "-c", "copy", final_with_ad
                ]
                res = subprocess.run(cmd_cat, capture_output=True)
                if res.returncode == 0 and os.path.exists(final_with_ad) and os.path.getsize(final_with_ad) > 1000:
                    import shutil
                    shutil.move(final_with_ad, final_video)
                    print(f"[Phase 7b] Enterprise bumper appended successfully via stream copy to {final_video}.")
                else:
                    print(f"[Phase 7b] Direct copy concat fallback; re-encoding transition...")
                    cmd_reencode = [
                        "ffmpeg", "-y", "-threads", "2",
                        "-i", final_video,
                        "-i", bumper_path,
                        "-filter_complex", "[0:v:0][0:a:0][1:v:0][1:a:0]concat=n=2:v=1:a=1[v][a]",
                        "-map", "[v]", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "superfast", "-crf", "19", "-threads", "2", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "192k",
                        final_with_ad
                    ]
                    res2 = subprocess.run(cmd_reencode, capture_output=True)
                    if res2.returncode == 0 and os.path.exists(final_with_ad):
                        import shutil
                        shutil.move(final_with_ad, final_video)
                        print(f"[Phase 7b] Enterprise bumper appended successfully via re-encode to {final_video}.")
                    else:
                        print(f"[Phase 7b] Warning: Re-encode concat failed: {res2.stderr.decode('utf-8', errors='ignore')}")
            except Exception as b_err:
                print(f"[Phase 7b] Warning: Bumper append encountered error: {b_err}")

        print("[Phase 8] Generating thumbnail...")
        thumb_text = script.get("thumbnail_text") or script.get("title") or "SECRET REVEALED"
        try:
            thumbnail = phase8.generate_thumbnail(final_video, thumb_text, topic_prompt=script.get("title", ""), channel=channel_niche, look=script.get("look"))
        except Exception as th_err:
            # V7: the thumbnail is cosmetic; a finished, judge-approved video must still ship
            print(f"[Phase 8] Thumbnail failed ({th_err}); falling back to a plain frame.")
            thumbnail = "output/thumbnail.jpg"
            try:
                subprocess.run(["ffmpeg", "-y", "-ss", "1.5", "-i", final_video, "-frames:v", "1",
                                "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920", "-q:v", "2", thumbnail],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
            except Exception as th2:
                print(f"[Phase 8] Fallback frame failed too ({th2}); publishing without custom thumbnail.")
                thumbnail = None
        
        # V7.5 per-element QC (sound, picture, rhythm, captions, words, thumbnail, credits): hard fails block publish
        try:
            from pipeline import qc_report
            _qc = qc_report.run(final_video, script, thumbnail, args.format)
            if not _qc["pass"] and os.environ.get("QC_ENFORCE", "1") == "1":
                print(f"[QC] Refusing publish: {_qc['hard']}")
                _note_ledger(topic, "qc_fail", "; ".join(_qc.get("hard") or [])[:140])
                sys.exit(1)
        except SystemExit:
            raise
        except Exception as _qe:
            print(f"[QC] report skipped: {_qe}")

        # Append footage credits to description if footage_credits.json exists
        description_text = script["description"]
        if os.path.exists("output/footage_credits.json"):
            try:
                with open("output/footage_credits.json", "r") as fc_file:
                    fc_data = json.load(fc_file)
                    if fc_data:
                        credits_str = "\n\n--- FOOTAGE CREDITS ---\n"
                        for fc_item in fc_data:
                            name = fc_item.get("name") or ""
                            handle = fc_item.get("handle") or fc_item.get("display_tag") or ""
                            v_url = fc_item.get("url") or ""
                            chan_url = fc_item.get("channel_url") or ""
                            
                            if name and handle and handle != f"@{name}" and handle != "@YouTube" and name != "YouTube":
                                tag = f"{name} ({handle})"
                            elif name and name != "YouTube":
                                tag = name
                            elif handle and handle != "@YouTube":
                                tag = handle
                            else:
                                tag = "YouTube Creator"
                                
                            ref_url = v_url or chan_url
                            if ref_url:
                                credits_str += f"• {(chr(34) + fc_item.get('title', '')[:60] + chr(34) + ' by ') if fc_item.get('title') else 'Footage: '}{tag}{(' (' + fc_item['license'] + ', cropped/edited)') if fc_item.get('license') else ''} — {ref_url}\n"
                            else:
                                credits_str += f"• Footage courtesy: {tag}\n"
                        
                        if "--- FOOTAGE CREDITS" not in description_text:
                            description_text = description_text.rstrip() + credits_str
            except Exception as fc_err:
                print(f"[Generate] Warning: Could not append footage credits to description: {fc_err}")

        # V6: licence-required music attribution (CC-BY) in the description
        if os.path.exists("output/music_credit.json"):
            try:
                with open("output/music_credit.json", "r") as mc_file:
                    mc_line = str(json.load(mc_file).get("credit") or "").strip()
                if mc_line and "MUSIC" not in description_text:
                    description_text = description_text.rstrip() + "\n\n--- MUSIC ---\n" + mc_line
            except Exception as mc_err:
                print(f"[Generate] Warning: music credit note: {mc_err}")

        # Append enterprise portfolio link to description
        enterprise_cta = "\n\n🚀 Work with us / Bespoke Web Design & Content Automation:\n• Dream Heights 3D: https://dreamheights-source.vercel.app\n• BioPrac Health SaaS: https://myhealthprac.vercel.app\n• DM 'BUILD' or Tap link in bio"
        if "dreamheights" not in description_text.lower():
            description_text = description_text.rstrip() + enterprise_cta

        # Save metadata for publish step
        metadata_path = "output/metadata.json"
        metadata = {
            "title":       script["title"],
            "description": description_text,
            "tags":        script["tags"],
            "category_id": script.get("category_id", "27"),
            "publish_at":  script.get("publish_at"),
            "format":      args.format,
            "video_path":  final_video,
            "thumbnail":   thumbnail
        }
        with open(metadata_path, "w") as f:
            json.dump(metadata, f, indent=2)
            
        # Extract 1 representative review frame per segment for inspection
        keep_files = [
            os.path.basename(final_video),
            os.path.basename(thumbnail or "thumbnail.jpg"),
            "captions.ass",
            "music.wav",
            "metadata.json",
            "topic.json",
            "script.json",
            "judge_report.json",
            "footage_credits.json",
            "music_credit.json"
        ]
        # Retain TTS audio segments so downstream stages never encounter missing audio files
        for f_cand in os.listdir("output"):
            if f_cand.startswith("tts_") and f_cand.endswith(".wav"):
                keep_files.append(f_cand)
        try:
            cum_time = 0.0
            for idx_seg in range(len(script.get("segments", []))):
                seg_dur = tts_durations[idx_seg] if idx_seg < len(tts_durations) else (28.0 / len(script["segments"]))
                sample_time = cum_time + (seg_dur * 0.5)
                cum_time += seg_dur
                frame_out = f"output/frame_seg_{idx_seg}.jpg"
                subprocess.run(
                    ["ffmpeg", "-y", "-ss", f"{sample_time:.2f}", "-i", final_video, "-vframes", "1", "-q:v", "2", frame_out],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
                )
                if os.path.exists(frame_out):
                    keep_files.append(os.path.basename(frame_out))
        except Exception as f_err:
            print(f"[Generate] Warning: Review frame extraction: {f_err}")

        # Cleanup intermediate files in output/ to save space
        print("Cleaning up intermediate files...")
        for f in os.listdir("output"):
            if f not in keep_files:
                path = os.path.join("output", f)
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                    elif os.path.isdir(path):
                        import shutil
                        shutil.rmtree(path)
                except Exception as e:
                    print(f"Warning: Could not remove temporary file {f}: {e}")
        import gc
        gc.collect()

        print(f"\n✅ Generation complete. Video: {final_video}")
        print("Artifact ready. Trigger the Publish workflow in GitHub mobile app to upload.")
        
    except Exception as err:
        print(f"\n❌ Pipeline failed during execution: {err}")
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()
