"""V7 precision B-roll: literal, verified, licensed stock only.

Why: the legacy engine fans out to ~12 sources (Archive.org, Wikimedia, DVIDS, Pollinations AI
images, textured cards). On real runs it surfaced bodycam footage and a Club Med ad for a
Leidenfrost video, and filled misses with AI stills. This engine:

  1. searches only Pexels + Pixabay video (+ NASA for space) with the segment query, its alt
     queries and the topic's verified literal shots,
  2. text-prescores by SUBJECT words in slug/tags (a clip that is not of the subject is never
     shown to vision unless nothing is),
  3. lets Gemini vision rank 3-frame strips (start/mid/end of the clip) against the exact line,
  4. downloads + deep-inspects the winner,
  5. on a miss, HOLDS on the subject: reuses a runner-up that already scored >= HOLD_MIN for an
     earlier segment of this video (never an AI image, never a random archive file).
Returns the normalized clip path or None (caller then runs the legacy engine).
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import requests

ACCEPT_MIN = int(os.environ.get("PRECISION_ACCEPT_MIN", "72"))
HOLD_MIN = int(os.environ.get("PRECISION_HOLD_MIN", "62"))
_SEARCH_CACHE: dict[tuple, list] = {}
_RESERVE: list[dict] = []  # verified-relevant runner-ups from earlier segments of this video
_SEG_BAD_MEDIA: dict[str, set[str]] = {}  # V12.5: failed candidate tokens per segment (stop duplicate re-slicing)


def _mark_seg_bad(pb, segment_index, cand: dict) -> None:
    try:
        from pipeline import open_sources as _osrc_u
        bad = _SEG_BAD_MEDIA.setdefault(str(segment_index), set())
        if cand.get("video_url"):
            bad.add(cand["video_url"])
        bad.add(pb._candidate_fingerprint(cand))
        bad.update(_osrc_u.media_tokens(cand))
    except Exception:
        pass


def _clear_seg_still(segment_index) -> None:
    p_still = f"output/broll_{segment_index}.jpg"
    if os.path.exists(p_still):
        try:
            os.remove(p_still)
        except OSError:
            pass

_STOP = set("""a an the of in on at to for from with by and or but is are was were be been being this that these
those it its into over under than then as up down out off very just how why what when where who which
your you we our they their them he she his her not no can will would could should has have had do does did
shot close closeup macro slow motion footage video clip view scene background cinematic 4k hd""".split())


_CGI_RE = re.compile(r"\b(animation|animated|3d|render(ed|ing)?|cgi|abstract|digital art|wallpaper|illustration|"
                     r"motion graphics?|loop(able|ing)?|visuali[sz]er|particles?|hologram|futuristic background|"
                     r"screensaver|cartoon|generated|ai art|simulation|simulated|sim)\b", re.I)


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", str(s).lower()) if w not in _STOP}


def _stem(w: str) -> str:
    for suf in ("ing", "es", "s", "ed"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def _stems(s) -> set[str]:
    if isinstance(s, (list, tuple, set)):
        s = " ".join(map(str, s))
    return {_stem(w) for w in _words(s)}


def _topic_meta() -> dict:
    try:
        with open("output/topic.json") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _osrc_vid_search(kind: str, q: str, n: int = 4) -> list[dict]:
    """Unified adapter calling open_sources stock/institutional engines in precision_broll schema."""
    try:
        from pipeline import open_sources as osrc
        fn = {
            "coverr": osrc.coverr_videos,
            "dvids": osrc.dvids_videos,
            "archive": osrc.archive_videos,
            "commons": lambda query, cnt: osrc.commons_videos(query, [query], n=cnt),
        }.get(kind)
        if not fn:
            return []
        rows = fn(q, n) or []
        out = []
        for c in rows:
            u = c.get("url") or c.get("video_url") or ""
            if not u:
                continue
            pfs = [pu for _, pu in (c.get("preview_frames") or []) if pu]
            th = c.get("thumb_url") or (pfs[0] if pfs else "")
            if not th and not pfs:
                continue
            out.append({
                "video_url": u, "thumb_url": th, "preview_pics": pfs,
                "width": c.get("width") or 1280, "height": c.get("height") or 720,
                "duration": c.get("duration") or 0.0, "page_url": c.get("page_url") or "",
                "title": c.get("title") or q, "tags": c.get("tags") or [],
                "source": c.get("source") or kind.title(), "license": c.get("license") or "",
                "uploader_name": c.get("author") or c.get("source") or "",
            })
        return out
    except Exception:
        return []


def _search(fn, *args):
    fname = getattr(fn, "__name__", repr(fn))
    key = (fname,) + tuple(args)
    if key not in _SEARCH_CACHE:
        try:
            _SEARCH_CACHE[key] = fn(*args) or []
        except Exception as e:
            print(f"[Precision] search {fname}{args[:1]} failed: {e}")
            _SEARCH_CACHE[key] = []
    return _SEARCH_CACHE[key]


def _svs_candidates(query: str, n: int = 4) -> list[dict]:
    """NASA Scientific Visualization Studio: public-domain 1080p science footage (no API key)."""
    out = []
    try:
        r = requests.get("https://svs.gsfc.nasa.gov/api/search/", params={"search": query, "limit": n * 2}, timeout=20)
        for it in (r.json().get("results") or [])[: n * 2]:
            if len(out) >= n:
                break
            try:
                d = requests.get(f"https://svs.gsfc.nasa.gov/api/{it['id']}/", timeout=20).json()
            except Exception:
                continue
            mp4s, thumb = [], None
            for g in d.get("media_groups") or []:
                for x in g.get("items") or []:
                    inst = x.get("instance") or x
                    u = str(inst.get("url") or "")
                    if u.endswith(".mp4") and 1080 <= int(inst.get("height") or 0) <= 2160:
                        mp4s.append((int(inst.get("height") or 0), u))
                    elif u.lower().endswith((".png", ".jpg")) and not thumb:
                        thumb = u
            if not mp4s:
                continue
            mp4s.sort()
            mi = d.get("main_image") or {}
            out.append({"video_url": mp4s[0][1].replace("http://", "https://"), "width": 1920, "height": mp4s[0][0],
                        "thumb_url": (mi.get("url") if isinstance(mi, dict) else None) or thumb,
                        "title": str(d.get("title") or ""), "tags": [str(k) for k in (d.get("keywords") or [])][:12],
                        "page_url": str(d.get("url") or ""), "source": "NASA SVS"})
    except Exception as e:
        print(f"[Precision] NASA SVS search failed '{query}': {e}")
    return out


def _strip(cand: dict) -> bytes | None:
    from PIL import Image
    hdr = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
    pics = [u for u in (cand.get("preview_pics") or []) if u]
    urls = [pics[0], pics[len(pics) // 2], pics[-1]] if len(pics) >= 3 else [cand.get("thumb_url")]
    frames = []
    for u in urls:
        if not u:
            continue
        try:
            r = requests.get(u, headers=hdr, timeout=8)
            r.raise_for_status()
            im = Image.open(io.BytesIO(r.content)).convert("RGB")
            im.thumbnail((360, 360))
            frames.append(im)
        except Exception:
            continue
    if not frames:
        return None
    hgt = min(f.height for f in frames)
    frames = [f.resize((max(1, int(f.width * hgt / f.height)), hgt)) for f in frames]
    strip = Image.new("RGB", (sum(f.width for f in frames) + 8 * (len(frames) - 1), hgt))
    x = 0
    for f in frames:
        strip.paste(f, (x, 0))
        x += f.width + 8
    buf = io.BytesIO()
    strip.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _keep_len(src: str, duration: float) -> float:
    """Keep up to 2x the line length of real source footage (never loop it) so phase7's second
    sub-shot shows NEW frames instead of replaying the first shot zoomed in."""
    try:
        import subprocess
        L = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                           "-of", "csv=p=0", src], timeout=30).strip())
    except Exception:
        return duration
    return round(max(duration, min(L - 0.05, 2 * duration + 1.0)), 3)


def _clean_span(src: str, duration: float):
    """V9.47 (offset, length) of the source that contains NO hard cut or baked-in graphic, at least `duration` long.
    A Pexels tanker clip ended in a promo slash-wipe that landed on screen in the business demo (only frames near the
    start were inspected). None = no clean span long enough -> try the next candidate."""
    keep = _keep_len(src, duration)
    try:
        import subprocess
        L = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                           "-of", "csv=p=0", src], timeout=30).strip())
        from pipeline.yt_moments import _scene_cuts
        cuts = _scene_cuts(src, 0.0, min(L, keep + 0.4))
    except Exception:
        return (0.0, keep)
    if not cuts:
        return (0.0, keep)
    if cuts[0] >= duration + 0.25:
        return (0.0, round(cuts[0] - 0.15, 3))
    bounds = [0.0] + cuts + [L]
    a, b = max(zip(bounds, bounds[1:]), key=lambda ab: ab[1] - ab[0])
    if b - a - 0.3 >= duration:
        off = round(a + 0.15, 3)
        return (off, round(min(b - 0.15 - off, 2 * duration + 1.0), 3))
    return None


def _finalize(pb, cand: dict, segment_index, out_path, w, h, duration, channel, used_urls, label: str,
              query: str, narration: str, topic: str) -> bool:
    tmp = f"output/temp_precision_{segment_index}.mp4"
    if not pb._download_video_robust(cand["video_url"], tmp, segment_index, candidate_info=cand,
                                     query=query, narration=narration, topic=topic):
        _mark_seg_bad(pb, segment_index, cand)
        return False
    _span = _clean_span(tmp, duration)
    if _span is None:
        _mark_seg_bad(pb, segment_index, cand)
        print(f"[Precision] Segment {segment_index}: '{str(cand.get('title', ''))[:50]}' has a cut/graphic inside every "
              f"usable span; next candidate")
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    pb._mark_used_url(cand["video_url"], used_urls)
    pb._mark_used_url(pb._candidate_fingerprint(cand), used_urls)
    pb._save_broll_source_meta(segment_index, f"{str(cand.get('source', 'STOCK')).upper()} // FOOTAGE", cand["video_url"])
    try:
        with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
            json.dump({"matched_query": cand.get("title") or query, "source": cand.get("source", ""),
                       "engine": "precision_v7", "mode": label, "vscore": cand.get("_vscore")}, wf)
        if not os.path.exists(f"output/broll_{segment_index}_credit.json"):
            with open(f"output/broll_{segment_index}_credit.json", "w") as cf:
                json.dump({"source": cand.get("source", ""), "video_url": cand.get("page_url") or cand["video_url"],
                           "title": cand.get("title", ""), "uploader_name": cand.get("uploader_name") or cand.get("author") or cand.get("source", "")}, cf)
    except Exception:
        pass
    pb._image_to_ken_burns_video(tmp, out_path, w, h, _span[1], niche=channel, caption="", start_offset=_span[0])
    try:
        os.remove(tmp)
    except OSError:
        pass
    ok = os.path.exists(out_path) and os.path.getsize(out_path) > 10_000
    if ok:
        try:  # V9.30: a replacement that looks like another segment is a repeat (judge: "visual duplicate")
            from pipeline import yt_moments as _ymd
            if _ymd.looks_duplicate(out_path, segment_index):
                print(f"[Precision] Segment {segment_index}: {cand.get('source')} clip looks like another segment; next")
                _mark_seg_bad(pb, segment_index, cand)
                os.remove(out_path)
                return False
        except Exception:
            pass
        _clear_seg_still(segment_index)
        print(f"[Precision] Segment {segment_index}: {label} {cand.get('source')} '{cand.get('title', '')[:50]}' vscore={cand.get('_vscore')}")
    return ok


def fetch(query: str, format_type: str, segment_index, duration: float, narration: str,
          alt_queries: list[str] | None, used_urls: set | None, channel: str, topic: str,
          accept_min: int | None = None, broad: bool = False) -> str | None:
    if os.environ.get("PRECISION_BROLL", "1") == "0":
        return None
    amin = int(accept_min or ACCEPT_MIN)  # per-call bar (never mutate the module global: threads share it)
    from pipeline import phase4_broll as pb
    from pipeline.vision_match import vision_rank_broll_detailed

    t0 = time.monotonic()
    # V7.4 shot plan: literal "what the camera shows" for THIS line drives every matcher below
    try:
        from pipeline import shot_plan
        _sp = shot_plan.for_segment(segment_index)
    except Exception:
        _sp = {}
    shows = _sp.get("shows", "")
    must = _sp.get("must", [])
    repair = os.environ.get("BROLL_REPAIR_MODE") == "1"  # judge rejected the planned shot: honour repair queries
    if shows and not repair and not broad:
        narration = f"{narration} || SHOT MUST LITERALLY SHOW: {shows}"  # vision + inspection judge against the shot
    if _sp.get("query") and not broad and not repair:
        alt_queries = [query] + list(alt_queries or [])
        query = _sp["query"]
    orientation = "portrait" if format_type == "short" else "landscape"
    w, h = (1080, 1920) if format_type == "short" else (1920, 1080)
    out_path = f"output/broll_{segment_index}.mp4"
    # V7 tier 0: the exact moment from real Creative-Commons YouTube footage of the subject
    try:
        if broad:
            raise StopIteration  # broad retry: stock only, the moment plan was already tried
        from pipeline import yt_moments
        # V8.7: planned shot first (not in judge repair: it was the rejected one), then up to N storyboard spares
        # from the same scouted footage; only after those does the segment fall through to stock.
        tries = ([] if repair else ["plan"]) + ["spare"] * int(os.environ.get("FOOTAGE_SPARE_TRIES", "4"))
        yp = None
        for _kind in tries:
            if _kind == "plan":
                yp = yt_moments.clip_for_segment(segment_index, duration, out_path, w, h)
            else:
                yp = yt_moments.spare_for_segment(segment_index, duration, out_path, w, h,
                                                  words=f"{shows} {narration.split(' || ')[0]}")
                if yp is None:
                    break
            if not yp:
                continue
            if _kind == "spare" and yt_moments.looks_duplicate(yp, segment_index):
                try:
                    os.remove(yp)
                except OSError:
                    pass
                yp = None
                continue
            # the planner saw ONE keyframe; the cut spans seconds -> verify start/mid/end like any stock clip
            _in = narration if _kind == "plan" else narration.split(" || ")[0]  # a spare is judged on the LINE
            ok_cut, why_cut = pb._deep_inspect_video_frames(yp, query=query, narration=_in, topic=topic, trusted=True)
            if not ok_cut:  # V8.7: a bad frame AFTER the line's length -> trim the cut there instead of losing the shot
                _bt = re.search(r"at t=([\d.]+)s", str(why_cut))
                if _bt and float(_bt.group(1)) - 0.25 >= float(duration) + 0.3:
                    _trim = yp.replace(".mp4", "_trim.mp4")
                    try:
                        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", yp, "-t", f"{float(_bt.group(1)) - 0.25:.2f}",
                                        "-c", "copy", _trim], check=True, timeout=60)
                        ok2, why2 = pb._deep_inspect_video_frames(_trim, query=query, narration=_in, topic=topic, trusted=True)
                        if ok2:
                            os.replace(_trim, yp)
                            ok_cut = True
                            print(f"[YTMoments] Segment {segment_index}: trimmed cut before bad frame at {_bt.group(1)}s")
                        else:
                            os.remove(_trim)
                    except Exception:
                        pass
            if ok_cut:
                break
            print(f"[YTMoments] Segment {segment_index} cut rejected by frame inspection: {why_cut}")
            _ln = yt_moments.LAST_USED.get(str(segment_index)) or {}
            _bad_vid = str(_ln.get("id") or "")
            if _bad_vid and re.search(
                r"anachronism|wristwatch|digital watch|blue (?:plastic )?tarps?|green (?:mesh|plastic)|"
                r"mesh fenc|plastic fenc|backyard|hobbyist|re-?enact(?:ment|or)?|"
                r"watermark|baked[- ]in subtitles?|hardcoded subtitles?",
                str(why_cut or ""), re.I,
            ):
                yt_moments.ban_sources([_bad_vid])
                print(f"[YTMoments] Segment {segment_index}: banned systemic source {_bad_vid} after frame rejection")
            # drop the rejected clip AND its credit/winner sidecars (else the description credits a clip we never used)
            for _f in (yp, f"output/broll_{segment_index}_credit.json", f"output/broll_{segment_index}_winner.json"):
                try:
                    os.remove(_f)
                except OSError:
                    pass
            yp = None
        if yp:
            pb._image_to_ken_burns_video(yp, out_path, w, h, _keep_len(yp, duration), niche=channel, caption="")
            try:
                os.remove(yp)
            except OSError:
                pass
            if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                try:
                    from pipeline import visual_dedup as _vd
                    _is_dup, _dup_i, _dup_d = _vd.is_visual_duplicate(out_path, segment_index)
                    if _is_dup:
                        print(f"[YTMoments] segment {segment_index}: rejected visual duplicate of Seg {_dup_i + 1} (diff={_dup_d:.1f})")
                        for _df in (out_path, f"output/broll_{segment_index}_credit.json", f"output/broll_{segment_index}_winner.json", f"output/broll_{segment_index}_b.mp4"):
                            try:
                                os.remove(_df)
                            except OSError:
                                pass
                        raise StopIteration("visual duplicate")
                except StopIteration:
                    raise
                except Exception:
                    pass
                ln = yt_moments.LAST_USED.get(str(segment_index)) or \
                    yt_moments.build_plan()["lines"].get(str(segment_index).split("_")[0], {})
                pb._mark_used_url(f"yt:{ln.get('id')}@{int(ln.get('t', 0))}", used_urls)
                pb._save_broll_source_meta(segment_index, "YOUTUBE CC // FOOTAGE", f"https://youtu.be/{ln.get('id')}")
                return out_path
    except StopIteration:
        pass
    except Exception as e:
        print(f"[YTMoments] segment {segment_index} error: {e}")

    meta = _topic_meta()
    subject = _stems(meta.get("subject") or "")
    shots = [s for s in (meta.get("verified_shots") or meta.get("shot_list") or []) if isinstance(s, str)]
    space = pb.is_space_topic(query=query, topic=topic, channel=channel)

    queries: list[str] = []
    for q in [query] + list(alt_queries or [])[:2] + shots[:2]:
        q = re.sub(r"\s+", " ", str(q or "")).strip()[:70]
        if q and q.lower() not in {x.lower() for x in queries}:
            queries.append(q)
    queries = queries[:5]

    jobs = []
    for q in queries:
        jobs.append((pb._pexels_candidates, q, orientation, 10))
        if orientation == "portrait":
            jobs.append((pb._pexels_candidates, q, "landscape", 6))  # landscape crops well to 9:16 centre
        jobs.append((pb._pixabay_candidates, q, 8))
        if os.environ.get("COVERR_API_KEY", "").strip():
            jobs.append((_osrc_vid_search, "coverr", q, 4))
        if space:
            jobs.append((pb._nasa_candidates, q, 4, topic, channel))
    # Always probe free institutional web archives on primary/2nd query so non-stock subjects never starve
    for q in queries[:2]:
        jobs.append((_osrc_vid_search, "commons", q, 4))
        jobs.append((_osrc_vid_search, "dvids", q, 3))
        jobs.append((_osrc_vid_search, "archive", q, 3))
    if space:
        for q in queries[:2]:
            jobs.append((_svs_candidates, q, 3))
    with ThreadPoolExecutor(max_workers=5) as ex:
        results = list(ex.map(lambda j: _search(j[0], *j[1:]), jobs))

    ledger = pb._ledger_load()
    used = set(used_urls or ())
    seg_bad = _SEG_BAD_MEDIA.get(str(segment_index), set())
    seen, pool = set(), []
    for res in results:
        for c in res:
            from pipeline import open_sources as _osrc_u
            fp = pb._candidate_fingerprint(c)
            _auth = str(c.get("uploader_name") or c.get("author") or "").strip().lower()
            if _auth and f"author:{_auth}" in used:
                continue
            if (fp in seen or fp in ledger or fp in used or c.get("video_url") in used or _osrc_u.is_used(c, used)
                    or fp in seg_bad or c.get("video_url") in seg_bad or _osrc_u.is_used(c, seg_bad)):
                continue
            seen.add(fp)
            pool.append(c)
    if not pool:
        print(f"[Precision] Segment {segment_index}: no stock/archive video candidates for {queries[:2]}")
        return _hold(pb, segment_index, out_path, w, h, duration, channel, used_urls, query, narration, topic) if broad else None

    line = _stems(narration)
    qwords = _stems(" ".join(queries[:2]))
    must_st = _stems(" ".join(must))
    for c in pool:
        meta_words = _stems(f"{c.get('title', '')} {' '.join(c.get('tags') or [])}")
        s_hit = len(subject & meta_words)
        q_hit = len(qwords & meta_words)
        n_hit = len(line & meta_words)
        sc = 40 * min(s_hit, 2) + 12 * min(q_hit, 3) + 6 * min(n_hit, 3) + 15 * min(len(must_st & meta_words), 2)
        if _CGI_RE.search(f"{c.get('title', '')} {' '.join(c.get('tags') or [])}"):
            sc -= 80  # CGI/motion-graphics stock: deep inspection rejects it anyway, after ~60 s of vision calls
        try:
            d = float(c.get("duration") or 0)
            if d and d < max(4.0, duration * 0.8):
                sc -= 25  # too short to cover the beat without looping
        except Exception:
            pass
        if (c.get("width") or 0) and (c.get("height") or 0) and max(c["width"], c["height"]) < 1280:
            sc -= 20
        c["_tscore"] = sc
    pool.sort(key=lambda c: c["_tscore"], reverse=True)
    if not repair and subject and any(subject & _stems(f"{c.get('title', '')} {' '.join(c.get('tags') or [])}") for c in pool):
        # Keep top subject-literal hits + diverse high-scoring open/stock clips so semantic stock is never starved
        _sub_ok = [c for c in pool if c["_tscore"] >= 40]
        if len(_sub_ok) >= 4:
            pool = _sub_ok
    short = pool[:12]

    with ThreadPoolExecutor(max_workers=4) as ex:
        strips = list(ex.map(_strip, short))
    cands = [c for c, s in zip(short, strips) if s]
    thumbs = [s for s in strips if s]
    # V7.3 local CLIP pre-rank: Gemini (quota-limited) only sees the 6 most plausible clips; release right after
    if len(cands) > 6:
        try:
            from pipeline import clip_rank
            _q_hints = [narration[:200], query] + ([shows] if shows and not repair and not broad else [])
            if meta.get("subject"):
                _q_hints.append(meta["subject"])
            sim = clip_rank.similarity(thumbs, [h for h in _q_hints if h])
            if sim is not None:
                cs = sim.max(axis=1)
                order = sorted(range(len(cands)), key=lambda i: -(float(cs[i]) * 300 + cands[i]["_tscore"] * 0.3))
                cands = [cands[i] for i in order[:6]]
                thumbs = [thumbs[i] for i in order[:6]]
                print(f"[Precision] Segment {segment_index}: CLIP pre-rank kept 6/{len(order)} (top sim {float(cs.max()):.3f})")
        except Exception as _ce:
            print(f"[Precision] CLIP pre-rank skipped: {_ce}")
        finally:
            try:
                from pipeline import clip_rank
                clip_rank.release()
            except Exception:
                pass
    if not cands:
        return _hold(pb, segment_index, out_path, w, h, duration, channel, used_urls, query, narration, topic) if broad else None

    if format_type == "short":
        from pipeline.vision_match import _center_9_16
        thumbs = [_center_9_16(tb) for tb in thumbs]
    best_idx, ok, scores = vision_rank_broll_detailed(
        thumbs, narration, query, topic=topic, titles=[str(c.get("title") or "") for c in cands]
    )
    for c, s in zip(cands, scores or []):
        c["_vscore"] = int(s or 0)
    if ok and isinstance(best_idx, int) and 0 <= best_idx < len(cands) and cands[best_idx].get("_vscore", 0) < amin:
        cands[best_idx]["_vscore"] = amin
    ranked = sorted(cands, key=lambda c: (c.get("_vscore", 0), c["_tscore"]), reverse=True)
    print(f"[Precision] Segment {segment_index}: vision scores " +
          ", ".join(f"{c.get('source')}:{c.get('_vscore', 0)}" for c in ranked[:6]))

    for c in ranked[:4]:
        if c.get("_vscore", 0) < amin:
            break
        if _finalize(pb, c, segment_index, out_path, w, h, duration, channel, used_urls, "MATCH",
                     query, narration, topic):
            try:
                from pipeline import visual_dedup as _vd
                _is_dup, _dup_i, _dup_d = _vd.is_visual_duplicate(out_path, segment_index)
                if _is_dup:
                    print(f"[Precision] Segment {segment_index}: rejected visual duplicate of Seg {_dup_i + 1} (diff={_dup_d:.1f})")
                    try:
                        os.remove(out_path)
                    except OSError:
                        pass
                    continue
            except Exception:
                pass
            sb = _second_shot(pb, c, ranked, segment_index, w, h, duration, channel, used_urls, query, narration, topic, amin)
            for r in ranked:
                if r is not c and r is not sb and r.get("_vscore", 0) >= HOLD_MIN:
                    _RESERVE.append(r)
            print(f"[Precision] Segment {segment_index} done in {time.monotonic() - t0:.0f}s")
            return out_path
    for r in ranked:
        if HOLD_MIN <= r.get("_vscore", 0) < amin:
            _RESERVE.append(r)
    # Only fall straight to _hold during explicit broad reserve retry; otherwise return None so phase4_broll
    # can run full archival web video/photo search (Wikimedia, Openverse, iNaturalist, Pexels/Pixabay Photos).
    if broad:
        return _hold(pb, segment_index, out_path, w, h, duration, channel, used_urls, query, narration, topic)
    print(f"[Precision] Segment {segment_index}: stock/archive clips below bar ({amin}); deferring to open-web & photo search.")
    return None


def _second_shot(pb, winner, ranked, segment_index, w, h, duration, channel, used_urls, query, narration, topic, amin):
    """V7.5: a DIFFERENT real clip for the line's 2nd sub-shot, from runners-up the same vision call already
    scored >= the accept bar (no extra Gemini call). phase7 cuts A -> B instead of a zoom-in on the same frames."""
    if duration <= 3.6 or os.environ.get("PRECISION_SHOT_B", "1") != "1":
        return None
    b_out = f"output/broll_{segment_index}_b.mp4"
    used = set(used_urls or ())
    wfp = pb._candidate_fingerprint(winner)
    tries = 0
    for r in ranked[:4]:
        if tries >= int(os.environ.get("PRECISION_SHOT_B_TRIES", "1")):
            break
        if r is winner or r.get("_vscore", 0) < amin or pb._candidate_fingerprint(r) == wfp:
            continue
        from pipeline import open_sources as _osrc_u
        if r.get("video_url") in used or pb._candidate_fingerprint(r) in used or _osrc_u.is_used(r, used):
            continue
        tmp = f"output/temp_precision_{segment_index}_b.mp4"
        tries += 1
        try:
            if not pb._download_video_robust(r["video_url"], tmp, f"{segment_index}_b", candidate_info=r,
                                             query=query, narration=narration, topic=topic):
                continue
            pb._image_to_ken_burns_video(tmp, b_out, w, h, round(max(1.8, duration * 0.48) + 0.6, 2),
                                         niche=channel, caption="", start_offset=0.3)
        except Exception as e:
            print(f"[Precision] shot B failed seg {segment_index}: {e}")
            continue
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        if os.path.exists(b_out) and os.path.getsize(b_out) > 10_000:
            pb._mark_used_url(r["video_url"], used_urls)
            pb._mark_used_url(pb._candidate_fingerprint(r), used_urls)
            try:
                with open(f"output/broll_{segment_index}_b_credit.json", "w") as cf:
                    json.dump({"source": r.get("source", ""), "video_url": r.get("page_url") or r["video_url"],
                               "title": r.get("title", ""), "uploader_name": r.get("uploader_name") or r.get("source", ""),
                               "license": r.get("license", "")}, cf)
            except Exception:
                pass
            print(f"[Precision] Segment {segment_index}: shot B = {r.get('source')} '{r.get('title', '')[:40]}' vscore={r.get('_vscore')}")
            return r
    return None


def _hold(pb, segment_index, out_path, w, h, duration, channel, used_urls, query, narration, topic,
          fresh_reserve_only: bool = False):
    """Subject hold: best unused runner-up already verified as on-subject for this video."""
    used = set(used_urls or ())
    seg_bad = _SEG_BAD_MEDIA.get(str(segment_index), set())
    _RESERVE.sort(key=lambda c: c.get("_vscore", 0), reverse=True)
    while _RESERVE:
        c = _RESERVE.pop(0)
        from pipeline import open_sources as _osrc_u
        if (c.get("video_url") in used or pb._candidate_fingerprint(c) in used or _osrc_u.is_used(c, used)
                or c.get("video_url") in seg_bad or _osrc_u.is_used(c, seg_bad)):
            continue
        if _finalize(pb, c, segment_index, out_path, w, h, duration, channel, used_urls, "SUBJECT-HOLD",
                     query, narration, topic):
            try:
                from pipeline import visual_dedup as _vd
                _is_dup, _dup_i, _dup_d = _vd.is_visual_duplicate(out_path, segment_index)
                if _is_dup:
                    print(f"[Precision] Segment {segment_index}: hold rejected visual duplicate of Seg {_dup_i + 1} (diff={_dup_d:.1f})")
                    try:
                        os.remove(out_path)
                    except OSError:
                        pass
                    continue
            except Exception:
                pass
            return out_path
    if fresh_reserve_only:
        return None
    # V9.9 extreme case only: every fresh source failed -> allow a REPEAT window of footage already in this video
    # (user rule: repeats only after other tries fail). Same frame inspection as any cut.
    if os.environ.get("FOOTAGE_FIRST", "1") == "1" and "_" not in str(segment_index):
        try:
            from pipeline import yt_moments
            for _ in range(2):
                yp = yt_moments.spare_for_segment(segment_index, duration, out_path, w, h,
                                                  words=narration.split(" || ")[0], allow_repeat=True)
                if yp is None:
                    break
                if not yp or yt_moments.looks_duplicate(yp, segment_index):
                    continue
                ok, why = pb._deep_inspect_video_frames(yp, query=query, narration=narration.split(" || ")[0],
                                                       topic=topic, trusted=True)
                if ok:
                    pb._image_to_ken_burns_video(yp, out_path, w, h, _keep_len(yp, duration), niche=channel, caption="")
                    if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                        try:
                            from pipeline import visual_dedup as _vd
                            _is_dup, _dup_i, _dup_d = _vd.is_visual_duplicate(out_path, segment_index)
                            if _is_dup:
                                os.remove(out_path)
                                continue
                        except Exception:
                            pass
                        print(f"[Precision] Segment {segment_index}: EXTREME fallback, repeat window of footage already used")
                        return out_path
        except Exception as e:
            print(f"[Precision] repeat fallback failed: {e}")
    print(f"[Precision] Segment {segment_index}: no verified match; deferring to legacy engine.")
    return None
