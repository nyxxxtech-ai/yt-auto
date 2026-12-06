"""V7 YouTube CC moment retrieval — the specific footage stock libraries do not have.

Stock sites carry generic shots ("water splash"); the exact phenomenon a Short is about (a
Leidenfrost droplet skating on a pan, a mantis shrimp strike) usually exists only as a real
experiment / field recording on YouTube, often under CC BY. Pipeline:

  1. search YouTube with the Creative-Commons filter for the topic SUBJECT (yt-dlp, no API key)
  2. text-rank results: subject words in title, sane length, no lecture/podcast/game/CGI titles
  3. download the best 2-3 (through the WARP proxy; deno JS runtime), licence re-verified from
     the video's own metadata — anything not "Creative Commons" is discarded
  4. keyframes -> one numbered contact sheet per video
  5. ONE Gemini vision call maps every narration line to the best tile (+ where the subject sits
     horizontally, so the 9:16 crop keeps it in frame)
  6. cut only those seconds; credit uploader + link (CC BY) in the description

Plan is cached in output/yt_moments.json; per-segment calls just cut from it.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.parse

PLAN = "output/yt_moments.json"
_LOCK = threading.RLock()  # long-format B-roll runs 3 worker threads: one plan build, serialized served-set writes


def _save_plan(plan: dict) -> None:
    tmp = PLAN + ".tmp"
    with open(tmp, "w") as f:
        json.dump(plan, f)
    os.replace(tmp, PLAN)  # atomic: a concurrent reader never sees half a file


def _proxy_alive() -> bool:
    p = _proxy()
    m = re.match(r"\w+://([^:/]+):(\d+)", p)
    if not m:
        return True
    try:
        with socket.create_connection((m.group(1), int(m.group(2))), timeout=4):
            return True
    except OSError:
        return False

# V9.18 footage bank foundation: downloads, analysis copies and shot-index sidecars (.kf/.cuts) persist ACROSS runs
# (output/ is wiped every run, so every scout re-downloaded and re-analysed the same sources). LRU-capped.
CACHE = os.environ.get("FOOTAGE_CACHE_DIR") or (
    "/opt/yt-auto-fleet/footage_cache" if os.path.isdir("/opt/yt-auto-fleet") and os.access("/opt/yt-auto-fleet", os.W_OK)
    else "output/yt_src")


def prune_cache(max_gb: float | None = None) -> None:
    """Keep the persistent footage cache under FOOTAGE_CACHE_GB (default 3): drop least-recently-used sources whole."""
    if not CACHE.startswith("/") or not os.path.isdir(CACHE):
        return
    cap = float(max_gb if max_gb is not None else os.environ.get("FOOTAGE_CACHE_GB", "3")) * 1e9
    groups: dict = {}
    for f in os.listdir(CACHE):
        fp = os.path.join(CACHE, f)
        if not os.path.isfile(fp):
            continue
        stem = f.split(".")[0]
        st = os.stat(fp)
        g = groups.setdefault(stem, [0, 0.0, []])
        g[0] += st.st_size
        g[1] = max(g[1], st.st_atime, st.st_mtime)
        g[2].append(fp)
    total = sum(g[0] for g in groups.values())
    for stem, (sz, last, files) in sorted(groups.items(), key=lambda kv: kv[1][1]):
        if total <= cap:
            break
        for fp in files:
            try:
                os.remove(fp)
            except OSError:
                pass
        total -= sz
        print(f"[YTMoments] cache pruned {stem} ({sz / 1e6:.0f} MB)")
CC_FILTER = "EgIwAQ%253D%253D"
_STOCK = re.compile(r"\b(free (stock )?(footage|video)|stock (footage|video)|green ?screen|no copyright|copyright free|"
                    r"royalty free|background (video|loop)|screensaver|overlay)\b", re.I)
_BAN = re.compile(r"(?:\b(?:podcast|lecture|explained|explains|reaction|reacts|review|tutorial|lesson|class|"
                  r"interview|news|livestream|live stream|minecraft|roblox|fortnite|gta|game|gameplay|osu!?|let'?s play|"
                  r"playthrough|walkthrough|speedrun|boss fight|cutscene|skyrim|elden ring|dawnwalker|witcher|cyberpunk|"
                  r"valorant|league of legends|game mods?|modded|gamers?|gaming|streamers?|"
                  r"wwe|smackdown|wrestlemania|roman reigns|ufc|mma|"
                  r"audio article|wikipedia|text to speech|tts|slideshow|"
                  r"all sounds?|bird ?calls?|sound effects?|smartlav|lavalier|microphone|earbud|headphone|hoax|"
                  r"remaster(ed)?|sound ?stage|album|tracklist|acoustic (cover|version|session)|live session|"
                  r"animation|animated|3d|cgi|blender|render|cartoon|meme|asmr|music video|lyrics|"
                  r"trailer|full movie|movie scenes?|movie clip|film scene|hollywood|re-?enactment|recreation|reconstruction|simulation|vloggers?|vlog|unboxing|top 10|top ten|compilation|ai generated|original mix|remix|mix|"
                  r"official|song|music|beats?|lofi|meditation|consciousness|spiritual|healing|frequency|"
                  r"prophecy|conspiracy|motivation(al)?|sermon|astrology|horoscope|nightcore|"
                  r"book ?talk|book ?club|audio ?book|book ?review|encyclopedia|talk ?show|keynote|symposium|colloquium|"
                  r"top \d+|\d+ (strange|weird|amazing|bizarre)|finally (solved|explained)|you won'?t believe)\b|"
                  r"북토크|오디오북|도서리뷰|강연|강의|서평|책소개)", re.I)


def _proxy() -> str:
    p = os.environ.get("YT_PROXY") or os.environ.get("WARP_SOCKS_PROXY", "socks5h://127.0.0.1:40000")
    return p.replace("socks5h://", "socks5://")


def _block_file() -> str:
    base = os.path.dirname(os.path.abspath(os.environ.get("GEMINI_STATE_FILE", "gemini_state.json")))
    return os.environ.get("YT_STATE_FILE", os.path.join(base, "yt_block_state.json"))


def yt_blocked() -> bool:
    try:
        return time.time() < float(json.load(open(_block_file())).get("until", 0))
    except Exception:
        return False


def _write_state(st: dict) -> None:
    tmp = _block_file() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, _block_file())  # atomic: warp_guard.py reads the same file


def _note_bot_block(text: str) -> None:
    """YouTube 'confirm you're not a bot' = IP reputation block. Back off fleet-wide for 6 h so runs don't
    burn minutes on doomed downloads and the exit IP can recover (blocks usually lift within hours)."""
    if "not a bot" in (text or "") or "Sign in to confirm" in (text or ""):
        try:
            try:
                st = json.load(open(_block_file()))
            except Exception:
                st = {}
            st.update({"until": time.time() + float(os.environ.get("YT_BLOCK_BACKOFF_S", "21600")),
                       "noted": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            _write_state(st)
            print("[YTMoments] YouTube bot-check on this IP; rotation exhausted; YouTube tier paused 6 h (Commons/Archive continue).")
        except Exception:
            pass


def _reconnect_warp() -> bool:
    """Bring the SAME WARP registration back (no new identity, no rotation quota): disconnect/connect, then wait
    until the SOCKS port answers."""
    import shutil
    if not shutil.which("warp-cli"):
        return False
    try:
        for args in (["disconnect"], ["connect"]):
            subprocess.run(["warp-cli", "--accept-tos"] + args, capture_output=True, timeout=30)
        for _ in range(10):
            time.sleep(3)
            if _proxy_alive():
                print("[YTMoments] WARP proxy reconnected")
                return True
    except Exception as e:
        print(f"[YTMoments] WARP reconnect failed: {e}")
    return False


def _rotate_warp() -> bool:
    """V7.4: YouTube flags an exit IP, not a client. A NEW Cloudflare WARP registration gets a new exit IPv6
    and clears the bot wall (verified 2026-11-30). Max YT_MAX_ROTATIONS per UTC day; state in the block file."""
    import shutil
    if not shutil.which("warp-cli"):
        return False
    st = {}
    try:
        st = json.load(open(_block_file()))
    except Exception:
        pass
    day = time.strftime("%Y-%m-%d", time.gmtime())
    rot = st.get("rotations", {}) if isinstance(st.get("rotations"), dict) else {}
    if int(rot.get(day, 0)) >= int(os.environ.get("YT_MAX_ROTATIONS", "3")):
        return False
    w = ["warp-cli", "--accept-tos"]
    try:
        for args in (["disconnect"], ["registration", "delete"]):
            subprocess.run(w + args, capture_output=True, timeout=60)
        for k in range(4):  # Cloudflare may rate-limit new registrations: back off instead of staying proxy-less
            r_new = subprocess.run(w + ["registration", "new"], capture_output=True, text=True, timeout=60)
            if r_new.returncode == 0:
                break
            time.sleep(10 * (k + 1))
        for args in (["mode", "proxy"], ["proxy", "port", "40000"], ["connect"]):
            subprocess.run(w + args, capture_output=True, timeout=60)
        ok = False
        for _ in range(15):
            time.sleep(3)
            r = subprocess.run(["curl", "-s", "-m", "8", "-o", "/dev/null", "-w", "%{http_code}", "-x",
                                "socks5h://127.0.0.1:40000", "https://www.youtube.com/generate_204"],
                               capture_output=True, text=True, timeout=15)
            if r.stdout.strip() == "204":
                ok = True
                break
        rot[day] = int(rot.get(day, 0)) + 1
        st["rotations"] = {day: rot[day]}
        _write_state(st)
        print(f"[YTMoments] WARP identity rotated ({rot[day]} today) -> {'ok' if ok else 'proxy not up'}")
        return ok
    except Exception as e:
        print(f"[YTMoments] WARP rotation failed: {e}")
        return False


def _ytdlp() -> list[str]:
    from pipeline.phase4_broll import _get_ytdlp_bin
    return _get_ytdlp_bin()


def _stems(s: str) -> set[str]:
    from pipeline.precision_broll import _stems as st
    return st(s)


def _search(q: str, n: int = 12) -> list[dict]:
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}&sp={CC_FILTER}"
    try:
        out = subprocess.run(_ytdlp() + ["--proxy", _proxy(), "--flat-playlist", "--playlist-end", str(n), "--print",
                                         "%(id)s\t%(duration)s\t%(channel)s\t%(title)s", url],
                             capture_output=True, text=True, timeout=90).stdout
    except Exception as e:
        print(f"[YTMoments] search failed '{q}': {e}")
        return []
    res = []
    for line in out.splitlines():
        p = line.split("\t")
        if len(p) == 4 and re.fullmatch(r"[\w-]{11}", p[0]):
            try:
                dur = float(p[1])
            except ValueError:
                dur = 0.0
            res.append({"id": p[0], "duration": dur, "channel": p[2], "title": p[3]})
    return res


def thumb_probe(cands: list[dict], positives: list[str], confusers: list[str] | None = None) -> None:
    """V10.1 zero-API visual pre-screen BEFORE any YouTube download. i.ytimg.com serves 3 auto frames per video
    (hq1/hq2/hq3, 480x360, ~10 KB, reachable without the proxy) + maxresdefault (404 for 25/26 of our sub-720p
    rejects, 3/40 HD false negatives -> soft signal only). Validated on 148 gated sources: thumb on-frac vs full
    keyframe scan r=0.77. Sets c['_vis'] (share of frames that look like the subject, not junk), c['_vmargin'],
    c['_hd'] (True/False/None). Never raises."""
    import concurrent.futures as cf
    import requests as _rq

    def _get(u):
        for prox in (None, {"http": _proxy(), "https": _proxy()}):
            try:
                r = _rq.get(u, timeout=8, proxies=prox)
                return r.status_code, (r.content if r.status_code == 200 else b"")
            except Exception:
                continue
        return 0, b""
    def _head(u):  # status only (maxresdefault is 30-100 KB)
        for prox in (None, {"http": _proxy(), "https": _proxy()}):
            try:
                return _rq.head(u, timeout=8, proxies=prox).status_code, b""
            except Exception:
                continue
        return 0, b""
    jobs = [(c["id"], n) for c in cands for n in ("hq1", "hq2", "hq3", "maxresdefault")]
    try:
        with cf.ThreadPoolExecutor(6) as ex:
            got = dict(zip(jobs, ex.map(lambda j: (_head if j[1] == "maxresdefault" else _get)(
                f"https://i.ytimg.com/vi/{j[0]}/{j[1]}.jpg"), jobs)))
    except Exception as e:
        print(f"[YTMoments] thumbnail probe skipped: {e}")
        return
    for c in cands:
        st = got.get((c["id"], "maxresdefault"), (0, b""))[0]
        c["_hd"] = True if st == 200 else (False if st == 404 else None)
        c["_vis"], c["_vmargin"] = None, 0.0
    # ONE batched CLIP pass (texts embedded once, not per candidate), then the model is released: it must not stay
    # resident through the yt-dlp/deno downloads that follow (650 MB run cap; rc=137 kills in the history)
    owner, ims = [], []
    for k, c in enumerate(cands):
        for n in ("hq1", "hq2", "hq3"):
            b = got.get((c["id"], n), (0, b""))[1]
            if len(b) > 1500:
                owner.append(k)
                ims.append(b)
    if not ims:
        return
    try:
        import numpy as _np
        from pipeline import clip_rank
        from pipeline.open_sources import JUNK
        from pipeline.footage_first import _NEG_TEXTS
        neg = list(dict.fromkeys(list(confusers or []) + list(_NEG_TEXTS) + list(JUNK)))
        iv, tv = clip_rank.embed_images(ims), clip_rank.embed_texts(list(positives) + neg)
        if iv is None or tv is None:
            return
        S = iv @ tv.T
        mg = S[:, :len(positives)].max(axis=1) - S[:, len(positives):].max(axis=1)
        own = _np.array(owner)
        for k, c in enumerate(cands):
            m_ = mg[own == k]
            if len(m_):
                c["_vis"], c["_vmargin"] = float((m_ > 0).mean()), float(m_.mean())
    except Exception as e:
        print(f"[YTMoments] thumbnail CLIP skipped: {e}")
    finally:
        try:
            from pipeline import clip_rank
            clip_rank.release()
        except Exception:
            pass


def _download_analysis(vid: str, _retry: bool = True) -> dict | None:
    """V9.6 lazy hi-res: <=480p copy for ANALYSIS only (keyframes, CLIP, scene scans, filmstrips ~4-5x cheaper to
    decode on 1/8 OCPU; 5-10x fewer bytes through WARP). Same video timeline as the hi-res rendition, so every
    timestamp found here is valid there. meta['lazy']=True -> fetch_hires() before any frame is judged for quality
    or cut. Refuses videos whose best rendition is < 720p (same rule as _download). Full cache wins."""
    os.makedirs(CACHE, exist_ok=True)
    full_meta = os.path.join(CACHE, f"{vid}.json")
    if os.path.exists(os.path.join(CACHE, f"{vid}.mp4")) and os.path.exists(full_meta):
        return json.load(open(full_meta))
    out, meta_f = os.path.join(CACHE, f"{vid}.ana.mp4"), os.path.join(CACHE, f"{vid}.ana.json")
    if os.path.exists(out) and os.path.exists(meta_f):
        return json.load(open(meta_f))
    cmd = _ytdlp() + [
        "--proxy", _proxy(), "--no-playlist", "--no-warnings", "--sleep-requests", "1.5",
        "--match-filter", "license*='Creative Commons'",
        # V9.49: the size cap lives IN the format choice. With "--max-filesize" alone yt-dlp silently skipped the
        # whole download whenever its preferred rendition was larger (long / 60 fps videos lost every shot)
        "-S", "res:480,vcodec:h264,ext:mp4",
        "-f", "bv*[height<=480][protocol^=http][filesize<60M]/bv*[height<=360][protocol^=http][filesize<60M]/"
              "bv*[height<=480][protocol^=http][filesize_approx<60M]/bv*[height<=360]/b[height<=480]",
        "--max-filesize", "60M", "-o", out,
        "--print", "after_move:%(license)s\t%(uploader)s\t%(channel_url)s\t%(duration)s\t%(formats.:.height)j\t%(title)s",
        "--print-to-file", "after_move:%(heatmap)j", os.path.join(CACHE, f"{vid}.heat.json"),
        f"https://www.youtube.com/watch?v={vid}",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=150)
    except Exception as e:
        print(f"[YTMoments] analysis download timeout {vid}: {e}")
        return None
    _out = r.stderr + r.stdout
    if "not a bot" in _out or "Sign in to confirm" in _out:
        if _retry and _rotate_warp():
            return _download_analysis(vid, _retry=False)
        _note_bot_block(_out)
        return None
    line = next((l for l in r.stdout.splitlines() if "\t" in l), "")
    p = line.split("\t")
    try:
        heights = [int(h) for h in json.loads(p[4]) if h] if len(p) >= 6 else []
    except Exception:
        heights = []
    best_h = max(heights or [0])
    if len(p) < 6 or "creative commons" not in p[0].lower() or not os.path.exists(out) or best_h < 720:
        why = f"best rendition {best_h}p < 720p" if len(p) >= 6 and best_h < 720 else (r.stderr or r.stdout)[-160:].strip()
        print(f"[YTMoments] {vid} skipped (licence/format): {why}")
        try:
            os.remove(out)
        except OSError:
            pass
        return None
    try:
        pj = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                 "stream=width,height:format=duration", "-of", "json", out], timeout=30))
        st = (pj.get("streams") or [{}])[0]
        aw, ah = int(st.get("width") or 0), int(st.get("height") or 0)
        dur = float((pj.get("format") or {}).get("duration") or p[3] or 0)
    except Exception:
        return None
    if not aw or not ah or dur < 5:
        return None
    hh = min(best_h, 1080)
    meta = {"id": vid, "license": p[0], "uploader": p[1], "channel_url": p[2], "duration": dur, "title": p[5],
            "path": out, "lazy": True, "ana_w": aw, "ana_h": ah,
            # expected hi-res geometry (storyboard sharpness hint + framing decisions are re-read after fetch)
            "width": int(round(aw * hh / ah / 2) * 2), "height": hh}
    json.dump(meta, open(meta_f, "w"))
    print(f"[YTMoments] got {vid} for analysis {aw}x{ah} (hi-res {meta['width']}x{hh} on demand) {dur:.0f}s "
          f"'{meta['title'][:50]}' [{meta['license'][:30]}]")
    return meta


def fetch_hires(m: dict, span: tuple[float, float] | None = None) -> bool:
    """Swap a lazy analysis meta to the full-quality file in place (uses targeted section download for long YouTube sources). False -> unusable."""
    if not m.get("lazy"):
        return True
    if m.get("hires_url"):  # V9.31 direct open-licence file (Wikimedia transcode)
        from pipeline import open_sources as osrc
        out = m.get("hires_out") or (m["path"].replace(".ana.webm", ".webm"))
        if not osrc.stream_download(m["hires_url"], out):
            return False
        try:
            pj = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                     "stream=width,height:format=duration", "-of", "json", out], timeout=60))
            st = (pj.get("streams") or [{}])[0]
            dur = float((pj.get("format") or {}).get("duration") or 0)
        except Exception:
            return False
        if abs(dur - float(m.get("duration") or 0)) > 2.0 or int(st.get("height") or 0) < 480:
            return False
        m.update({"path": out, "width": int(st.get("width") or 0), "height": int(st.get("height") or 0),
                  "duration": dur, "lazy": False})
        return True
    orig_dur = float(m.get("duration") or 0)
    if span and orig_dur > 75.0 and (span[1] - span[0]) <= 36.0:
        try:
            from pipeline import open_sources as osrc
            s0 = max(0.0, float(span[0]) - 1.5)
            s1 = min(orig_dur, float(span[1]) + 1.5)
            os.makedirs(CACHE, exist_ok=True)
            sec_out = os.path.join(CACHE, f"{m['id']}_sec_{int(s0)}_{int(s1)}.mp4")
            if not (os.path.exists(sec_out) and os.path.getsize(sec_out) > 10_000):
                osrc.yt_download_section(m["id"], s0, s1, _ytdlp(), _proxy(), sec_out)
            if os.path.exists(sec_out) and os.path.getsize(sec_out) > 10_000:
                pj = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                         "stream=width,height:format=duration", "-of", "json", sec_out], timeout=30))
                st = (pj.get("streams") or [{}])[0]
                sdur = float((pj.get("format") or {}).get("duration") or 0)
                if sdur >= 2.0 and int(st.get("height") or 0) >= 480:
                    m.update({"path": sec_out, "width": int(st.get("width") or 0), "height": int(st.get("height") or 0),
                              "duration": sdur, "lazy": False, "_section_offset": s0})
                    print(f"[YTMoments] section hi-res fetched {m['id']} [{s0:.1f}-{s1:.1f}s] -> {m['width']}x{m['height']} ({sdur:.1f}s)")
                    return True
        except Exception as _se:
            print(f"[YTMoments] section hi-res fallback {m.get('id')}: {_se}")
    hm = _download(m["id"])
    if not hm and _LAST_DL.get("transient", True):
        if not _proxy_alive():
            _reconnect_warp()
        time.sleep(2)
        print(f"[YTMoments] {m['id']} hi-res retry")
        hm = _download(m["id"])
    if not hm:
        return False
    if abs(float(hm.get("duration") or 0) - float(m.get("duration") or 0)) > 2.0:
        print(f"[YTMoments] {m['id']} hi-res duration {hm.get('duration')} != analysis {m.get('duration')}: not used")
        return False
    m.update({k: hm[k] for k in ("path", "width", "height", "duration", "license", "uploader", "channel_url", "title")
              if k in hm})
    m["lazy"] = False
    return True


_LAST_DL: dict = {}  # V10.4: was the last _download failure transient (network) or final (size / licence / format)?


def _download(vid: str, _retry: bool = True) -> dict | None:
    os.makedirs(CACHE, exist_ok=True)
    out = os.path.join(CACHE, f"{vid}.mp4")
    meta_f = os.path.join(CACHE, f"{vid}.json")
    if os.path.exists(out) and os.path.exists(meta_f):
        return json.load(open(meta_f))
    cmd = _ytdlp() + [
        "--proxy", _proxy(), "--no-playlist", "--no-warnings", "--sleep-requests", "1.5",
        "--match-filter", "license*='Creative Commons'",
        # V9.49: 1080p up to 300 MB first, else the best 720p under 150 MB (was: preferred 1080p60 at 240 MB >
        # --max-filesize 150M -> silent skip -> "hi-res fetch failed ... its tiles are dropped" -> topic rejected)
        "-S", "vcodec:h264,res:1080,ext:mp4",
        "-f", "bv*[height>=1080][protocol^=http][filesize<300M]/bv*[height>=720][protocol^=http][filesize<150M]/"
              "bv*[height>=720][protocol^=http][filesize_approx<150M]/b[height>=720][protocol^=http][filesize<150M]",
        "--max-filesize", "300M", "-o", out, "--no-quiet", "--no-progress",
        "--print", "after_move:%(license)s\t%(uploader)s\t%(channel_url)s\t%(width)s\t%(height)s\t%(duration)s\t%(title)s",
        "--print-to-file", "after_move:%(heatmap)j", os.path.join(CACHE, f"{vid}.heat.json"),
        f"https://www.youtube.com/watch?v={vid}",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    except Exception as e:
        print(f"[YTMoments] download timeout {vid}: {e}")
        return None
    _out = r.stderr + r.stdout
    if "not a bot" in _out or "Sign in to confirm" in _out:
        if _retry and _rotate_warp():
            return _download(vid, _retry=False)   # same video, fresh exit IP
        _note_bot_block(_out)                     # rotation exhausted/failed -> back off
        return None
    line = next((l for l in r.stdout.splitlines() if "\t" in l), "")
    p = line.split("\t")
    if len(p) < 7 or "creative commons" not in p[0].lower() or not os.path.exists(out):
        _why = [l for l in (r.stderr + "\n" + r.stdout).splitlines()
                if re.search(r"ERROR|larger than|does not pass filter|not available|Aborting|HTTP Error|refused|timed? ?out",
                             l, re.I)]
        _LAST_DL["transient"] = not re.search(r"larger than|does not pass filter|not available|Private video|removed|"
                                              r"copyright|members-only|age", " ".join(_why), re.I)
        print(f"[YTMoments] {vid} skipped (licence/format): rc={r.returncode} "
              f"{(' | '.join(_why[-2:]) or (r.stderr or r.stdout)[-160:]).strip()[:240]}")
        try:
            os.remove(out)
        except OSError:
            pass
        return None
    def _num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return 0.0
    meta = {"id": vid, "license": p[0], "uploader": p[1], "channel_url": p[2],
            "width": int(_num(p[3])), "height": int(_num(p[4])),
            "duration": _num(p[5]), "title": p[6], "path": out}
    if not meta["width"] or not meta["height"] or meta["duration"] < 5:
        try:
            pr = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                          "stream=width,height:format=duration", "-of", "json", out], timeout=30)
            pj = json.loads(pr)
            st = (pj.get("streams") or [{}])[0]
            meta["width"], meta["height"] = int(st.get("width") or 0), int(st.get("height") or 0)
            meta["duration"] = _num((pj.get("format") or {}).get("duration"))
        except Exception:
            pass
    if not meta["width"] or meta["duration"] < 5:
        return None
    json.dump(meta, open(meta_f, "w"))
    print(f"[YTMoments] got {vid} {meta['width']}x{meta['height']} {meta['duration']:.0f}s '{meta['title'][:50]}' [{meta['license'][:30]}]")
    return meta


_OK_LIC = re.compile(r"^(cc0|public domain|pd|cc[- ]by[- ]?\d(\.\d)?|cc by \d(\.\d)?|cc-by-\d(\.\d)?)$", re.I)


def _commons_videos(q: str, n: int = 6) -> list[dict]:
    """Wikimedia Commons videos under CC0 / PD / CC BY only (no share-alike, no NC)."""
    import requests
    from html import unescape
    try:
        r = requests.get("https://commons.wikimedia.org/w/api.php", params={
            "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
            "gsrsearch": f"filetype:video {q}", "gsrlimit": n * 2, "prop": "imageinfo",
            "iiprop": "url|size|extmetadata", "iiextmetadatafilter": "LicenseShortName|Artist"},
            headers={"User-Agent": "yt-auto-research/1.0 (educational documentary pipeline)"}, timeout=20)
        out = []
        for pg in (r.json().get("query", {}).get("pages", {}) or {}).values():
            ii = (pg.get("imageinfo") or [{}])[0]
            em = ii.get("extmetadata") or {}
            lic = str((em.get("LicenseShortName") or {}).get("value", "")).strip()
            if not _OK_LIC.match(lic) or "sa" in lic.lower().split():
                continue
            if int(ii.get("height") or 0) < 480 or float(ii.get("duration") or 0) < 8 or int(ii.get("size") or 0) > 150e6:
                continue
            artist = re.sub(r"<[^>]+>", "", unescape(str((em.get("Artist") or {}).get("value", "")))).strip()[:60]
            out.append({"id": "wm_" + str(pg.get("pageid")), "title": str(pg.get("title", "")).replace("File:", ""),
                        "url": ii.get("url"), "page_url": ii.get("descriptionurl"), "license": lic,
                        "uploader": artist or "Wikimedia Commons", "duration": float(ii.get("duration") or 0),
                        "width": int(ii.get("width") or 0), "height": int(ii.get("height") or 0), "source": "Wikimedia Commons"})
        return out[:n]
    except Exception as e:
        print(f"[YTMoments] Commons search failed '{q}': {e}")
        return []


_ARCHIVE_DEAD_UNTIL = 0.0


def _archive_videos(q: str, n: int = 4) -> list[dict]:
    """Internet Archive films that are public domain / CC0 / CC BY (licenceurl checked)."""
    global _ARCHIVE_DEAD_UNTIL
    if time.time() < _ARCHIVE_DEAD_UNTIL:
        return []
    import requests
    try:
        r = requests.get("https://archive.org/advancedsearch.php", params={
            "q": f'({q}) AND mediatype:movies AND (licenseurl:*publicdomain* OR licenseurl:*licenses/by/*) '
                 f'AND collection:(prelinger OR fedflix OR nasa OR usgovernmentdocuments)',  # curated: uploader PD labels lie
            "fl[]": ["identifier", "title", "licenseurl", "creator"], "rows": n * 2, "output": "json"}, timeout=(7, 15))
        out = []
        for d in r.json().get("response", {}).get("docs", [])[: n * 2]:
            lic = str(d.get("licenseurl") or "")
            if "-sa" in lic or "-nc" in lic or "-nd" in lic:
                continue
            ident = d.get("identifier")
            try:
                md = requests.get(f"https://archive.org/metadata/{ident}", timeout=(7, 12)).json()
            except Exception:
                continue
            best = None
            for f in md.get("files", []):
                try:
                    nm = str(f.get("name", ""))
                    sz = int(f.get("size") or 0)
                    ln_raw = str(f.get("length") or "0")
                    if ":" in ln_raw:
                        ln_s = 0.0
                        for part in ln_raw.split(":"):
                            ln_s = ln_s * 60 + float(part)
                    else:
                        ln_s = float(ln_raw)
                except (TypeError, ValueError):
                    continue
                if nm.lower().endswith(".mp4") and 2e6 < sz < 150e6 and (best is None or sz > best[1]):
                    best = (nm, sz, ln_s)
            if not best:
                continue
            import urllib.parse as _up
            out.append({"id": "ia_" + ident, "title": str(d.get("title") or ident), "page_url": f"https://archive.org/details/{ident}",
                        "url": f"https://archive.org/download/{ident}/{_up.quote(best[0])}", "license": lic or "Public domain",
                        "uploader": str(d.get("creator") or "Internet Archive")[:60] if not isinstance(d.get("creator"), list) else str(d["creator"][0])[:60],
                        "duration": best[2], "width": 0, "height": 0, "source": "Internet Archive"})
            if len(out) >= n:
                break
        return out
    except Exception as e:
        if isinstance(e, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
            _ARCHIVE_DEAD_UNTIL = time.time() + 1800.0
        print(f"[YTMoments] Archive search failed '{q}': {e}")
        return []


def _download_direct(c: dict) -> dict | None:
    """Open-licence file -> disk (Wikimedia-compliant UA, 429 back-off, byte/time caps) -> probe."""
    from pipeline import open_sources as osrc
    os.makedirs(CACHE, exist_ok=True)
    out = os.path.join(CACHE, re.sub(r"[^\w.-]", "_", c["id"]) + (".webm" if re.search(r"\.webm($|\?)", c["url"]) else ".mp4"))
    # V9.31 lazy hi-res for direct files: analyse the small transcode, fetch the full one only if a shot is picked
    if c.get("url_ana") and os.environ.get("FOOTAGE_LAZY_HIRES", "1") == "1" and \
            not (os.path.exists(out) and os.path.getsize(out) > 100_000):
        ana = os.path.join(CACHE, re.sub(r"[^\w.-]", "_", c["id"]) + ".ana.webm")
        if (os.path.exists(ana) and os.path.getsize(ana) > 50_000) or osrc.stream_download(c["url_ana"], ana):
            try:
                pj = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                                         "-show_entries", "stream=width,height:format=duration",
                                                         "-of", "json", ana], timeout=60))
                st = (pj.get("streams") or [{}])[0]
                dur = float((pj.get("format") or {}).get("duration") or 0)
                if dur >= 6 and int(st.get("height") or 0) >= 240:
                    meta = {**c, "path": ana, "lazy": True, "hires_url": c["url"], "hires_out": out,
                            "width": int(c.get("width") or 0) or int(st.get("width") or 0),
                            "height": int(c.get("height") or 0) or int(st.get("height") or 0),
                            "duration": dur, "channel_url": c.get("page_url", "")}
                    meta.pop("preview_frames", None)
                    print(f"[YTMoments] got {c.get('source')} for analysis {st.get('width')}x{st.get('height')} "
                          f"(hi-res {meta['width']}x{meta['height']} on demand) {dur:.0f}s '{str(c.get('title', ''))[:50]}'")
                    return meta
            except Exception:
                pass
    if not (os.path.exists(out) and os.path.getsize(out) > 100_000) and not osrc.stream_download(c["url"], out):
        return None
    try:
        pj = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                 "stream=width,height:format=duration", "-of", "json", out], timeout=60))
    except Exception:
        return None
    st = (pj.get("streams") or [{}])[0]
    meta = {**c, "path": out, "width": int(st.get("width") or 0), "height": int(st.get("height") or 0),
            "duration": float((pj.get("format") or {}).get("duration") or 0), "channel_url": c.get("page_url", "")}
    meta.pop("preview_frames", None)
    if meta["height"] < 480 or meta["duration"] < 6:
        return None
    print(f"[YTMoments] got {c.get('source')} {meta['width']}x{meta['height']} {meta['duration']:.0f}s '{str(meta.get('title', ''))[:50]}' [{str(c.get('license', ''))[:30]}]")
    return meta


def _keyframes(path: str, duration: float, max_n: int = 20) -> list[tuple[float, bytes]]:
    """Decode keyframes only (cheap on 1/8 OCPU) and keep max_n spread across the body."""
    from PIL import Image
    tmpd = path + "_kf"
    os.makedirs(tmpd, exist_ok=True)
    try:
        r = subprocess.run(["ffmpeg", "-v", "info", "-threads", "2", "-skip_frame", "nokey", "-i", path,
                            "-vf", "scale=320:-2,showinfo", "-fps_mode", "vfr", "-q:v", "4",
                            os.path.join(tmpd, "k_%04d.jpg")], capture_output=True, text=True, timeout=180)
    except Exception:
        subprocess.run(["rm", "-rf", tmpd])
        return []
    times = [float(m) for m in re.findall(r"pts_time:(-?[\d.]+)", r.stderr)]
    files = sorted(f for f in os.listdir(tmpd) if f.endswith(".jpg"))
    pairs = [(t, os.path.join(tmpd, f)) for t, f in zip(times, files)]
    lo, hi = duration * 0.03, duration * 0.95
    pairs = [p for p in pairs if lo <= p[0] <= hi] or pairs
    if len(pairs) > max_n:
        step = len(pairs) / max_n
        pairs = [pairs[int(i * step)] for i in range(max_n)]
    out = []
    for t, f in pairs:
        im = Image.open(f).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        out.append((t, buf.getvalue()))
    subprocess.run(["rm", "-rf", tmpd])
    return out


def _heat(vid: str) -> list[tuple[float, float, float]]:
    """YouTube 'most replayed' segments [(start, end, value 0..1)]; [] when the video has none."""
    try:
        h = json.load(open(os.path.join(CACHE, f"{vid}.heat.json")))
        return [(float(x["start_time"]), float(x["end_time"]), float(x["value"])) for x in (h or [])]
    except Exception:
        return []


def _clip_select(kfs: list[tuple[float, bytes]], texts: list[str], keep: int = 20,
                 heat: list | None = None) -> list[tuple[float, bytes]]:
    """V7.3: local MobileCLIP picks WHICH keyframes reach the (quota-limited) Gemini contact sheet:
    best match to any narration line / the subject, >=2 s apart, then back in time order."""
    if len(kfs) <= keep:
        return kfs
    try:
        from pipeline import clip_rank
        sim = clip_rank.similarity([b for _, b in kfs], texts)
    except Exception:
        sim = None
    if sim is None:  # no CLIP: uniform sampling as before
        step = len(kfs) / keep
        return [kfs[int(i * step)] for i in range(keep)]
    score = sim.max(axis=1).astype(float)
    if heat:  # most-replayed moments are usually the spectacular shot: small, bounded bonus
        for i, (t, _) in enumerate(kfs):
            v = max((hv for hs, he, hv in heat if hs - 1 <= t <= he + 1), default=0.0)
            score[i] += 0.03 * v
    order = sorted(range(len(kfs)), key=lambda i: -float(score[i]))
    chosen = []
    for i in order:
        if all(abs(kfs[i][0] - kfs[j][0]) >= 2.0 for j in chosen):
            chosen.append(i)
        if len(chosen) >= keep:
            break
    print(f"[YTMoments] CLIP kept {len(chosen)}/{len(kfs)} keyframes (best sim {float(score.max()):.3f})")
    return [kfs[i] for i in sorted(chosen, key=lambda i: kfs[i][0])]


def _sheet(tiles: list[tuple[str, bytes]]) -> bytes:
    from PIL import Image, ImageDraw
    ims = [Image.open(io.BytesIO(b)).convert("RGB") for _, b in tiles]
    tw = 320
    th = max(int(im.height * tw / im.width) for im in ims)
    cols = 5
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, rows * (th + 4)), (0, 0, 0))
    d = ImageDraw.Draw(sheet)
    for i, ((label, _), im) in enumerate(zip(tiles, ims)):
        im = im.resize((tw, int(im.height * tw / im.width)))
        x, y = (i % cols) * tw, (i // cols) * (th + 4)
        sheet.paste(im, (x, y))
        d.rectangle([x, y, x + 64, y + 22], fill=(0, 0, 0))
        d.text((x + 4, y + 4), label, fill=(255, 255, 0))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=82)
    return buf.getvalue()


def _vision_map(sheets: list[bytes], segments: list[dict], topic: str, subject: str) -> list[dict]:
    from pipeline.config import GEMINI_API_BASE, GEMINI_FLASH
    from pipeline.gemini import _post_with_rotation
    seg_lines = "\n".join(f"{i}: \"{s.get('narration', '')}\"" for i, s in enumerate(segments))
    prompt = (
        f"VIDEO TOPIC: {topic}\nSUBJECT: {subject}\n\nNARRATION LINES (index: text):\n{seg_lines}\n\n"
        "The images are contact sheets of keyframes from real Creative-Commons YouTube videos. Each tile has a "
        "yellow label like V2-07 (video 2, tile 7).\n"
        "For EACH narration line choose the single tile whose footage would make the best B-roll for that exact "
        "line: it must LITERALLY show the subject / action the line describes, filmed for real.\n"
        "REJECT (never choose): a person talking to camera, presenters, faces as the main content, title cards, "
        "on-screen text/subtitles/logos/watermarks covering the frame, screen recordings, slides, diagrams, "
        "CGI/animation, black or blurry frames, intros/outros.\n"
        "Prefer different tiles for different lines (variety), close-ups of the subject, clear action.\n"
        "score = how well that tile matches the line (0-100). If no tile fits a line, give score 0.\n"
        "subject_x / subject_y = centre of the main subject in the tile, 0.0 (left/top) .. 1.0 (right/bottom).\n"
        'Return JSON: {"lines":[{"line":0,"tile":"V1-03","score":88,"subject_x":0.45,"subject_y":0.6,"why":"..."}]}'
    )
    parts = [{"text": prompt}] + [{"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(s).decode()}}
                                  for s in sheets]
    payload = {"contents": [{"parts": parts}],
               "generationConfig": {"temperature": 0.1, "maxOutputTokens": 8192, "responseMimeType": "application/json",
                                    "thinkingConfig": {"thinkingBudget": 512}}}
    from pipeline.gemini import VISION_MODELS
    from pipeline.gemini import rotate_models as _rmv
    for model in [m for m in _rmv([GEMINI_FLASH]) if m in VISION_MODELS or m == GEMINI_FLASH]:  # V9.44 health-ordered
        try:
            resp = _post_with_rotation(f"{GEMINI_API_BASE}/models/{model}:generateContent?key={{key}}", payload, timeout=90)
            if resp is not None and resp.status_code == 200:
                parts_out = resp.json()["candidates"][0]["content"].get("parts", [])
                txt = "".join(p.get("text", "") for p in parts_out if not p.get("thought"))
                i0 = txt.find("{")
                if i0 < 0:
                    print(f"[YTMoments] vision map {model}: no JSON in reply ({txt[:120]!r})")
                    continue
                obj, _ = json.JSONDecoder().raw_decode(txt[i0:])  # tolerate trailing text/objects
                return obj.get("lines", []) if isinstance(obj, dict) else []
        except Exception as e:
            print(f"[YTMoments] vision map {model} failed: {e}")
    return []


def build_plan() -> dict:
    with _LOCK:
        if os.path.exists(PLAN):
            try:
                return json.load(open(PLAN))
            except Exception:
                pass
        try:
            plan = _build_plan_inner()
        except Exception as e:
            print(f"[YTMoments] plan build failed ({e}); using stock for this video.")
            plan = {"lines": {}, "videos": {}}
        try:
            os.makedirs("output", exist_ok=True)
            _save_plan(plan)  # always cache (even empty) so we never rebuild per segment
        except Exception:
            pass
        return plan


def _build_plan_inner() -> dict:
    plan = {"lines": {}, "videos": {}}
    if os.environ.get("YT_MOMENTS", "1") != "1":
        return plan
    _yt_proxy_ok = _proxy_alive()
    if not _yt_proxy_ok:
        print("[YTMoments] WARP proxy down; YouTube tier off, Commons/Archive still searched.")
    t0 = time.monotonic()
    try:
        script = json.load(open("output/script.json"))
        meta = json.load(open("output/topic.json")) if os.path.exists("output/topic.json") else {}
    except Exception:
        return plan
    segments = script.get("segments", [])
    subject = str(meta.get("subject") or "").strip()
    topic = str(meta.get("topic") or script.get("title") or "")
    if not subject or not segments:
        return plan
    head = re.split(r"[:\-–—(]", re.sub(r"^(the|how|why|what)\s+", "", topic.strip(), flags=re.I))[0]
    hw = re.sub(r"[^\w\s']", " ", head).split()
    caps = []
    for wd in hw:  # leading run of Capitalised words = the named phenomenon ("Leidenfrost Effect")
        if wd[:1].isupper() and len(caps) < 3:
            caps.append(wd)
        else:
            break
    # only a real Capitalised name counts as the "named phenomenon"; never generic opening words
    head = " ".join(caps) if caps and len(" ".join(caps)) >= 5 else ""
    _FILLER = {"bizarre", "strange", "phenomenon", "mystery", "mysterious", "secret", "weird", "amazing",
               "incredible", "terrifying", "insane", "shocking", "unbelievable", "impossible", "hidden", "truth"}
    head_st = {w for w in _stems(head) if w not in _FILLER}
    subj_st = {w for w in _stems(subject) if w not in _FILLER}
    subj = subj_st | head_st
    queries = [q for q in dict.fromkeys([head, subject, f"{subject} slow motion", f"{subject} close up"]) if q.strip()]
    for s in (meta.get("verified_shots") or [])[:1]:
        queries.append(s)
    found: dict[str, dict] = {}
    if not _yt_proxy_ok:
        queries_yt = []
    elif yt_blocked():
        print("[YTMoments] YouTube tier paused (recent bot-check); using Commons/Archive open-licence footage.")
        queries_yt = []
    else:
        queries_yt = queries
    for q in queries_yt[:4]:
        if time.monotonic() - t0 > 240:
            break
        for r in _search(q):
            found.setdefault(r["id"], r)
    ranked = []
    for r in found.values():
        tst = _stems(r["title"])
        hits = len(subj & tst)
        if not hits or _BAN.search(r["title"]) or _STOCK.search(r["title"]) or not (12 <= r["duration"] <= 1500):
            continue
        # the named phenomenon outweighs the generic subject noun
        sc = 45 * min(len(head_st & tst), 2) + 15 * min(len(subj_st & tst), 2) + \
            (15 if 25 <= r["duration"] <= 600 else 0) + (10 if "#short" in r["title"].lower() else 0)
        ranked.append((sc, r))
    ranked.sort(key=lambda x: -x[0])
    print(f"[YTMoments] {len(found)} CC results, {len(ranked)} on-subject: " +
          "; ".join(r['title'][:40] for _, r in ranked[:4]))
    vids = []
    for _, r in ranked[:5]:
        if len(vids) >= 3 or time.monotonic() - t0 > 420 or yt_blocked():
            break
        m = _download(r["id"])
        if m:
            m.setdefault("source", "YouTube")
            vids.append(m)
    # open-licence real-footage sources fill the remaining slots (and fully replace YouTube when it is blocked)
    if len(vids) < 3:
        alt = []
        for q in [x for x in (head, subject) if x][:2]:
            alt += _commons_videos(q, 4) + _archive_videos(q, 3)
        seen_ids = set()
        alt_ranked = []
        for c in alt:
            if c["id"] in seen_ids or _BAN.search(c["title"]) or _STOCK.search(c["title"]):
                continue
            seen_ids.add(c["id"])
            tst = _stems(c["title"])
            sc = 45 * min(len(head_st & tst), 2) + 15 * min(len(subj_st & tst), 2)
            if sc > 0:
                alt_ranked.append((sc, c))
        alt_ranked.sort(key=lambda x: -x[0])
        for _, c in alt_ranked:
            if len(vids) >= 3 or time.monotonic() - t0 > 480:
                break
            m = _download_direct(c)
            if m:
                vids.append(m)
    if not vids:
        return plan
    try:
        from pipeline.phase4_broll import _ledger_load
        _led = [k for k in _ledger_load() if str(k).startswith("yt:")]
    except Exception:
        _led = []

    def _used_before(vid, t):
        for k in _led:
            m = re.match(r"yt:(.+?)@(\d+)$", str(k))
            if m and m.group(1) == vid and abs(int(m.group(2)) - t) < 15:
                return True
        return False
    sheets, index = [], {}
    try:
        from pipeline import shot_plan
        _plan = shot_plan.build(script, meta)
    except Exception:
        _plan = {}
    shows_by_line = {i: (_plan.get(str(i)) or {}).get("shows", "") for i in range(len(segments))}
    line_texts = [shows_by_line[i] or str(sg.get("narration") or "")[:200] for i, sg in enumerate(segments)] + [subject]
    for vi, m in enumerate(vids, 1):
        kfs = _keyframes(m["path"], m["duration"], max_n=48)
        tiles = []
        kfs = [(t, b) for t, b in kfs if not _used_before(m["id"], t)]
        kfs = _clip_select(kfs, line_texts, keep=20, heat=_heat(m["id"]))
        for k, (t, b) in enumerate(kfs, 1):
            lab = f"V{vi}-{k:02d}"
            index[lab] = {"id": m["id"], "t": t}
            tiles.append((lab, b))
        if tiles:
            sheets.append(_sheet(tiles))
        plan["videos"][m["id"]] = m
    if any(shows_by_line.values()):
        segments = [{**sg, "narration": f"{sg.get('narration', '')}  [SHOT: {shows_by_line[i]}]" if shows_by_line[i] else sg.get("narration", "")}
                    for i, sg in enumerate(segments)]
    lines = _vision_map(sheets, segments, topic, subject) if sheets else []
    used_tiles = set()
    per_vid: dict[str, int] = {}
    max_per_vid = int(os.environ.get("YT_MOMENT_MAX_PER_SOURCE", "3"))  # reused-content policy: never build a Short from one creator's video
    def _sc(l):
        try:
            return -float(l.get("score") or 0)
        except (TypeError, ValueError):
            return 0.0
    lines = sorted((l for l in lines if isinstance(l, dict)), key=_sc)
    for ln in lines:
        try:
            li, tile, sc = int(ln.get("line")), str(ln.get("tile")), int(ln.get("score") or 0)
        except Exception:
            continue
        if tile in index and sc >= int(os.environ.get("YT_MOMENT_MIN", "82")) and tile not in used_tiles \
                and per_vid.get(index[tile]["id"], 0) < max_per_vid and str(li) not in plan["lines"]:
            used_tiles.add(tile)
            per_vid[index[tile]["id"]] = per_vid.get(index[tile]["id"], 0) + 1
            plan["lines"][str(li)] = {**index[tile], "tile": tile, "score": sc,
                                      "subject_x": max(0.0, min(1.0, float(ln.get("subject_x") if ln.get("subject_x") is not None else 0.5))),
                                      "subject_y": max(0.0, min(1.0, float(ln.get("subject_y") if ln.get("subject_y") is not None else 0.5))),
                                      "why": str(ln.get("why", ""))[:160]}
    print(f"[YTMoments] plan: {len(plan['lines'])}/{len(segments)} lines mapped to real CC footage "
          f"in {time.monotonic() - t0:.0f}s: " + ", ".join(f"{k}->{v['tile']}({v['score']})" for k, v in plan["lines"].items()))
    return plan


def _subject_canvas(ln, m, w, h, zh, vert):
    sx, sy = ln.get("subject_x", 0.5), ln.get("subject_y", 0.5)
    W0, H0 = max(1, m.get("width") or w), max(1, m.get("height") or h)
    if vert and W0 > H0:  # scaled to height zh, crop x=(iw-w)*sx -> subject lands at sx*w
        y_off = (zh - h) / 2
        if zh > int(h * 1.12) // 2 * 2 + 2:  # V10.20 punch-in: the crop window follows the subject (see _cut)
            y_off = max(0.0, min(zh - h, zh * sy - h * 0.55))
        x, y = sx * w, sy * zh - y_off
    else:                  # scale-to-cover (1.12) then centred crop
        sc = max(int(w * 1.12) / W0, zh / H0)
        iw2, ih2 = W0 * sc, H0 * sc
        x, y = sx * iw2 - (iw2 - w) / 2, sy * ih2 - (ih2 - h) / 2
    return [round(max(0, min(w, x))), round(max(0, min(h, y)))]



_SCENE_CACHE: dict = {}


def _scene_cuts(path: str, start: float, length: float) -> list[float]:
    """Hard cuts (absolute seconds) inside [start, start+length]; cached 4fps 160px scan."""
    key = (path, round(max(0.0, start), 1), round(max(0.0, length), 1))
    if key in _SCENE_CACHE:
        return list(_SCENE_CACHE[key])
    try:
        r = subprocess.run(["ffmpeg", "-v", "info", "-nostats", "-ss", f"{start:.2f}", "-i", path, "-t", f"{length:.2f}",
                            "-vf", "fps=4,scale=160:-2,select='gt(scene,0.38)',showinfo", "-an", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=45)
        cuts = [start + float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stderr) if 0 < float(x) < length]
        _SCENE_CACHE[key] = cuts
        return list(cuts)
    except Exception:
        return []


def _scene_bounds(path: str, start: float, need: float, t: float, dur: float) -> tuple[float, float]:
    """V8.5: the 2x-length cut must not run into the NEXT scene of the source video (a gibbon after molten
    metal). Start after the last cut before t, end before the first cut after t (never shorter than the line)."""
    if os.environ.get("YTM_SCENE_TRIM", "1") != "1":
        return start, need
    cuts = _scene_cuts(path, start, need)
    if not cuts:
        return start, need
    before = [c for c in cuts if c <= t + 0.2]
    s2 = max(before) + 0.05 if before else start
    after = [c for c in cuts if c > max(t + 0.2, s2 + 0.3)]
    e2 = min(min(after) - 0.05, start + need) if after else start + need
    if e2 - s2 >= dur + 0.3:
        if (s2, e2) != (start, start + need):
            print(f"[YTMoments] scene-trimmed cut {start:.1f}+{need:.1f}s -> {s2:.1f}+{e2 - s2:.1f}s")
        return s2, e2 - s2
    return start, need

def _banned_ids(plan: dict) -> set[str]:
    return {str(x) for x in (plan.get("rejected_ids") or []) if x}


def ban_sources(ids: list[str] | set[str]) -> None:
    """V10.25: persist judge-rejected source IDs into output/yt_moments.json so spares/_hold never recycle them."""
    clean = {str(x).strip() for x in (ids or []) if str(x or "").strip()}
    if not clean:
        return
    with _LOCK:
        plan = build_plan()
        prev = set(str(x) for x in (plan.get("rejected_ids") or []))
        plan["rejected_ids"] = sorted(prev | clean)
        try:
            _save_plan(plan)
        except Exception:
            pass


def clip_for_segment(segment_index, duration: float, out_path: str, w: int, h: int) -> str | None:
    """Cut the planned moment for this segment, cropped to the canvas around the subject."""
    try:
        idx = int(str(segment_index).split("_")[0])
    except ValueError:
        return None
    plan = build_plan()
    ln = plan.get("lines", {}).get(str(idx))
    if not ln or str(ln.get("id") or "") in _banned_ids(plan):
        return None
    # serve each planned moment ONCE: a judge-repair re-fetch must get a different clip, not the rejected one
    with _LOCK:
        plan = build_plan()
        served = set(plan.get("served", []))
        if str(segment_index) in served:
            return None
        plan["served"] = sorted(served | {str(segment_index)})
        try:
            _save_plan(plan)
        except Exception:
            pass
    return _cut(segment_index, idx, ln, plan, duration, out_path, w, h)


LAST_USED: dict = {}


def looks_duplicate(path: str, segment_index, thresh: float = 24.0) -> bool:
    """V8.7: middle frame of a candidate cut vs the middle frame of every other segment's accepted B-roll, with
    the judge's own duplicate metric. Timelapse neighbours of the same sky are rejected here, not after render."""
    try:
        import numpy as np
        from PIL import Image

        def mid(p):
            d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                                     capture_output=True, text=True, timeout=20).stdout.strip() or 0)
            b = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, d / 2):.2f}", "-i", p, "-frames:v", "1",
                                "-vf", "scale=128:-2", "-f", "image2pipe", "-vcodec", "png", "-"],
                               capture_output=True, timeout=30).stdout
            return np.array(Image.open(io.BytesIO(b)).convert("L").resize((64, 64)), dtype=float)[12:52, :] if b else None
        a = mid(path)
        if a is None:
            return False
        me = str(segment_index).split("_")[0]
        for f in os.listdir("output"):
            mm = re.fullmatch(r"broll_(\d+)\.mp4", f)
            if not mm or mm.group(1) == me:
                continue
            o = mid(os.path.join("output", f))
            if o is not None and float(np.mean(np.abs(a - o))) < thresh:
                print(f"[YTMoments] Segment {segment_index}: candidate looks like segment {mm.group(1)}'s shot; skipping")
                return True
    except Exception:
        pass
    return False  # segment_index -> the plan line / spare actually cut (for used-URL marking)


def spare_for_segment(segment_index, duration: float, out_path: str, w: int, h: int, words: str = "",
                      allow_repeat: bool = False) -> str | None:
    """V8.7: the planned storyboard shot was rejected (inspection or judge) -> cut the best UNUSED spare from the
    SAME scouted footage before anything falls back to unrelated stock. Spares keep the video's look and story."""
    try:
        idx = int(str(segment_index).split("_")[0])
    except ValueError:
        return None
    with _LOCK:
        plan = build_plan()
        spares = list(plan.get("spares") or [])
        if not spares and not plan.get("lines"):
            return None
        used = set(plan.get("spares_used", []))
        banned = _banned_ids(plan)
        line = (plan.get("lines") or {}).get(str(idx)) or {}
        others = [l for k, l in (plan.get("lines") or {}).items() if k != str(idx) and str(l.get("id") or "") not in banned]
        # V8.7: after the storyboard spares, unused windows of sources that ALREADY passed for other lines
        # (same look, same story, proven clean) beat any unrelated stock clip or a still photo.
        taken = [(l.get("id"), float(l.get("t", 0))) for l in (plan.get("lines") or {}).values()] + \
                [(v.get("id"), float(v.get("t", 0))) for v in LAST_USED.values() if isinstance(v, dict)]
        # V9.9: neighbour windows (+-9/18 s of a shot already on screen) are a REPEAT of that clip -> only when
        # allow_repeat (extreme case: storyboard spares AND a fresh stock search both failed for this segment)
        # V9.9 / V10.25.3: build neighbour windows cheaply first, defer _scene_cuts until the chosen candidate
        _cut_checks: dict = {}
        for l in ([x for x in (plan.get("lines") or {}).values() if str(x.get("id") or "") not in banned] if allow_repeat else []):
            m0 = (plan.get("videos") or {}).get(l.get("id")) or {}
            for dt in (9.0, -9.0, 18.0, -18.0):
                t2 = float(l.get("t", 0)) + dt
                if t2 < 0.5 or t2 + 4.0 > float(m0.get("duration") or 0):
                    continue
                if any(i == l.get("id") and abs(t2 - tt) < 7 for i, tt in taken):
                    continue
                tile_n = f"{l['tile']}{dt:+.0f}s"
                if tile_n in used:
                    continue
                if m0.get("path"):
                    _cut_checks[tile_n] = (m0["path"], min(t2, float(l.get("t", 0))), abs(dt))
                spares = spares + [{"id": l["id"], "t": t2, "tile": tile_n, "score": l.get("score", 80) - 5,
                                    "why": l.get("why", ""), "subject_x": l.get("subject_x", 0.5),
                                    "subject_y": l.get("subject_y", 0.5)}]
        cands = [sp for sp in spares if sp["tile"] not in used and sp["id"] in plan.get("videos", {})
                 and str(sp["id"]) not in banned
                 and not any(o.get("id") == sp["id"] and abs(float(o.get("t", 0)) - sp["t"]) < 7 for o in others)]
        if not cands:
            return None
        if not allow_repeat:
            # V9.12: a spare from a source already on screen is a REPEAT unless that source is a long video and
            # the spare is a different shot of it (a 30 s stock clip looks identical at any moment: ice run 12-01)
            _on = {o.get("id"): o for o in others}
            def _is_repeat(sp):
                if sp["id"] not in _on:
                    return False
                vd = float((plan.get("videos", {}).get(sp["id"]) or {}).get("duration") or 0)
                if vd < 90:
                    return True
                seg = sp.get("seg")
                return bool(seg) and any(o.get("seg") == seg for o in others if o.get("id") == sp["id"])
            fresh = [sp for sp in cands if not _is_repeat(sp)]
            if len(fresh) < len(cands):
                print(f"[YTMoments] Segment {segment_index}: {len(cands) - len(fresh)} spare(s) held back "
                      f"(same clip already on screen; repeat only as last resort)")
            cands = fresh
            if not cands:
                return None
        want = _stems(f"{words} {line.get('why', '')}")
        # V9.9 (user: "don't repeat video, only in extreme conditions"): a fresh storyboard spare from a source
        # the video uses least beats a better word match; neighbour windows (+-9 s of a shot already on screen)
        # read as the same clip again, so they are the last resort.
        _uses: dict = {}
        for o in others:
            _uses[o.get("id")] = _uses.get(o.get("id"), 0) + 1
        cands.sort(key=lambda sp: (bool(re.search(r"[+-]\d+s$", str(sp.get("tile", "")))), _uses.get(sp["id"], 0),
                                   -len(want & _stems(sp.get("why", ""))), -float(sp.get("score") or 0)))
        sp = None
        for cand_sp in cands:
            chk = _cut_checks.get(cand_sp["tile"])
            if chk and _scene_cuts(*chk):
                used.add(cand_sp["tile"])
                continue
            sp = cand_sp
            break
        if sp is None:
            plan["spares_used"] = sorted(used)
            try:
                _save_plan(plan)
            except Exception:
                pass
            return None
        if re.search(r"[+-]\d+s$", str(sp.get("tile", ""))):
            print(f"[YTMoments] Segment {segment_index}: only neighbour windows left (repeat = last resort)")
        plan["spares_used"] = sorted(used | {sp["tile"]})
        try:
            _save_plan(plan)
        except Exception:
            pass
    print(f"[YTMoments] Segment {segment_index}: trying storyboard spare {sp['tile']} ({sp.get('why', '')[:60]})")
    # "" = this spare failed (too short / cut error) but others may remain; None = no spare left at all
    return _cut(segment_index, idx, sp, plan, duration, out_path, w, h) or ""


_BARS: dict = {}


def bars_crop(path: str, duration: float = 0.0) -> str:
    """V9.27: 'crop=w:h:x:y' that removes baked-in black bars (4:3 inside 16:9 pillarbox, letterbox), or ''.
    cropdetect at 3 points; the LARGEST box wins so a dark scene is never mistaken for bars. Cached per file."""
    if path in _BARS:
        return _BARS[path]
    side = path + ".crop"
    try:
        if os.path.exists(side):
            _BARS[path] = open(side).read().strip()
            return _BARS[path]
    except OSError:
        pass
    boxes = []
    d = float(duration or 0) or 30.0
    for f in (0.15, 0.5, 0.85):
        try:
            r = subprocess.run(["ffmpeg", "-v", "info", "-ss", f"{d * f:.2f}", "-i", path, "-t", "0.6",
                                "-vf", "cropdetect=limit=24:round=2:reset=0", "-an", "-f", "null", "-"],
                               capture_output=True, text=True, timeout=40)
            mm = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r.stderr)
            if mm:
                boxes.append(tuple(int(v) for v in mm[-1]))
        except Exception:
            pass
    res = ""
    try:
        pj = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                 "stream=width,height", "-of", "json", path], timeout=30))
        W, H = int(pj["streams"][0]["width"]), int(pj["streams"][0]["height"])
        if len(boxes) >= 2:
            bw, bh = max(b[0] for b in boxes), max(b[1] for b in boxes)
            bx, by = min(b[2] for b in boxes), min(b[3] for b in boxes)
            # only real bars: >= 4% removed on an axis, roughly centred, and the content keeps >= 55% of the frame
            if ((W - bw) >= 0.04 * W or (H - bh) >= 0.04 * H) and bw >= 0.55 * W and bh >= 0.55 * H and \
                    abs(bx - (W - bw - bx)) <= 0.03 * W + 4 and abs(by - (H - bh - by)) <= 0.03 * H + 4:
                res = f"crop={bw}:{bh}:{bx}:{by}"
    except Exception:
        res = ""
    _BARS[path] = res
    try:
        open(side, "w").write(res)
    except OSError:
        pass
    if res:
        print(f"[YTMoments] black bars detected in {os.path.basename(path)} -> {res}")
    return res


def _cut(segment_index, idx, ln, plan, duration, out_path, w, h):
    LAST_USED[str(segment_index)] = ln
    m = plan["videos"].get(ln["id"])
    if not m or not os.path.exists(m["path"]):
        return None
    stretch, pan = 1.0, None
    if "start" in ln and "end" in ln:
        # V9: scene-true shot window (watched in/out when refined). Stay INSIDE the shot: start at the watched
        # in-point, run to the shot's end at most; if the line is longer than the shot, slow the footage
        # (<= 1.25x) instead of crossing a cut into unrelated material.
        s0, s1 = float(ln.get("in", ln["start"])), float(ln.get("out", ln["end"]))  # watched window wins
        a = s0
        want = float(duration) + 0.3
        if s1 - a >= want:
            start, need = a, min(s1 - a, 2 * float(duration) + 1.0)
        elif s1 - s0 >= want:
            start, need = s1 - want, want
        else:
            start, need = s0, max(0.5, s1 - s0)
            _mx = float(os.environ.get("FOOTAGE_MAX_STRETCH", "1.4"))
            stretch = min(_mx, want / need)
            if need * stretch < float(duration) - 0.6:
                # phase 7 would LOOP a short clip (visible jump back): let the caller try a longer spare instead
                print(f"[YTMoments] Segment {segment_index}: shot {s1 - s0:.1f}s cannot cover line {duration:.1f}s "
                      f"even at {_mx:.2f}x; trying another shot")
                return None
        start, need = _scene_bounds(m["path"], start, need, start + 0.3, min(float(duration), need * stretch) / stretch - 0.3)
        if "sx0" in ln and "sx1" in ln and abs(float(ln["sx1"]) - float(ln["sx0"])) > 0.06:
            pan = (float(ln["sx0"]), float(ln["sx1"]), max(1.0, float(ln.get("out", s1)) - start))
    else:
        # 2x line length: phase7's jump-cut / shot B then shows NEW frames instead of replaying 0..dur
        _room = m["duration"] - max(0.0, ln["t"] - 0.4) - 0.2
        need = max(float(duration) + 0.8, min(2 * float(duration) + 1.0, _room))
        start = max(0.0, min(ln["t"] - 0.4, max(0.0, m["duration"] - need - 0.2)))
        start, need = _scene_bounds(m["path"], start, need, float(ln["t"]), float(duration))
    sx = ln.get("sx0", ln.get("subject_x", 0.5))
    vert = h > w
    # V7.3: 12% tighter than a plain fill so corner logos and burned-in subtitle bands fall outside the frame
    zh = int(h * 1.12) // 2 * 2
    fit = vert and m["width"] > m["height"] and 0 < int(m.get("height") or 0) < int(os.environ.get("FOOTAGE_FIT_BELOW_H", "1000"))
    if fit:
        # V9: a 9:16 crop of a sub-1080p landscape source is a ~3x upscale (judge: "blurry 2010 phone crop").
        # Keep the whole frame sharp across the width (~1.5x) over a soft, darkened fill of the same footage.
        # V10.23: the -0.30 / 0.6 fill read as black bars around archival bands (crawler demo Saturn V shot);
        # a lighter, less muddy fill and a slightly taller band read as a deliberate frame
        fg_h = int(h * float(os.environ.get("FIT_BAND_H", "0.56"))) // 2 * 2
        bw, bh = max(64, (w // 4) // 2 * 2), max(64, (h // 4) // 2 * 2)
        # Blur at 1/4 res (16x fewer pixels on 1/8 OCPU) + bilinear upscale instead of 1080p unsharp/boxblur=40:3
        vf = (f"split[bgs][fgs];[bgs]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
              f"boxblur=10:2,eq=brightness=-0.16:saturation=0.82,scale={w}:{h}:flags=bilinear[bg];"
              f"[fgs]scale=-2:{fg_h}:flags=bicubic,crop={w}:{fg_h}:x='(iw-{w})*{sx:.3f}':y=0[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2-{int(h * 0.04)},setsar=1")
    elif vert and m["width"] > m["height"]:
        if pan:  # V9 smart reframe: the crop follows the subject from its in-point x to its out-point x (eased)
            x0, x1, T = pan
            xe = f"(iw-{w})*({x0:.3f}+({x1 - x0:.3f})*(1-cos(PI*min(1,t/{T:.2f})))/2)"
        else:
            xe = f"(iw-{w})*{sx:.3f}"
        # V10.20 subject-aware punch-in: a wide shot whose subject sits LOW (storyboard subject_y) became ~75 % empty sky
        # in the 9:16 crop (crawler-transporter demo 12-03). Sharp sources only (>= 1000p, never the fit band): up to
        # 1.3x more scale and the crop window follows the subject vertically instead of the frame centre.
        _yexpr = f"(ih-{h})/2"
        try:
            _sy = float(ln.get("subject_y") if ln.get("subject_y") is not None else 0.5)
        except (TypeError, ValueError):
            _sy = 0.5
        if _sy >= 0.62 and int(m.get("height") or 0) >= 1000 and os.environ.get("SUBJECT_PUNCH_IN", "1") == "1":
            _z = min(float(os.environ.get("SUBJECT_PUNCH_MAX", "1.3")), 1.0 + (_sy - 0.5) * 1.2)
            zh = int(h * 1.12 * _z) // 2 * 2
            _yexpr = f"max(0,min(ih-{h},ih*{_sy:.3f}-{h}*0.55))"
            print(f"[YTMoments] Segment {segment_index}: subject low in frame (y {_sy:.2f}) -> punch-in {_z:.2f}x")
        vf = f"scale=-2:{zh}:flags=lanczos,crop={w}:{h}:x='{xe}':y='{_yexpr}',setsar=1"
    else:
        vf = (f"scale={int(w * 1.12) // 2 * 2}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
              f"crop={w}:{h},setsar=1")
    if stretch > 1.01:
        vf += f",setpts={stretch:.3f}*PTS"
    tmp = out_path.replace(".mp4", "_ytm.mp4")
    try:
        # -t BEFORE -i: limits SOURCE seconds, so a 1.25x slow-down keeps all of its (longer) output
        _bc = bars_crop(m["path"], m.get("duration", 0))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-threads", "2", "-ss", f"{start:.2f}", "-t", f"{need:.2f}", "-i", m["path"],
                        "-vf", ((_bc + ",") if _bc else "") + vf,
                        "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p", tmp],
                       check=True, timeout=180)
    except Exception as e:
        print(f"[YTMoments] cut failed seg {idx}: {e}")
        return None
    try:
        with open(f"output/broll_{segment_index}_credit.json", "w") as cf:
            json.dump({"source": m.get("source", "YouTube"), "uploader_name": m["uploader"], "uploader_handle": m["uploader"],
                       "channel_url": m.get("channel_url", ""),
                       "video_url": m.get("page_url") or f"https://www.youtube.com/watch?v={m['id']}",
                       "media_id": m["id"], "media_url": m.get("url") or "",
                       "title": m["title"], "license": m["license"], "license_url": m.get("license_url", ""),
                       "attribution": m.get("attribution", ""), "notice": m.get("notice", "")}, cf)
        with open(f"output/broll_{segment_index}_source.json", "w") as sf:
            json.dump({"source": m.get("source", "YouTube"),
                       "url": m.get("url") or m.get("page_url") or f"https://www.youtube.com/watch?v={m['id']}",
                       "source_url": m.get("page_url") or m.get("url") or f"https://www.youtube.com/watch?v={m['id']}",
                       "media_id": m["id"]}, sf)
        with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
            json.dump({"matched_query": m["title"], "source": f"{m.get('source', 'YouTube')} (open licence)", "engine": "yt_moments",
                       "tile": ln["tile"], "t": ln["t"], "vscore": ln["score"], "why": ln.get("why"),
                       # on-canvas subject position (vertical crop keeps sx*W; y maps 1:1) for annotations
                       "subject_canvas": _subject_canvas(ln, m, w, h, zh, vert)}, wf)
    except Exception:
        pass
    print(f"[YTMoments] Segment {segment_index}: {m['title'][:45]} @ {ln['t']:.1f}s score={ln['score']} ({ln.get('why', '')[:70]})")
    return tmp
