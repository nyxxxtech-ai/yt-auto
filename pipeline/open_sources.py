"""V8 open-licence REAL-footage sources + query intelligence + cheap moment picking.

Sources (all return the same candidate dict, see _cand()):
  commons_videos   Wikimedia Commons: Wikidata-driven category/alias search, licence statement filter,
                   1080p/720p transcode (not the 4K original), seek= thumbnails as remote keyframes
  nasa_videos      NASA Image & Video Library (images-api.nasa.gov), no key, ~small_N.jpg previews, .vtt captions
  dvids_videos     DVIDS (US DoD, public domain), free api_key, mp4 renditions, webvtt captions
  europeana_videos Europeana (history/newsreels), free wskey, PD-mark / CC0 / CC BY only
  djangoplicity_videos  ESO / ESA-Hubble / ESA-Webb (CC BY 4.0) via site search (no API)

Licence rule (project policy): CC0, public domain, CC BY (any version). Never SA / NC / ND.
Every candidate carries title, author, license, license_url, page_url, attribution (TASL) and an optional
legal notice (DVIDS endorsement disclaimer). Downloads stream to disk with byte + wall-clock caps; nothing
is held in RAM except <=10 KB preview JPEGs.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from html import unescape

import requests

# Wikimedia User-Agent policy is ENFORCED (verified 2026-11-30): a UA without contact info gets HTTP 429 on
# upload.wikimedia.org full downloads and CirrusSearch; the same request with "(https://..; mail@..)" gets 200.
# Set OPEN_MEDIA_CONTACT to an operator-owned URL or mailbox in local_env.sh / GHA secrets (never hardcode it).
_CONTACT = os.environ.get("OPEN_MEDIA_CONTACT", "").strip()
UA = os.environ.get("OPEN_MEDIA_UA") or (
    f"yt-auto-research/1.0 ({_CONTACT}; educational documentary pipeline) python-requests/{requests.__version__}"
    if _CONTACT else f"yt-auto-bot/2.0 (https://github.com/nyxxxtech-ai/yt-auto) python-requests/{requests.__version__}"
)
CACHE = "output/yt_src"
MAX_BYTES = int(os.environ.get("OPEN_MEDIA_MAX_BYTES", "160000000"))
MAX_SECS = int(os.environ.get("OPEN_MEDIA_MAX_SECS", "180"))
_S = requests.Session()
_S.headers["User-Agent"] = UA
_TERMS_CACHE = os.path.join(os.environ.get("BROLL_CACHE_DIR", "cache_broll"), "wd_terms.json")

# titles / descriptions / categories that mean "not filmed for real"
CGI = re.compile(r"\b(animat\w*|cgi|3d|render\w*|simulat\w*|visuali[sz]ation|artist'?s? (concept|impression)|"
                 r"illustration|computer[- ]generated|ai[- ]generated|generative|cartoon|infographic|diagram|"
                 r"fly[- ]?through|zoom(ing)? (in|into|on)|slideshow|lecture|interview|podcast|webinar|"
                 r"press conference|briefing)\b", re.I)


# ── helpers ───────────────────────────────────────────────────────────────────

def _get_json(url: str, params: dict | None = None, timeout: float = 20, headers: dict | None = None):
    for attempt in range(2):
        try:
            r = _S.get(url, params=params, timeout=timeout, headers=headers)
            if r.status_code == 200:
                return r.json()
            print(f"[OpenSrc] {urllib.parse.urlsplit(url).netloc} HTTP {r.status_code}")
            if r.status_code not in (429, 503) or attempt:
                return None
            try:  # Wikimedia/NASA throttle: honour Retry-After once (capped), then give up softly
                wait = float(r.headers.get("Retry-After") or 3)
            except ValueError:
                wait = 3.0
            time.sleep(min(8.0, max(1.0, wait)))
        except Exception as e:
            print(f"[OpenSrc] {urllib.parse.urlsplit(url).netloc} failed: {e}")
            return None
    return None


def _clean(s, n: int = 160) -> str:
    if isinstance(s, (list, tuple)):
        s = s[0] if s else ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", unescape(str(s or "")))).strip()[:n]


_LIC_URL = {"CC0": "https://creativecommons.org/publicdomain/zero/1.0/",
            "Public domain": "https://creativecommons.org/publicdomain/mark/1.0/"}


def licence_ok(lic: str, url: str = "") -> tuple[bool, str, str]:
    """(allowed, short name, licence URL). Conservative: anything not clearly CC0/PD/CC BY is refused."""
    s = f"{lic} {url}".lower().replace("_", " ")
    if re.search(r"\b(nc|nd|sa)\b|non-?commercial|no-?deriv|share-?alike|all rights reserved|©|in ?copyright", s):
        return False, "", ""
    if re.search(r"\bcc0\b|cc-zero|publicdomain/zero", s):
        return True, "CC0", _LIC_URL["CC0"]
    if re.search(r"public ?domain|publicdomain/mark|\bpd\b|\bpd-|\bpdm\b", s):
        return True, "Public domain", _LIC_URL["Public domain"]
    m = re.search(r"\bcc[- ]?by(?:[- ]?(\d(?:\.\d)?))?\b|licenses/by/(\d(?:\.\d)?)", s)
    if m:
        v = m.group(1) or m.group(2) or "4.0"
        v = v if "." in v else v + ".0"
        return True, f"CC BY {v}", f"https://creativecommons.org/licenses/by/{v}/"
    return False, "", ""


def _cand(**kw) -> dict:
    """One schema for yt_moments (_download_direct) AND precision_broll (video_url/thumb_url/preview_pics)."""
    c = {"id": "", "source": "", "title": "", "author": "", "license": "", "license_url": "", "page_url": "",
         "url": "", "width": 0, "height": 0, "duration": 0.0, "bytes": 0, "preview_frames": [],
         "captions_url": "", "tags": [], "notice": ""}
    c.update(kw)
    c["uploader"] = c["author"] or c["source"]          # yt_moments credit field
    c["video_url"] = c["url"]                           # precision_broll field
    c["thumb_url"] = c.get("thumb_url") or (c["preview_frames"][0][1] if c["preview_frames"] else "")
    c["preview_pics"] = [u for _, u in c["preview_frames"]]
    c["attribution"] = (f"\"{c['title'][:80]}\" by {c['author'] or c['source']}, {c['license']}"
                        f"{' (' + c['license_url'] + ')' if c['license_url'] and c['license'].startswith('CC BY') else ''}"
                        f" — {c['page_url']}")
    return c


def credit_record(c: dict) -> dict:
    """Sidecar for output/broll_<i>_credit.json (phase7 -> footage_credits.json -> description)."""
    return {"source": c.get("source", ""), "uploader_name": c.get("author") or c.get("source", ""),
            "uploader_handle": "", "channel_url": c.get("page_url", ""), "video_url": c.get("page_url", ""),
            "title": c.get("title", ""), "license": c.get("license", ""), "license_url": c.get("license_url", ""),
            "attribution": c.get("attribution", ""), "notice": c.get("notice", "")}


def stream_download(url: str, out: str, max_bytes: int = MAX_BYTES, max_secs: int = MAX_SECS, _retry: bool = True) -> bool:
    """Chunked download straight to disk. Refuses before reading if Content-Length > cap; aborts mid-way on
    byte or wall-clock budget. Never buffers the body in RAM."""
    if os.path.exists(out) and os.path.getsize(out) > 10_000:
        return True
    part, t0, got = out + ".part", time.monotonic(), 0
    try:
        with _S.get(url, stream=True, timeout=(10, 30), allow_redirects=True) as r:
            if r.status_code in (429, 503) and _retry:  # upload.wikimedia.org throttles bursts: back off once
                time.sleep(min(10.0, float(r.headers.get("Retry-After") or 5) if str(r.headers.get("Retry-After") or "5").isdigit() else 5.0))
                return stream_download(url, out, max_bytes, max_secs, _retry=False)
            r.raise_for_status()
            ct = r.headers.get("Content-Type", "")
            if ct and not re.search(r"video|octet-stream|ogg|webm|mp4|quicktime", ct):
                print(f"[OpenSrc] not a video ({ct}): {url[:90]}")
                return False
            cl = int(r.headers.get("Content-Length") or 0)
            if cl > max_bytes:
                print(f"[OpenSrc] skip {cl / 1e6:.0f} MB > cap: {url[:90]}")
                return False
            with open(part, "wb") as f:
                for ch in r.iter_content(1 << 18):
                    f.write(ch)
                    got += len(ch)
                    if got > max_bytes or time.monotonic() - t0 > max_secs:
                        raise RuntimeError(f"budget exceeded ({got / 1e6:.0f} MB, {time.monotonic() - t0:.0f}s)")
        os.replace(part, out)
        return True
    except Exception as e:
        print(f"[OpenSrc] download failed {url[:90]}: {e}")
        try:
            os.remove(part)
        except OSError:
            pass
        return False


def remote_cut(url: str, start: float, dur: float, out: str, timeout: int = 150) -> bool:
    """Cut [start, start+dur] from a remote file over HTTP range requests (ffmpeg seeks; only the window's bytes
    move). For originals too big to download (Commons 4K, NASA ~orig). Stream copy: no decode on 1/8 OCPU."""
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-user_agent", UA, "-rw_timeout", "20000000",
                        "-reconnect", "1", "-reconnect_streamed", "1", "-ss", f"{max(0.0, start):.2f}", "-i", url,
                        "-t", f"{dur:.2f}", "-an", "-sn", "-dn", "-map", "0:v:0", "-c", "copy", out],
                       check=True, timeout=timeout, capture_output=True)
        return os.path.exists(out) and os.path.getsize(out) > 10_000
    except Exception as e:
        print(f"[OpenSrc] remote cut failed {url[:80]}: {e}")
        return False


def preview_images(c: dict, max_n: int = 5) -> list[tuple[float, bytes]]:
    """Fetch the candidate's preview JPEGs (each <=~15 KB) for CLIP pre-screening BEFORE any video download."""
    frames = (c.get("preview_frames") or [])[:max_n]

    def _one(tu):
        t, u = tu
        try:
            r = _S.get(u, timeout=15)
            if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image") and len(r.content) < 2_000_000:
                return (float(t or 0), r.content)
        except Exception:
            pass
        return None
    with ThreadPoolExecutor(max_workers=3) as ex:
        return [x for x in ex.map(_one, frames) if x]


# ── query intelligence: Wikidata (zero LLM calls, cached per subject) ────────

_BAD_DESC = re.compile(r"scientific article|given name|family name|surname|disambiguation|film|album|song|"
                       r"single|novel|video game|band|television|episode|company|software|ship|cruiser|journal|"
                       r"written work|literary|book|fictional|human|airship|painting", re.I)


def subject_terms(subject: str, langs: str = "en|de|fr|es|ja|zh", _retry: str = "") -> dict:
    """{qid, label, aliases, commons_cat, broader, instances[{label, commons_cat}], foreign} for a subject.
    oobleck -> aliases 'magic mud', broader 'non-Newtonian fluid'; maglev -> cat 'Magnetic levitation trains',
    instances 'Shanghai maglev train', 'Transrapid 05', foreign 'Magnetschwebebahn', '磁懸浮列車'."""
    key = subject.strip().lower()
    try:
        cache = json.load(open(_TERMS_CACHE))
    except Exception:
        cache = {}
    if key in cache and not _retry:
        return cache[key]
    out = {"qid": "", "label": subject, "aliases": [], "commons_cat": "", "broader": [], "instances": [], "foreign": []}
    wd = "https://www.wikidata.org/w/api.php"
    # enwiki search ranks the PHENOMENON first ("aurora" -> Aurora, not the 1900 cruiser wbsearchentities returns)
    wp = None if _retry else _get_json("https://en.wikipedia.org/w/api.php", {"action": "query", "format": "json", "generator": "search",
                                                          "gsrsearch": subject, "gsrlimit": 1, "prop": "pageprops",
                                                          "ppprop": "wikibase_item", "redirects": 1})
    qid = _retry or next((p.get("pageprops", {}).get("wikibase_item") for p in (((wp or {}).get("query") or {}).get("pages") or {}).values()), "")
    if not qid:
        hits = (_get_json(wd, {"action": "wbsearchentities", "search": subject, "language": "en", "limit": 5,
                               "format": "json"}) or {}).get("search", [])
        qid = next((h["id"] for h in hits if not _BAD_DESC.search(str(h.get("description") or ""))), "")
    if qid:
        ent = ((_get_json(wd, {"action": "wbgetentities", "ids": qid, "props": "labels|aliases|claims",
                                "languages": langs, "format": "json"}) or {}).get("entities") or {}).get(qid, {})
        cl = ent.get("claims", {})

        def _vals(p):
            return [x.get("mainsnak", {}).get("datavalue", {}).get("value") for x in cl.get(p, [])]
        out.update(qid=qid, label=(ent.get("labels", {}).get("en") or {}).get("value", subject),
                   # single short aliases are usually generic English words ("ooze" for oobleck) -> pure noise
                   aliases=[a["value"] for a in ent.get("aliases", {}).get("en", [])
                            if " " in a["value"] or len(a["value"]) >= 6][:5],
                   commons_cat=next((v for v in _vals("P373") if isinstance(v, str)), ""),
                   foreign=[v["value"] for k, v in ent.get("labels", {}).items() if k != "en"][:5])
        sup = [v["id"] for v in _vals("P279") + _vals("P31") if isinstance(v, dict) and v.get("id")][:3]
        if sup:
            se = (_get_json(wd, {"action": "wbgetentities", "ids": "|".join(sup), "props": "labels",
                                 "languages": "en", "format": "json"}) or {}).get("entities", {})
            sup_l = [((e.get("labels") or {}).get("en") or {}).get("value", "") for e in se.values()]
            if any(_BAD_DESC.search(x) for x in sup_l) and not _retry:
                # wrong sense (oobleck -> the Dr. Seuss BOOK): retry on the bare Wikidata label match
                hits = (_get_json(wd, {"action": "wbsearchentities", "search": subject, "language": "en", "limit": 5,
                                       "format": "json"}) or {}).get("search", [])
                alt = next((h["id"] for h in hits if h["id"] != qid and not _BAD_DESC.search(str(h.get("description") or ""))), "")
                if alt:
                    return subject_terms(subject, langs, _retry=alt)
            if not out["commons_cat"]:  # broader class only helps thin subjects (oobleck -> non-Newtonian fluid)
                out["broader"] = [b for b in sup_l if b and len(b) > 3 and not re.search(r"categor|class|concept|entity", b, re.I)][:3]
        sparql = (f"SELECT ?xLabel ?cat ?sl WHERE {{ ?x wdt:P31 wd:{qid} . ?x wikibase:sitelinks ?sl . "
                  f"FILTER(?sl > 4) OPTIONAL {{ ?x wdt:P373 ?cat }} SERVICE wikibase:label {{ bd:serviceParam wikibase:language \"en\". }} }} "
                  f"ORDER BY DESC(?sl) LIMIT 6")
        js = _get_json("https://query.wikidata.org/sparql", {"query": sparql, "format": "json"}, timeout=25)
        for b in ((js or {}).get("results") or {}).get("bindings", []):
            out["instances"].append({"label": b["xLabel"]["value"], "commons_cat": (b.get("cat") or {}).get("value", "")})
    try:
        os.makedirs(os.path.dirname(_TERMS_CACHE) or ".", exist_ok=True)
        cache[key] = out
        with open(_TERMS_CACHE + ".tmp", "w") as _tcf:
            json.dump(cache, _tcf)
        os.replace(_TERMS_CACHE + ".tmp", _TERMS_CACHE)
    except Exception:
        pass
    return out


def query_ladder(subject: str, shows: list[str] | None = None, extra: dict | None = None) -> dict:
    """Per-source query lists, most specific first. `extra` = optional LLM fields from shot_plan
    (lay_name, scientific_name, phenomenon, named_instances) so no extra Gemini call is needed."""
    t = subject_terms(subject)
    ex = extra or {}
    names = list(dict.fromkeys([t["label"], subject] + t["aliases"][:2] + [str(x) for x in ex.get("named_instances", [])][:3]
                               + [i["label"] for i in t["instances"][:3]]))
    lay = [x for x in [ex.get("lay_name"), ex.get("phenomenon")] if x]
    sci = [x for x in [ex.get("scientific_name")] + t["broader"][:2] if x]
    shots = [s for s in (shows or []) if s][:4]
    return {
        "commons_cats": [c for c in [t["commons_cat"]] + [i["commons_cat"] for i in t["instances"][:3]] if c],
        "archive": names + sci + t["foreign"][:3],                 # titles in archives use proper / scientific / native names
        "stock": list(dict.fromkeys(shots + lay + [subject])),     # stock = short lay visual phrases
        "youtube": list(dict.fromkeys(names[:2] + [f"{subject} experiment", f"{subject} slow motion"] + lay[:1])),
        "terms": t,
    }


# ── source: Wikimedia Commons ────────────────────────────────────────────────

_COMMONS = "https://commons.wikimedia.org/w/api.php"
# structured-data licence statements: CC BY 4.0, CC BY 3.0, CC0, copyright status = public domain
_LIC_STMT = "haswbstatement:P275=Q20007257|P275=Q14947546|P275=Q6938433|P6216=Q19652"
_BAD_CAT = re.compile(r"animation|computer[- ]generated|cgi|simulation|render|ai[- ]generated|screencast|"
                      r"screenshot|video game|lecture|interview|talking head|slideshow", re.I)


_COMMONS_OFF = {"until": 0.0, "errs": 0}


def _commons_search(sr: str, limit: int) -> list[int]:
    if time.monotonic() < _COMMONS_OFF["until"]:
        return []
    js = _get_json(_COMMONS, {"action": "query", "format": "json", "list": "search", "srnamespace": 6,
                              "srlimit": limit, "srsearch": sr, "srprop": ""})
    if js is None:  # throttled repeatedly: brief backoff (90s after 2 errors), never 10 min process-wide blackout
        _COMMONS_OFF["errs"] = _COMMONS_OFF.get("errs", 0) + 1
        if _COMMONS_OFF["errs"] >= 2:
            _COMMONS_OFF["until"] = time.monotonic() + 90
        return []
    _COMMONS_OFF["errs"] = 0
    return [s["pageid"] for s in ((js or {}).get("query") or {}).get("search", [])]


def commons_videos(subject: str, queries: list[str] | None = None, n: int = 8, ladder: dict | None = None) -> list[dict]:
    lad = ladder or query_ladder(subject)
    base = "filetype:video fileh:>719"
    srs = [f'{base} deepcat:"{c}"' for c in lad["commons_cats"][:2]]
    for q in list(dict.fromkeys(list(queries or []) + lad["archive"]))[:2]:
        q = q.replace('"', " ").strip()
        if q:
            srs += [f'{base} {_LIC_STMT} "{q}"', f'{base} "{q}"']
    ids: list[int] = []
    need_ids = max(8, n * 2)
    for idx_sr, sr in enumerate(srs[:5]):
        if len(ids) >= need_ids or time.monotonic() < _COMMONS_OFF["until"]:
            break
        for pid in _commons_search(sr, 12):
            if pid not in ids:
                ids.append(pid)
        if idx_sr + 1 < len(srs[:5]) and len(ids) < need_ids:
            time.sleep(0.15)  # brief courtesy spacing without burning 8-15s per query batch
    out = []
    for i in range(0, len(ids), 40):
        js = _get_json(_COMMONS, {"action": "query", "format": "json", "pageids": "|".join(map(str, ids[i:i + 40])),
                                  "prop": "videoinfo", "viprop": "url|size|mediatype|derivatives|extmetadata",
                                  "viextmetadatafilter": "LicenseShortName|LicenseUrl|Artist|Credit|ImageDescription|Categories|ObjectName"})
        for pg in (((js or {}).get("query") or {}).get("pages") or {}).values():
            vi = (pg.get("videoinfo") or [{}])[0]
            em = {k: (v or {}).get("value", "") for k, v in (vi.get("extmetadata") or {}).items()}
            ok, lic, lic_url = licence_ok(_clean(em.get("LicenseShortName"), 60), str(em.get("LicenseUrl") or ""))
            title = str(pg.get("title", "")).replace("File:", "")
            desc = _clean(em.get("ImageDescription"), 300)
            if not ok or CGI.search(f"{title} {desc}") or _BAD_CAT.search(str(em.get("Categories") or "")):
                continue
            dur = float(vi.get("duration") or 0)
            if dur and not (6 <= dur <= 3600):
                continue
            # pick a transcode, not the original (4K VP9 originals run 1-2 GB on Commons)
            ders = [d for d in vi.get("derivatives") or [] if str(d.get("type", "")).startswith("video/webm")
                    and 720 <= int(d.get("height") or 0) <= 1080]
            ders.sort(key=lambda d: -int(d.get("height") or 0))
            orig_ok = int(vi.get("size") or 0) <= MAX_BYTES and 720 <= int(vi.get("height") or 0) <= 2160
            o = str(vi.get("url") or "").split("?")[0]   # API now appends utm_* params to file URLs
            url = str(ders[0]["src"]).split("?")[0] if ders else (o if orig_ok else "")
            if not url:
                continue
            m = re.match(r"(https://upload\.wikimedia\.org/wikipedia/commons)/(\w/\w\w)/([^/?#]+)$", o)
            frames = []
            if m and dur:
                base_t, path, fname = m.groups()
                for fr in (0.12, 0.3, 0.5, 0.7, 0.88):
                    t = int(dur * fr)
                    frames.append((t, f"{base_t}/thumb/{path}/{fname}/330px-seek%3D{t}-{fname}.jpg"))
            # V9.31: a 360-480p transcode for ANALYSIS (a 1080p Theora/VP9 file cost 275 s to index on 1/8 OCPU)
            _lo = sorted([d for d in vi.get("derivatives") or [] if str(d.get("type", "")).startswith("video/webm")
                          and 300 <= int(d.get("height") or 0) <= 480], key=lambda d: -int(d.get("height") or 0))
            out.append(_cand(id=f"wm_{pg.get('pageid')}", source="Wikimedia Commons", title=title,
                             url_ana=str(_lo[0]["src"]).split("?")[0] if _lo else "",
                             author=_clean(em.get("Artist"), 60)
                             or _clean(em.get("Credit"), 60), license=lic, license_url=_clean(em.get("LicenseUrl"), 120) or lic_url,
                             page_url=str(vi.get("descriptionurl") or ""), url=url, url_hi=o, duration=dur,
                             width=int(ders[0].get("width") if ders else vi.get("width") or 0),
                             height=int(ders[0].get("height") if ders else vi.get("height") or 0),
                             bytes=int(vi.get("size") or 0), preview_frames=frames,
                             tags=[desc] + str(em.get("Categories") or "").split("|")[:8]))
    return out[:n]


# ── source: NASA Image and Video Library ─────────────────────────────────────

def nasa_videos(q: str, n: int = 4) -> list[dict]:
    """Public domain (17 U.S.C. 105) except items flagged as third-party; no API key. NOT just space:
    aeronautics, Earth science (aurora, hurricanes, wildfires), materials labs, ISS experiments."""
    js = _get_json("https://images-api.nasa.gov/search", {"q": q, "media_type": "video", "page_size": max(10, n * 3)})
    out = []
    for it in (((js or {}).get("collection") or {}).get("items") or []):
        if len(out) >= n:
            break
        d = (it.get("data") or [{}])[0]
        nid, title, desc = d.get("nasa_id"), str(d.get("title") or ""), _clean(d.get("description"), 600)
        if not nid or CGI.search(title) or re.search(r"©|copyright|courtesy of (?!nasa)", f"{title} {desc}", re.I):
            continue
        assets = (((_get_json(f"https://images-api.nasa.gov/asset/{urllib.parse.quote(nid)}") or {})
                   .get("collection") or {}).get("items") or [])
        hrefs = [str(a.get("href", "")).replace("http://", "https://") for a in assets]
        pick = next((h for suf in ("~large.mp4", "~medium.mp4", "~orig.mp4") for h in hrefs if h.endswith(suf)), "")
        if not pick:
            continue
        try:  # HEAD for size: ~orig is often 300 MB+ -> keep as url_hi for remote_cut, download ~medium
            size = int(_S.head(pick, timeout=10, allow_redirects=True).headers.get("Content-Length") or 0)
        except Exception:
            size = 0
        if size > MAX_BYTES:
            alt = next((h for h in hrefs if h.endswith("~medium.mp4")), "")
            pick, size = (alt, 0) if alt else ("", 0)
        if not pick:
            continue
        thumbs = sorted(h for h in hrefs if re.search(r"~small_\d+\.jpg$", h))
        out.append(_cand(id=f"nasa_{re.sub(r'[^A-Za-z0-9_-]', '', nid)[:60]}", source="NASA", title=title,
                         author=f"NASA {d.get('center') or ''}".strip() + (f" / {d.get('secondary_creator')}" if d.get("secondary_creator") else ""),
                         license="Public domain", license_url="https://www.nasa.gov/nasa-brand-center/images-and-media/",
                         page_url=f"https://images.nasa.gov/details/{urllib.parse.quote(nid)}", url=pick,
                         url_hi=next((h for h in hrefs if h.endswith("~orig.mp4")), pick), bytes=size,
                         preview_frames=[(None, u) for u in thumbs[:5]],
                         captions_url=next((h for h in hrefs if h.endswith(".vtt")), ""),
                         tags=[str(k) for k in (d.get("keywords") or [])][:12] + [desc[:200]],
                         notice="NASA does not endorse this video."))
    return out


# ── source: DVIDS (US Department of War visual information) ─────────────────

_DVIDS_NOTICE = "The appearance of U.S. Department of War (DoW) visual information does not imply or constitute DoW endorsement."


def dvids_videos(q: str, n: int = 4) -> list[dict]:
    key = os.environ.get("DVIDS_API_KEY", "").strip()
    out = []
    if key:
        js = _get_json("https://api.dvidshub.net/search", {"api_key": key, "q": q, "type": "video", "hd": 1,
                                                           "max_results": max(10, n * 3), "sort": "score",
                                                           "from_duration": 10, "to_duration": 1200})
        for r in (js or {}).get("results") or []:
            if len(out) >= n:
                break
            title = str(r.get("title") or "")
            cred = r.get("credit")
            cred_s = ", ".join(c.get("name", "") for c in cred) if isinstance(cred, list) else str(cred or "")
            if CGI.search(title) or not r.get("id") or re.match(r"\s*courtesy", cred_s, re.I):
                continue  # 'Courtesy ...' = third-party material DoW merely hosts: not reliably PD
            a = (_get_json("https://api.dvidshub.net/asset", {"api_key": key, "id": r["id"], "thumb_width": 480}) or {}).get("results") or {}
            files = [f for f in a.get("files") or [] if str(f.get("src", "")).endswith(".mp4")
                     and 720 <= int(f.get("height") or 0) <= 1080 and int(f.get("size") or 0) <= MAX_BYTES]
            if not files:
                continue
            f = max(files, key=lambda x: int(x.get("height") or 0))
            thumb = (a.get("thumbnail") or {}).get("url") if isinstance(a.get("thumbnail"), dict) else a.get("thumbnail")
            cc = a.get("closed_caption_urls") or {}
            out.append(_cand(id=f"dvids_{str(r['id']).split(':')[-1]}", source="DVIDS", title=title,
                             author=(cred_s or a.get("unit_name") or "DVIDS")[:60], license="Public domain",
                             license_url="https://www.dvidshub.net/about/copyright", page_url=str(a.get("url") or r.get("url") or ""),
                             url=f["src"], width=int(f.get("width") or 0), height=int(f.get("height") or 0),
                             duration=float(a.get("duration") or r.get("duration") or 0), bytes=int(f.get("size") or 0),
                             preview_frames=[(None, u) for u in [thumb, a.get("image")] if u],
                             captions_url=(cc.get("webvtt") if isinstance(cc, dict) else "") or "",
                             tags=[str(a.get("keywords") or "")[:200], _clean(a.get("description"), 300)], notice=_DVIDS_NOTICE))
        return out

    # Zero-key RSS fallback (verified live HTTP 200 on Oracle VM even without DVIDS_API_KEY)
    clean_q = _clean_stock_query(q) or _clean(q, 60)
    if not clean_q:
        return []
    try:
        import xml.etree.ElementTree as ET
        r = _S.get("https://www.dvidshub.net/rss/search",
                   params={"q": clean_q, "filter[type]": "video"},
                   headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content)
        rss_jobs = []
        for item in root.findall(".//item")[: n * 2]:
            title = _clean(item.findtext("title") or "", 140)
            link = str(item.findtext("link") or "")
            if CGI.search(title):
                continue
            thumb = ""
            for elem in item.iter():
                if "thumbnail" in elem.tag and "url" in elem.attrib:
                    thumb = elem.attrib["url"]
                    break
            vid_id = None
            if thumb:
                m_t = re.search(r"video/\d+/(\d+)/", thumb)
                if m_t:
                    vid_id = m_t.group(1)
            if not vid_id and link:
                m_l = re.search(r"video/(\d+)", link)
                if m_l:
                    vid_id = m_l.group(1)
            if vid_id and thumb:
                rss_jobs.append((vid_id, title, f"https://www.dvidshub.net/video/{vid_id}", thumb))

        def _res_mp4(item_t):
            vid_id, title, page_url, thumb = item_t
            try:
                rp = _S.get(page_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
                if rp.status_code == 200:
                    mp4s = re.findall(r'https?://[^\s"\'<>]+\.mp4[^\s"\'<>]*', rp.text)
                    if mp4s:
                        return _cand(id=f"dvids_{vid_id}", source="DVIDS", title=title, author="DVIDS",
                                     license="Public domain", license_url="https://www.dvidshub.net/about/copyright",
                                     page_url=page_url, url=mp4s[0].replace("http://", "https://"),
                                     width=1280, height=720, preview_frames=[(None, thumb)],
                                     notice=_DVIDS_NOTICE)
            except Exception:
                pass
            return None

        if rss_jobs:
            with ThreadPoolExecutor(max_workers=3) as ex:
                for cand in ex.map(_res_mp4, rss_jobs[: n * 2]):
                    if cand:
                        out.append(cand)
                        if len(out) >= n:
                            break
    except Exception:
        return []
    return out


# ── source: Europeana ────────────────────────────────────────────────────────

def europeana_videos(q: str, n: int = 4) -> list[dict]:
    """Newsreels / archival film (Sound & Vision 'Open Beelden', Bundesarchiv, INA...). reusability=open still
    includes CC BY-SA, so every item's rights URL is re-checked."""
    key = os.environ.get("EUROPEANA_API_KEY", "")
    if not key:
        return []
    js = _get_json("https://api.europeana.eu/record/v2/search.json",
                   {"wskey": key, "query": q, "qf": "TYPE:VIDEO", "media": "true", "reusability": "open",
                    "rows": max(12, n * 3), "profile": "rich"}, timeout=25)
    out = []
    for it in (js or {}).get("items") or []:
        if len(out) >= n:
            break
        rights = " ".join(it.get("rights") or [])
        ok, lic, lic_url = licence_ok("", rights)
        url = (it.get("edmIsShownBy") or [""])[0]
        title = _clean(next((t for t in it.get("title") or [] if re.search(r"[a-z]{3}", t, re.I)), ""), 150)
        if not ok or not re.search(r"\.(mp4|webm|ogv|mov|m4v)(\?|$)", url, re.I) or CGI.search(title):
            continue
        out.append(_cand(id="eu_" + re.sub(r"[^A-Za-z0-9]", "_", str(it.get("id")))[-60:], source="Europeana",
                         title=title, author=_clean((it.get("dcCreator") or it.get("dataProvider") or ["Europeana"]), 60),
                         license=lic, license_url=rights or lic_url, page_url=str(it.get("guid") or "").split("?")[0], url=url,
                         preview_frames=[(None, u) for u in (it.get("edmPreview") or [])[:1]],
                         tags=[_clean(it.get("dcDescription"), 300)] + [str(x) for x in (it.get("edmConceptLabel") or [])[:5]]))
    return out


# ── source: ESO / ESA-Hubble / ESA-Webb (djangoplicity sites, CC BY 4.0) ─────

_DJ = {"ESO": ("https://www.eso.org/public/videos/", "https://cdn.eso.org/videos/hd_1080p25_screen/{id}.mp4", "ESO"),
       "ESA/Hubble": ("https://esahubble.org/videos/", "https://cdn.esahubble.org/archives/videos/hd_1080p25_screen/{id}.mp4", "ESA/Hubble"),
       "ESA/Webb": ("https://esawebb.org/videos/", "https://cdn.esawebb.org/archives/videos/hd_1080p25_screen/{id}.mp4", "ESA/Webb")}


def djangoplicity_videos(q: str, site: str = "ESO", n: int = 3) -> list[dict]:
    """Real observatory timelapses / night-sky / telescope footage. Many items are animations -> title filter,
    and the vision judge still sees them. Music tracks on these sites are NOT CC BY: we strip audio (-an)."""
    root, cdn, credit = _DJ[site]
    try:
        html = _S.get(root, params={"search": q}, timeout=20).text
    except Exception:
        return []
    ids = list(dict.fromkeys(re.findall(r'href="(?:/public)?/videos/([a-z0-9_-]{4,40})/"', html)))
    ids = [i for i in ids if i not in {"feed", "archive", "list"} and not re.fullmatch(r"\w+_[lms]", i)][: n * 3]
    out = []
    for vid in ids:
        if len(out) >= n:
            break
        try:
            page = _S.get(f"{root}{vid}/", timeout=20).text
        except Exception:
            continue
        hm = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
        title = _clean(hm.group(1) if hm else vid, 150)
        dm = re.search(r'<meta name="description" content="([^"]*)"', page)
        desc = _clean(dm.group(1) if dm else "", 300)
        cm = re.search(r'class="credit"[^>]*>(.*?)</div>', page, re.S)
        cred = _clean(cm.group(1), 100) if cm else credit
        if CGI.search(f"{title} {desc}") and not re.search(r"time-?lapse|footage|real", title, re.I):
            continue
        url = cdn.format(id=vid)
        if url not in page:
            continue
        out.append(_cand(id=f"dj_{site.replace('/', '')}_{vid}", source=site, title=title, author=cred or credit,
                         license="CC BY 4.0", license_url="https://creativecommons.org/licenses/by/4.0/",
                         page_url=f"{root}{vid}/", url=url,
                         preview_frames=[(None, u) for u in re.findall(r'(https://cdn\.[a-z.]+/[^"]+/videoframe/[^"]+\.jpg)', page)[:1]]))
    return out


_STOCK_FLUFF = {
    "4k", "1080p", "720p", "hd", "uhd", "footage", "real", "authentic", "cinematic", "documentary",
    "b-roll", "broll", "video", "clip", "clips", "macro", "closeup", "close", "up", "slow",
    "motion", "slowmotion", "shot", "view", "scene", "research", "experiment", "the", "and", "with",
    "why", "how", "what", "when", "where", "does", "did", "can", "could", "would", "should", "you", "your",
    "making", "makes", "make", "hitting", "hit", "putting", "puts", "creating", "create", "turned", "turns",
    "toy", "test", "way", "using", "instant", "instantly", "sudden", "suddenly", "like", "into", "when",
}


def _clean_stock_query(q: str) -> str:
    words = [w for w in re.sub(r"[^a-zA-Z0-9\s-]", " ", str(q or "")).split()
             if len(w) > 2 and w.lower() not in _STOCK_FLUFF]
    return " ".join(words[:5])


def _stock_anchor_fallback(q: str) -> str:
    words = [w for w in re.sub(r"[^a-zA-Z0-9\s-]", " ", str(q or "")).split()
             if len(w) > 2 and w.lower() not in _STOCK_FLUFF]
    if len(words) <= 2:
        return " ".join(words)
    return " ".join(words[:2])


_ARCHIVE_OFF = {"until": 0.0, "errs": 0}
_ARCHIVE_FICTION_RE = re.compile(r"\b(feature film|trailer|episode|season|drama|comedy|soap opera|music video)\b", re.I)


def archive_videos(q: str, n: int = 4) -> list[dict]:
    """V11.5 Internet Archive public-domain/open movies with soft cooldown circuit breaker."""
    if time.monotonic() < _ARCHIVE_OFF["until"]:
        return []
    clean_q = _clean_stock_query(q) or _clean(q, 60)
    if not clean_q:
        return []
    words = [w.lower() for w in clean_q.split() if len(w) > 2]
    queries = [clean_q]
    if len(words) > 2:
        queries.append(" ".join(words[:2]))
    docs = []
    for sq in queries:
        js = _get_json(
            "https://archive.org/advancedsearch.php",
            {"q": f"({sq}) AND mediatype:(movies)", "fl[]": ["identifier", "title", "creator", "licenseurl"],
             "rows": str(max(6, n * 3)), "output": "json"},
            timeout=10,
        )
        if js is None:
            _ARCHIVE_OFF["errs"] = _ARCHIVE_OFF.get("errs", 0) + 1
            if _ARCHIVE_OFF["errs"] >= 2:
                _ARCHIVE_OFF["until"] = time.monotonic() + 90
            return []
        _ARCHIVE_OFF["errs"] = 0
        docs = (js.get("response") or {}).get("docs") or []
        if docs:
            break
    out = []
    for doc in docs:
        if len(out) >= n:
            break
        ident = str(doc.get("identifier") or "")
        title = _clean(doc.get("title") or ident, 140)
        if not ident or CGI.search(title) or _ARCHIVE_FICTION_RE.search(title):
            continue
        tl = f"{title} {ident}".lower()
        if words and not any(w in tl for w in words):
            continue
        meta = _get_json(f"https://archive.org/metadata/{urllib.parse.quote(ident)}", timeout=10) or {}
        files = meta.get("files") or []
        picked = None
        for f in files:
            name = str(f.get("name") or "")
            fsize = int(f.get("size") or 0)
            if name.lower().endswith((".mp4", ".webm")) and 500_000 <= fsize <= MAX_BYTES:
                picked = (name, fsize, int(float(f.get("width") or 0)), int(float(f.get("height") or 0)), float(f.get("length") or 0))
                break
        if not picked:
            continue
        lic_u = str(doc.get("licenseurl") or ((meta.get("metadata") or {}).get("licenseurl") or ""))
        ok, lic, lic_url = licence_ok("", lic_u) if lic_u else (True, "Public domain", _LIC_URL["Public domain"])
        if lic_u and not ok:
            continue
        vurl = f"https://archive.org/download/{ident}/{urllib.parse.quote(picked[0])}"
        thumb = f"https://archive.org/services/img/{ident}"
        out.append(_cand(
            id=f"ia_{ident[:55]}", source="Archive", title=title,
            author=_clean(doc.get("creator") or "Internet Archive", 60),
            license=lic or "Public domain", license_url=lic_url or "https://archive.org/",
            page_url=f"https://archive.org/details/{ident}", url=vurl,
            width=picked[2] or 1280, height=picked[3] or 720, duration=picked[4],
            bytes=picked[1], preview_frames=[(None, thumb)],
        ))
    return out


# ── combined search (both engines) ───────────────────────────────────────────

def pexels_videos(q: str, n: int = 6) -> list[dict]:
    """V9.7 Pexels (Pexels License: free commercial use + modification, no attribution required). Single-shot,
    text-free 1080p-4K clips: exactly the clean shot units the storyboard keeps failing to find in YouTube CC.
    Picks the rendition with short side ~1080 (never 4K: 1/8 OCPU decode), with relaxed core query & 720p tier."""
    key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not key or not q:
        return []
    clean_q = _clean_stock_query(q) or _clean(q, 70)
    fallback_q = _stock_anchor_fallback(q)
    queries = list(dict.fromkeys([x for x in (clean_q, fallback_q) if x]))
    vids = []
    seen_ids = set()
    for sq in queries:
        try:
            r = _S.get("https://api.pexels.com/videos/search", headers={"Authorization": key},
                       params={"query": sq, "per_page": max(10, n * 2), "size": "medium"}, timeout=15)
            rows = r.json().get("videos", []) if r.status_code == 200 else []
            for v in rows:
                vid = v.get("id")
                if vid not in seen_ids:
                    seen_ids.add(vid)
                    vids.append(v)
            if len(vids) >= max(4, n):
                break
        except Exception:
            continue
    out_hd, out_720 = [], []
    for v in vids:
        files = [f for f in v.get("video_files") or [] if f.get("link") and f.get("width") and f.get("height")
                 and "mp4" in str(f.get("file_type", "mp4"))]
        if not (4 <= float(v.get("duration") or 0) <= 120):
            continue
        ok_hd = [f for f in files if 1000 <= min(f["width"], f["height"]) <= 1440]
        ok_720 = [f for f in files if 700 <= min(f["width"], f["height"]) < 1000 and max(f["width"], f["height"]) <= 2560]
        pick_pool, target_list = (ok_hd, out_hd) if ok_hd else ((ok_720, out_720) if ok_720 else ([], None))
        if not pick_pool or target_list is None:
            continue
        f = min(pick_pool, key=lambda f: abs(min(f["width"], f["height"]) - 1080))
        page = str(v.get("url") or "")
        title = re.sub(r"-\d+/?$", "", page.rstrip("/").split("/")[-1]).replace("-", " ")
        pics = [(None, p_.get("picture")) for p_ in (v.get("video_pictures") or []) if p_.get("picture")]
        target_list.append(_cand(id=f"px_{v.get('id')}", source="Pexels", title=title or clean_q,
                                 author=str((v.get("user") or {}).get("name") or "Pexels"), license="Pexels License",
                                 license_url="https://www.pexels.com/license/", page_url=page, url=f["link"],
                                 width=int(f["width"]), height=int(f["height"]), duration=float(v.get("duration") or 0),
                                 preview_frames=pics[::max(1, len(pics) // 5)][:5],
                                 tags=[str(t.get("name") if isinstance(t, dict) else t) for t in (v.get("tags") or [])]))
        if len(out_hd) >= n:
            break
    return (out_hd + out_720)[:n]


def pixabay_videos(q: str, n: int = 4) -> list[dict]:
    """V9.7 Pixabay (Pixabay Content License: free commercial use + modification, no attribution required)."""
    key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not key or not q:
        return []
    clean_q = _clean_stock_query(q) or _clean(q, 80)
    fallback_q = _stock_anchor_fallback(q)
    queries = list(dict.fromkeys([x for x in (clean_q, fallback_q) if x]))
    hits = []
    seen_ids = set()
    for sq in queries:
        try:
            r = _S.get("https://pixabay.com/api/videos/",
                       params={"key": key, "q": sq[:90], "per_page": max(10, n * 3), "video_type": "film",
                               "safesearch": "true", "order": "popular"}, timeout=15)
            rows = r.json().get("hits", []) if r.status_code == 200 else []
            for h in rows:
                hid = h.get("id")
                if hid not in seen_ids:
                    seen_ids.add(hid)
                    hits.append(h)
            if len(hits) >= max(4, n):
                break
        except Exception:
            continue
    out_hd, out_720 = [], []
    for h in hits:
        vs = h.get("videos") or {}
        dur = float(h.get("duration") or 0)
        if not (4 <= dur <= 120):
            continue
        pick_hd = next((vs[k] for k in ("large", "medium") if (vs.get(k) or {}).get("url")
                        and 1000 <= min(int(vs[k].get("width") or 0), int(vs[k].get("height") or 0)) <= 1440), None)
        pick_720 = None if pick_hd else next(
            (vs[k] for k in ("medium", "large", "small") if (vs.get(k) or {}).get("url")
             and 700 <= min(int(vs[k].get("width") or 0), int(vs[k].get("height") or 0)) < 1000), None
        )
        pick, target_list = (pick_hd, out_hd) if pick_hd else ((pick_720, out_720) if pick_720 else (None, None))
        if not pick or target_list is None:
            continue
        thumb = (vs.get("medium") or {}).get("thumbnail") or (vs.get("small") or {}).get("thumbnail") or ""
        target_list.append(_cand(id=f"pb_{h.get('id')}", source="Pixabay", title=str(h.get("tags") or clean_q),
                                 author=str(h.get("user") or "Pixabay"), license="Pixabay Content License",
                                 license_url="https://pixabay.com/service/license-summary/",
                                 page_url=str(h.get("pageURL") or ""), url=pick["url"], width=int(pick.get("width") or 0),
                                 height=int(pick.get("height") or 0), duration=dur,
                                 preview_frames=[(None, thumb)] if thumb else [],
                                 tags=[t.strip() for t in str(h.get("tags") or "").split(",") if t.strip()]))
        if len(out_hd) >= n:
            break
    return (out_hd + out_720)[:n]


def coverr_videos(q: str, n: int = 4) -> list[dict]:
    """V11.5 Coverr curated footage: drops sort='popular' bug so relevance wins + single-noun relaxation."""
    key = os.environ.get("COVERR_API_KEY", "").strip()
    if not key or not q:
        return []
    auth = key if key.startswith("Bearer") else f"Bearer {key}"
    clean_q = _clean_stock_query(q) or _clean(q, 80)
    words = [w for w in clean_q.split() if len(w) > 2]
    queries = [clean_q]
    if len(words) >= 2:
        queries.append(words[-1])  # head noun first (e.g. 'falcon' before 'peregrine')
        if words[0] != words[-1]:
            queries.append(words[0])
    hits = []
    seen_ids = set()
    q_words = {w.lower() for w in words}
    for sq in dict.fromkeys(x for x in queries if x):
        try:
            r = _S.get(
                "https://api.coverr.co/videos",
                headers={"Authorization": auth, "User-Agent": "Mozilla/5.0"},
                params={"query": sq[:80], "page": 0, "size": min(30, max(n * 4, 15)), "urls": "true"},
                timeout=15,
            )
            rows = r.json().get("hits", []) if r.status_code == 200 else []
            matched_any = False
            for it in rows:
                cid = it.get("id") or it.get("base_filename") or it.get("title")
                if cid and cid not in seen_ids:
                    seen_ids.add(cid)
                    hits.append(it)
                    if not q_words or any(w in str(it).lower() for w in q_words):
                        matched_any = True
            if matched_any:
                break
        except Exception:
            continue
    scored_out = []
    for it in hits:
        urls = it.get("urls") or {}
        vurl = ""
        if isinstance(urls, dict):
            for rk in ("1080p", "mp4", "hd", "4k", "2160p", "mp4_download"):
                val = urls.get(rk)
                if isinstance(val, str) and val.startswith("http"):
                    vurl = val
                    break
                if isinstance(val, dict):
                    vurl = next((str(val[s]) for s in ("1080p", "4k", "hd", "sd") if isinstance(val.get(s), str) and str(val[s]).startswith("http")), "")
                    if vurl:
                        break
        thumb = str(it.get("thumbnail") or it.get("poster") or "")
        if not vurl:
            continue
        dur = float(it.get("duration") or 0)
        if dur and not (4 <= dur <= 120):
            continue
        title = _clean(it.get("title") or it.get("base_filename") or clean_q, 140)
        desc = _clean(it.get("description") or "", 200)
        tags_list = [str(t) for t in (it.get("tags") or []) if t]
        if CGI.search(f"{title} {desc}"):
            continue
        meta_low = f"{title} {desc} {' '.join(tags_list)} {it.get('base_filename', '')}".lower()
        rel = sum(1 for w in q_words if w in meta_low)
        if q_words and rel == 0:
            continue  # filter unrelated Coverr popular noise (e.g. 'old man flipping pages' for 'falcon')
        scored_out.append((rel, _cand(
            id=f"cv_{it.get('id') or abs(hash(vurl))}", source="Coverr", title=title,
            author="Coverr", license="Coverr License", license_url="https://coverr.co/license",
            page_url=str(it.get("url") or vurl), url=vurl,
            width=int(it.get("max_width") or it.get("width") or 1920),
            height=int(it.get("max_height") or it.get("height") or 1080),
            duration=dur, preview_frames=[(None, thumb)] if thumb else [],
            tags=tags_list,
        )))
    scored_out.sort(key=lambda x: -x[0])
    return [c for _, c in scored_out[:n]]


def expand_web_angles(subject: str, narration: str = "", query: str = "", issue: str = "", n: int = 4) -> list[str]:
    """V11.5 generate n diverse, clean, camera-showable search angles spanning stock & institutional web archives."""
    q_clean = _clean_stock_query(query) or _clean(query, 60)
    s_clean = _clean_stock_query(subject) or _clean(subject, 50)
    base = [x for x in dict.fromkeys([q_clean, s_clean]) if x]
    try:
        from pipeline.gemini import GeminiClient
        import json as _json
        prompt = (
            f"Find {n} distinct REAL, FILMABLE stock/archival video or photo search queries (2-4 plain concrete nouns/verbs each) "
            f"showing THIS exact subject without repeating failed imagery.\n"
            f"Subject: {subject or query}\n"
            f"Narration: {narration[:180]}\n"
            f"Primary query: {query}\n"
            + (f"Previous clip FAILED because: {issue[:180]}\n" if issue else "")
            + "Cover varied framing: (1) tight close-up of the anatomy/part, (2) full-body/wide process in natural habitat or lab, "
              "(3) action moment/behavior, (4) clean 2-word stock tag query (NEVER DIY, backyard, tutorial, CGI, or screens).\n"
            'Return JSON array of strings ONLY: ["query 1", ...]'
        )
        raw = GeminiClient().generate_text(prompt, use_grounding=False, temperature=0.35, max_tokens=180)
        m = re.search(r"\[.*\]", str(raw or ""), re.S)
        arr = _json.loads(m.group(0)) if m else []
        if isinstance(arr, list):
            for it in arr:
                s = _clean(it, 60)
                if s and not CGI.search(s) and s.lower() not in {b.lower() for b in base}:
                    base.append(s)
    except Exception:
        pass
    # Deterministic multi-word fallback if LLM offline
    words = [w for w in re.findall(r"[A-Za-z]{3,}", f"{s_clean} {q_clean}".lower())
             if w not in _STOCK_FLUFF]
    if len(words) >= 2 and len(base) < n:
        pair = f"{words[0]} {words[-1]}"
        if pair.lower() not in {b.lower() for b in base}:
            base.append(pair)
    return base[: max(n + 2, 4)]


def search_all(subject: str, queries: list[str], niche: str = "", n_per: int = 4, ladder: dict | None = None) -> list[dict]:
    """Fan out by niche across verified stock + institutional archives (Commons, Pexels, Pixabay, Coverr, NASA, DVIDS, Archive, Europeana, ESO)."""
    lad = ladder or query_ladder(subject, queries)
    qs = list(dict.fromkeys([q for q in (queries or []) if q] + lad["archive"]))[:4]
    jobs = [(commons_videos, subject, qs, n_per * 2, lad)]
    if os.environ.get("FOOTAGE_STOCK", "1") == "1":   # PROJECT.md: licensed stock ranked ahead of YouTube
        for q in dict.fromkeys(([subject] if subject else []) + qs[:3]):
            if not q:
                continue
            jobs.append((pexels_videos, q, n_per + 2))
            jobs.append((pixabay_videos, q, n_per))
            jobs.append((coverr_videos, q, n_per))
    for q in qs[:2]:
        jobs.append((nasa_videos, q, n_per))
        jobs.append((dvids_videos, q, n_per))
        jobs.append((archive_videos, q, max(2, n_per - 1)))
        if niche in ("history", "mystery", "engineering", "general", ""):
            jobs.append((europeana_videos, q, n_per))
    if niche in ("space", "astronomy", "science"):
        jobs.append((djangoplicity_videos, qs[0], "ESO", 3))
    with ThreadPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(lambda j: _safe(j[0], *j[1:]), jobs))
    seen, out = set(), []
    for c in (x for r in res for x in r):
        if c["id"] not in seen and c["url"]:
            seen.add(c["id"])
            out.append(c)
    return out


_IMG_BAN_RE = re.compile(r"\b(logo|flag|icon|map|chart|diagram|graph|screenshot|portrait_of|statue|monument|bust|"
                         r"herbarium|specimen_sheet|stamp|coin|coat_of_arms|signature|vector)\b|\.svg(\?|$)", re.I)


def commons_images(q: str, n: int = 5) -> list[dict]:
    """Wikimedia Commons high-res photographic bitmaps (NC/ND/SA strictly rejected via licence_ok)."""
    if time.monotonic() < _COMMONS_OFF["until"]:
        return []
    clean_q = _clean_stock_query(q) or _clean(q, 80)
    if not clean_q:
        return []
    js = _get_json(
        _COMMONS,
        {"action": "query", "format": "json", "generator": "search",
         "gsrsearch": f"{clean_q} filetype:bitmap", "gsrnamespace": "6", "gsrlimit": str(max(10, n * 3)),
         "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
         "iiurlwidth": "1400",
         "iiextmetadatafilter": "LicenseShortName|LicenseUrl|Artist|Credit|ImageDescription"},
        timeout=12,
    )
    out = []
    for pg in (((js or {}).get("query") or {}).get("pages") or {}).values():
        if len(out) >= n:
            break
        ii = (pg.get("imageinfo") or [{}])[0]
        mime = str(ii.get("mime") or "").lower()
        if "image" not in mime or "svg" in mime or "gif" in mime:
            continue
        em = {k: (v or {}).get("value", "") for k, v in (ii.get("extmetadata") or {}).items()}
        ok, lic, lic_url = licence_ok(_clean(em.get("LicenseShortName"), 60), str(em.get("LicenseUrl") or ""))
        if not ok:
            continue
        title = _clean(str(pg.get("title") or "").replace("File:", ""), 140)
        u = str(ii.get("thumburl") or ii.get("url") or "").split("?")[0]
        if not u or _IMG_BAN_RE.search(f"{title} {u}"):
            continue
        w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
        if w and h and max(w, h) < 720:
            continue
        out.append(_cand(
            id=f"wmi_{pg.get('pageid')}", source="Wikimedia Commons", title=title,
            author=_clean(em.get("Artist") or em.get("Credit") or "Wikimedia Commons", 60),
            license=lic, license_url=lic_url, page_url=str(ii.get("descriptionurl") or u),
            url=u, thumb_url=u, width=w, height=h, preview_frames=[(None, u)],
        ))
    return out


def openverse_images(q: str, n: int = 5) -> list[dict]:
    """Openverse CC0 / CC-BY open photographic search (verified HTTP 200 on Oracle VM)."""
    clean_q = _clean_stock_query(q) or _clean(q, 80)
    if not clean_q:
        return []
    js = _get_json("https://api.openverse.org/v1/images/",
                   {"q": clean_q, "license": "cc0,by", "page_size": max(10, n * 3)}, timeout=12)
    out = []
    for it in (js or {}).get("results") or []:
        if len(out) >= n:
            break
        u = str(it.get("url") or "")
        th = str(it.get("thumbnail") or u)
        title = _clean(it.get("title") or clean_q, 140)
        if not u.startswith("http") or _IMG_BAN_RE.search(f"{title} {u}"):
            continue
        w, h = int(it.get("width") or 0), int(it.get("height") or 0)
        if w and h and max(w, h) < 720:
            continue
        lic_code = str(it.get("license") or "by").upper()
        lic_ver = str(it.get("license_version") or "4.0")
        lic_name = "CC0" if lic_code == "CC0" else f"CC BY {lic_ver}"
        out.append(_cand(
            id=f"ov_{str(it.get('id') or '')[:40]}", source="Openverse", title=title,
            author=_clean(it.get("creator") or "Openverse", 60),
            license=lic_name, license_url=str(it.get("license_url") or ""),
            page_url=str(it.get("foreign_landing_url") or u), url=u, thumb_url=th,
            width=w, height=h, preview_frames=[(None, th)],
        ))
    return out


def inaturalist_images(q: str, n: int = 5) -> list[dict]:
    """iNaturalist Research-Grade CC0 / CC-BY wildlife & biology photography (zero key, verified HTTP 200)."""
    clean_q = _clean_stock_query(q) or _clean(q, 80)
    if not clean_q:
        return []
    js = _get_json("https://api.inaturalist.org/v1/observations",
                   {"q": clean_q, "photos": "true", "quality_grade": "research",
                    "license": "cc0,cc-by", "per_page": max(8, n * 2)}, timeout=12)
    out = []
    for obs in (js or {}).get("results") or []:
        if len(out) >= n:
            break
        taxon = obs.get("taxon") or {}
        t_name = _clean(taxon.get("preferred_common_name") or taxon.get("name") or clean_q, 100)
        for ph in (obs.get("photos") or [])[:1]:
            sq_u = str(ph.get("url") or "")
            if not sq_u.startswith("http"):
                continue
            hi_u = re.sub(r"/(square|thumb|small)\.", "/large.", sq_u)
            med_u = re.sub(r"/(square|thumb)\.", "/medium.", sq_u)
            lc = str(ph.get("license_code") or "cc-by").lower()
            ok, lic, lic_url = licence_ok(lc)
            if not ok:
                continue
            out.append(_cand(
                id=f"inat_{ph.get('id') or obs.get('id')}", source="iNaturalist",
                title=f"{t_name} ({taxon.get('name', '')})".strip(),
                author=_clean(ph.get("attribution") or (obs.get("user") or {}).get("login") or "iNaturalist", 60),
                license=lic, license_url=lic_url, page_url=str(obs.get("uri") or hi_u),
                url=hi_u, thumb_url=med_u, width=1024, height=768, preview_frames=[(None, med_u)],
            ))
            break
    return out


def pexels_images(q: str, n: int = 5, orientation: str = "portrait") -> list[dict]:
    key = os.environ.get("PEXELS_API_KEY", "").strip()
    clean_q = _clean_stock_query(q) or _clean(q, 70)
    if not key or not clean_q:
        return []
    try:
        r = _S.get("https://api.pexels.com/v1/search", headers={"Authorization": key},
                   params={"query": clean_q, "per_page": max(8, n * 2), "orientation": orientation}, timeout=12)
        photos = r.json().get("photos", []) if r.status_code == 200 else []
    except Exception:
        return []
    out = []
    for p in photos:
        if len(out) >= n:
            break
        src = p.get("src") or {}
        u = str(src.get("large2x") or src.get("original") or src.get("large") or "")
        th = str(src.get("medium") or src.get("small") or u)
        alt = _clean(p.get("alt") or clean_q, 140)
        if not u or _IMG_BAN_RE.search(alt):
            continue
        out.append(_cand(
            id=f"pxi_{p.get('id')}", source="Pexels Photo", title=alt,
            author=_clean(p.get("photographer") or "Pexels", 60),
            license="Pexels License", license_url="https://www.pexels.com/license/",
            page_url=str(p.get("url") or u), url=u, thumb_url=th,
            width=int(p.get("width") or 0), height=int(p.get("height") or 0),
            preview_frames=[(None, th)],
        ))
    return out


def pixabay_images(q: str, n: int = 5) -> list[dict]:
    key = os.environ.get("PIXABAY_API_KEY", "").strip()
    clean_q = _clean_stock_query(q) or _clean(q, 70)
    if not key or not clean_q:
        return []
    try:
        r = _S.get("https://pixabay.com/api/",
                   params={"key": key, "q": clean_q, "image_type": "photo", "safesearch": "true",
                           "per_page": max(8, n * 2)}, timeout=12)
        hits = r.json().get("hits", []) if r.status_code == 200 else []
    except Exception:
        return []
    out = []
    for h in hits:
        if len(out) >= n:
            break
        u = str(h.get("largeImageURL") or h.get("fullHDURL") or "")
        th = str(h.get("webformatURL") or u)
        tags = _clean(h.get("tags") or clean_q, 140)
        if not u or _IMG_BAN_RE.search(tags):
            continue
        out.append(_cand(
            id=f"pbi_{h.get('id')}", source="Pixabay Photo", title=tags,
            author=_clean(h.get("user") or "Pixabay", 60),
            license="Pixabay Content License", license_url="https://pixabay.com/service/license-summary/",
            page_url=str(h.get("pageURL") or u), url=u, thumb_url=th,
            width=int(h.get("imageWidth") or 0), height=int(h.get("imageHeight") or 0),
            preview_frames=[(None, th)],
        ))
    return out


def search_open_images(query: str, subject: str = "", niche: str = "", n_per: int = 4,
                       exclude_urls: set[str] | None = None, orientation: str = "portrait") -> list[dict]:
    """V12 parallel free open-web & stock photo search across Wikimedia, Openverse, iNaturalist (bio only), Pexels, Pixabay."""
    q_primary = _clean_stock_query(query) or _clean(query, 80)
    q_anchor = _stock_anchor_fallback(query)
    q_subj = _stock_anchor_fallback(subject) or _clean_stock_query(subject)
    qs = list(dict.fromkeys([x for x in (q_primary, q_anchor, q_subj) if x]))
    if not qs:
        return []
    jobs = []
    for sq in qs[:2]:
        jobs.append((commons_images, sq, n_per))
        jobs.append((openverse_images, sq, n_per))
        jobs.append((pexels_images, sq, n_per, orientation))
        jobs.append((pixabay_images, sq, n_per))
    # Ensure short 2-noun query always reaches Commons & Openverse when 3-word query is narrow
    if q_anchor and q_anchor not in qs[:2]:
        jobs.append((commons_images, q_anchor, n_per))
        jobs.append((openverse_images, q_anchor, n_per))
    is_bio = niche.lower() in ("nature", "biology", "wildlife") or bool(re.search(
        r"\b(bird|falcon|shark|squid|octopus|whale|fish|insect|beetle|snake|frog|animal|species|bee|ant|spider|leaf|plant|coral)\b",
        f"{query} {subject}", re.I,
    ))
    if is_bio:
        jobs.append((inaturalist_images, qs[0], n_per))
        if len(qs) > 1:
            jobs.append((inaturalist_images, qs[1], n_per))
    with ThreadPoolExecutor(max_workers=5) as ex:
        res = list(ex.map(lambda j: _safe(j[0], *j[1:]), jobs))
    ex_set = exclude_urls or set()
    seen, out = set(), []
    for c in (x for r in res for x in r):
        u = c.get("url") or ""
        if u and u not in seen and u not in ex_set:
            seen.add(u)
            out.append(c)
    return out


_YT_ID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/watch\?.*?v=|ytm?://)([\w-]{11})")
_PB_ID_RE = re.compile(r"(?:pixabay\.com/(?:videos/|photos/)?(?:id-)?|cdn\.pixabay\.com/(?:video|photo)/[^/]+/[^/]+/[^/]+/|pb_)(\d{4,10})(?=[-/_.?]|$)", re.I)
_PX_ID_RE = re.compile(r"(?:pexels\.com/(?:video-files|videos|photo|photos)/[^/]*?-?|videos\.pexels\.com/video-files/|pxi?_)(\d{5,10})(?=[-/_.?]|$)", re.I)


def media_tokens(val: str) -> set[str]:
    """Canonical tokens (raw value + provider numeric/11-char IDs) so URLs vs IDs always match."""
    s = str(val or "").strip()
    if not s:
        return set()
    out = {s}
    if re.fullmatch(r"[\w-]{11}", s):
        out.add(f"yt:{s}")
    m = _YT_ID_RE.search(s)
    if m:
        out.update((m.group(1), f"yt:{m.group(1)}"))
    m = _PB_ID_RE.search(s)
    if m:
        out.update((f"pb_{m.group(1)}", f"pixabay:{m.group(1)}"))
    m = _PX_ID_RE.search(s)
    if m:
        out.update((f"px_{m.group(1)}", f"pxi_{m.group(1)}", f"pexels:{m.group(1)}"))
    return out


def is_used(cand_or_val, used_set: set[str] | None) -> bool:
    """Return True if any URL, page_url, or canonical provider ID overlaps used_set."""
    if not used_set:
        return False
    if isinstance(cand_or_val, dict):
        vals = (cand_or_val.get("id"), cand_or_val.get("url"), cand_or_val.get("video_url"), cand_or_val.get("page_url"))
    else:
        vals = (cand_or_val,)
    for v in vals:
        if v and (media_tokens(str(v)) & used_set):
            return True
    return False


def diverse_web_broll_scan(subject: str, narration: str, query: str, niche: str = "",
                           issue: str = "", exclude_ids: set[str] | None = None,
                           n_per: int = 4) -> tuple[list[str], list[dict]]:
    """V11 diverse multi-angle web + institutional archive scan for single-segment surgical replacement."""
    angles = expand_web_angles(subject or query, narration=narration, query=query, issue=issue, n=4)
    lad = query_ladder(subject or query, angles)
    cands = search_all(subject or query, angles, niche=niche, n_per=n_per, ladder=lad)
    ex = exclude_ids or set()
    if ex:
        cands = [c for c in cands if not is_used(c, ex)]
    return angles, cands


def _safe(fn, *a):
    try:
        return fn(*a) or []
    except Exception as e:
        print(f"[OpenSrc] {fn.__name__} failed: {e}")
        return []


# ── CLIP: contrastive scoring (positives vs confusers vs junk) ───────────────

JUNK = ["a person talking to the camera", "a presenter in a studio", "a title card with text", "a slide with text and charts",
        "a computer animation", "a cartoon illustration", "a logo on a plain background", "a dark blurry frame"]


def clip_contrast(images: list[bytes], positives: list[str], confusers: list[str] | None = None):
    """-> (pos[n], margin[n]) or None. margin = best positive - best(confuser|junk). margin<0 means the frame looks
    MORE like a bullet train than a maglev, or like a talking head: veto before Gemini ever sees it."""
    try:
        from pipeline import clip_rank
        iv = clip_rank.embed_images(images)
        neg = list(confusers or []) + JUNK
        tv = clip_rank.embed_texts(list(positives) + neg)
        if iv is None or tv is None:
            return None
        S = iv @ tv.T
        P = len(positives)
        pos, ng = S[:, :P].max(axis=1), S[:, P:].max(axis=1)
        return pos, pos - ng
    except Exception as e:
        print(f"[OpenSrc] CLIP contrast failed: {e}")
        return None


def prescreen(cands: list[dict], positives: list[str], confusers: list[str] | None = None,
              keep: int = 4, release_after: bool = False) -> list[dict]:
    """Rank candidates on remote preview frames (parallel fetch + 1 batched CLIP text/image pass)."""
    if not cands:
        return []
    with ThreadPoolExecutor(max_workers=4) as ex:
        all_ims = list(ex.map(lambda c: preview_images(c, 4), cands))
    flat_imgs, owners = [], []
    for ci, ims in enumerate(all_ims):
        for _, b in ims:
            flat_imgs.append(b)
            owners.append(ci)
    pos_max = [0.0] * len(cands)
    mar_max = [0.0] * len(cands)
    has_clip = [False] * len(cands)
    if flat_imgs:
        try:
            from pipeline import clip_rank
            iv = clip_rank.embed_images(flat_imgs)
            neg = list(confusers or []) + JUNK
            tv = clip_rank.embed_texts(list(positives) + neg) if iv is not None else None
            if iv is not None and tv is not None:
                S = iv @ tv.T
                P = len(positives)
                p_vec, m_vec = S[:, :P].max(axis=1), S[:, :P].max(axis=1) - S[:, P:].max(axis=1)
                for idx, ci in enumerate(owners):
                    pv, mv = float(p_vec[idx]), float(m_vec[idx])
                    if not has_clip[ci]:
                        pos_max[ci], mar_max[ci], has_clip[ci] = pv, mv, True
                    else:
                        if pv > pos_max[ci]:
                            pos_max[ci] = pv
                        if mv > mar_max[ci]:
                            mar_max[ci] = mv
        except Exception as e:
            print(f"[OpenSrc] batched prescreen note: {e}")
        finally:
            if release_after:
                try:
                    from pipeline import clip_rank
                    clip_rank.release()
                except Exception:
                    pass
    scored = []
    for ci, c in enumerate(cands):
        c["_clip"], c["_margin"] = pos_max[ci], mar_max[ci]
        scored.append(c)
    scored.sort(key=lambda c: -(c["_clip"] + 0.5 * min(0.0, c["_margin"])))
    good = [c for c in scored if c["_margin"] > 0] or scored
    return good[:keep]


# ── moment picking inside long videos (no extra Gemini calls) ────────────────

def caption_hint_times(vtt_url: str, words: set[str]) -> list[float]:
    """Times where the source's own narration names the subject (NASA/DVIDS .vtt, YouTube auto-subs):
    documentary narration describes what is on screen, so +-6 s around a hit is a strong prior."""
    if not vtt_url or not words:
        return []
    try:
        txt = _S.get(vtt_url, timeout=15).text[:400_000]
    except Exception:
        return []
    hits = []
    for m in re.finditer(r"(\d\d):(\d\d):(\d\d)[.,](\d{3}) -->[^\n]*\n(.*?)(?:\n\n|\Z)", txt, re.S):
        body = m.group(5).lower()
        if any(w in body for w in words):
            hits.append(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)))
    return hits


def select_keyframes(kfs: list[tuple[float, bytes]], texts: list[str], keep: int = 20, heat=None,
                     hints: list[float] | None = None, need_s: float = 3.0, confusers: list[str] | None = None):
    """Drop-in for yt_moments._clip_select. Adds: (1) shot runs from CLIP image-embedding continuity, one tile
    per run (contact sheet = 20 DIFFERENT shots, not 6 near-identical frames), (2) runs shorter than the line are
    demoted (the cut would cross a scene change), (3) junk/confuser margin veto, (4) caption-hint and heatmap bonus."""
    if len(kfs) <= keep:
        return kfs
    try:
        from pipeline import clip_rank
        iv = clip_rank.embed_images([b for _, b in kfs])
        tv = clip_rank.embed_texts(list(texts) + list(confusers or []) + JUNK)
    except Exception:
        iv = tv = None
    if iv is None or tv is None:
        step = len(kfs) / keep
        return [kfs[int(i * step)] for i in range(keep)]
    S = iv @ tv.T
    P = len(texts)
    pos, margin = S[:, :P].max(axis=1), S[:, :P].max(axis=1) - S[:, P:].max(axis=1)
    # shot runs: consecutive keyframes whose embeddings stay similar belong to one shot
    run_id, r = [0], 0
    for i in range(1, len(kfs)):
        if float(iv[i] @ iv[i - 1]) < 0.86:
            r += 1
        run_id.append(r)
    run_span = {}
    for i, rid in enumerate(run_id):
        t = kfs[i][0]
        a, b = run_span.get(rid, (t, t))
        run_span[rid] = (min(a, t), max(b, t))
    times = [t for t, _ in kfs]
    score = []
    for i, (t, _) in enumerate(kfs):
        a, b = run_span[run_id[i]]
        nxt = next((times[j] for j in range(i + 1, len(kfs)) if run_id[j] != run_id[i]), b + need_s)
        s = float(pos[i])
        s -= 0.04 if (nxt - t) < need_s else 0.0              # shot ends before the line does
        s -= 0.06 if float(margin[i]) < 0 else 0.0            # looks more like junk / a confuser
        if heat:
            s += 0.03 * max((hv for hs, he, hv in heat if hs - 1 <= t <= he + 1), default=0.0)
        if hints and any(abs(t - h) <= 6 for h in hints):
            s += 0.02
        score.append(s)
    best_per_run = {}
    for i, s in enumerate(score):
        rid = run_id[i]
        if rid not in best_per_run or s > score[best_per_run[rid]]:
            best_per_run[rid] = i
    order = sorted(best_per_run.values(), key=lambda i: -score[i])
    if len(order) < keep:  # few shots: fill with best remaining frames >= 2 s apart
        order += [i for i in sorted(range(len(kfs)), key=lambda i: -score[i]) if i not in order]
    chosen = []
    for i in order:
        if all(abs(kfs[i][0] - kfs[j][0]) >= 2.0 for j in chosen):
            chosen.append(i)
        if len(chosen) >= keep:
            break
    print(f"[OpenSrc] keyframes: {len(set(run_id))} shots in {len(kfs)} kf, kept {len(chosen)} (best {max(score):.3f})")
    return [kfs[i] for i in sorted(chosen, key=lambda i: kfs[i][0])]


# ── YouTube: storyboard pre-screen + section download (fewer, smaller downloads) ──

def yt_storyboard_frames(vid: str, ytdlp: list[str], proxy: str, max_tiles: int = 40) -> list[tuple[float, bytes]]:
    """YouTube storyboard sprites (format sb0..sb3, ~1 tile / 2-10 s) -> [(t, jpeg)] WITHOUT downloading video.
    One -J metadata call + 1-4 sprite images (~50-150 KB each)."""
    from PIL import Image
    try:
        info = json.loads(subprocess.run(ytdlp + ["--proxy", proxy, "-J", "--skip-download", "--no-warnings",
                                                  f"https://www.youtube.com/watch?v={vid}"],
                                         capture_output=True, text=True, timeout=90).stdout or "{}")
    except Exception:
        return []
    sbs = [f for f in info.get("formats") or [] if str(f.get("format_id", "")).startswith("sb") and f.get("fragments")]
    if not sbs:
        return []
    sb = max(sbs, key=lambda f: int(f.get("width") or 0))
    rows, cols = int(sb.get("rows") or 1), int(sb.get("columns") or 1)
    per = 1.0 / float(sb.get("fps") or 0.5)  # seconds per tile
    out, t0 = [], 0.0
    prox = {"http": proxy, "https": proxy}
    frags = sb["fragments"]
    step = max(1, len(frags) // 4)
    for k, fr in enumerate(frags):
        if k % step:
            t0 += float(fr.get("duration") or rows * cols * per)
            continue
        try:
            im = Image.open(io.BytesIO(requests.get(fr["url"], proxies=prox, timeout=20).content)).convert("RGB")
        except Exception:
            t0 += float(fr.get("duration") or rows * cols * per)
            continue
        tw, th = im.width // cols, im.height // rows
        for r_ in range(rows):
            for c_ in range(cols):
                t = t0 + (r_ * cols + c_) * per
                tile = im.crop((c_ * tw, r_ * th, (c_ + 1) * tw, (r_ + 1) * th))
                if tile.getextrema()[0][1] < 12:  # blank padding tile at the end
                    continue
                b = io.BytesIO()
                tile.save(b, "JPEG", quality=85)
                out.append((t, b.getvalue()))
        t0 += float(fr.get("duration") or rows * cols * per)
        if len(out) >= max_tiles:
            break
    return out[:max_tiles]


def yt_download_section(vid: str, start: float, end: float, ytdlp: list[str], proxy: str, out: str) -> bool:
    """Only the chosen window at 1080p (yt-dlp --download-sections uses ffmpeg range reads): ~5-20 MB not 150 MB."""
    try:
        subprocess.run(ytdlp + ["--proxy", proxy, "--no-playlist", "--no-warnings",
                                "--match-filter", "license*='Creative Commons'",
                                "-S", "vcodec:h264,res:1080,ext:mp4", "-f", "bv*[height>=720]/b[height>=720]",
                                "--download-sections", f"*{max(0, start):.1f}-{end:.1f}", "-o", out,
                                f"https://www.youtube.com/watch?v={vid}"], capture_output=True, text=True, timeout=240)
        return os.path.exists(out) and os.path.getsize(out) > 10_000
    except Exception:
        return False


# ── topic-footage feasibility census (phase1) ────────────────────────────────

def _words4(x: str) -> set[str]:
    return set(re.findall(r"[a-z]{4,}", str(x).lower()))


def footage_census(subject: str, shot_list: list[str], confusers: list[str] | None = None, niche: str = "",
                   need_clips: int = 6, need_shots: int = 3, release_after: bool = True) -> dict:
    """'Does real, licensable footage of THIS story exist?' Pooled HTTP/preview fetch + single CLIP pass."""
    shots = [x for x in shot_list if isinstance(x, str) and x.strip()][:4]
    lad = query_ladder(subject, shots)
    names = [subject] + lad["terms"]["aliases"][:3]
    subj_w = set().union(*(_words4(x) for x in names))
    cands = search_all(subject, [subject] + lad["archive"][:1], niche=niche, n_per=4, ladder=lad)
    on = [c for c in cands if subj_w & _words4(f"{c['title']} {' '.join(map(str, c['tags']))}")
          or (c["source"] == "Wikimedia Commons" and lad["commons_cats"])][:12]
    with ThreadPoolExecutor(max_workers=4) as ex:
        prev_lists = list(ex.map(lambda c: preview_images(c, 4), on))
    imgs, owner = [], []
    for k, pl in enumerate(prev_lists):
        for _, b in pl:
            imgs.append(b)
            owner.append(k)
    shot_hit = [False] * len(shots)
    good = set(range(len(on)))
    try:
        from pipeline import clip_rank
        iv = clip_rank.embed_images(imgs) if imgs else None
        texts = names[:2] + shots + list(confusers or []) + JUNK
        tv = clip_rank.embed_texts(texts) if iv is not None else None
    except Exception:
        iv = tv = None
    if iv is not None and tv is not None:
        S = iv @ tv.T
        nN, nS = len(names[:2]), len(shots)
        subj, shot_s, neg = S[:, :nN].max(axis=1), S[:, nN:nN + nS], S[:, nN + nS:].max(axis=1)
        good = {owner[i] for i in range(len(imgs)) if subj[i] > neg[i]}
        for j, sh in enumerate(shots):
            specific = len(_words4(sh) - subj_w) >= 2   # the shot adds an ACTION/angle beyond the subject
            for i in range(len(imgs)):
                if owner[i] in good and shot_s[i, j] > neg[i] and (not specific or shot_s[i, j] >= subj[i] - 0.005):
                    shot_hit[j] = True
                    break
        if release_after:
            try:
                clip_rank.release()
            except Exception:
                pass
    else:  # no CLIP: fall back to text evidence only
        for j, sh in enumerate(shots):
            extra = _words4(sh) - subj_w
            shot_hit[j] = any(not extra or extra & _words4(f"{c['title']} {' '.join(map(str, c['tags']))}") for c in on)
    yt, yt_titles, yt_full, yt_rows = 0, [], 0, []
    if os.environ.get("FEAS_YT", "1") == "1":
        try:
            from pipeline import yt_moments as ym
            if ym._proxy_alive() and not ym.yt_blocked():
                spec = max(shots, key=lambda x: len(_words4(x) - subj_w), default="")
                seen_yt = set()
                for q in dict.fromkeys([subject, spec]):
                    for r in ym._search(q, 12) if q else []:
                        if r.get("id") and r["id"] not in seen_yt:
                            seen_yt.add(r["id"])
                            yt_rows.append(r)
                        if subj_w & ym._stems(r["title"]) and not ym._BAN.search(r["title"]) and not ym._STOCK.search(r["title"]) \
                                and 12 <= r["duration"] <= 1500 and r["title"] not in yt_titles:
                            yt_titles.append(r["title"])
                            try:  # V10.11: titles that name the WHOLE subject (not just one of its words)
                                from pipeline.footage_first import subject_hit as _sh
                                yt_full += 1 if any(_sh(n, r["title"]) for n in names[:3]) else 0
                            except Exception:
                                pass
                            for j, sh in enumerate(shots):  # title evidence for the specific angle
                                if (_words4(sh) - subj_w) and (_words4(sh) - subj_w) <= ym._stems(r["title"]) | _words4(r["title"]):
                                    shot_hit[j] = True
                yt = len(yt_titles)
        except Exception:
            pass
    origins = {on[k]["source"] for k in good} | ({"YouTube CC"} if yt else set())
    clips = len(good) + 2 * min(yt_full, 4) + min(yt - yt_full, 2)
    n_shots = sum(shot_hit)
    ok = clips >= need_clips and n_shots >= min(need_shots, len(shots)) and len(origins) >= 2
    print(f"[Census] '{subject}': open={len(good)}/{len(on)} yt_cc={yt} (whole-subject {yt_full}) shots={n_shots}/{len(shots)} "
          f"origins={sorted(origins)} -> {'OK' if ok else 'THIN'}")
    return {"ok": ok, "clips": clips, "shots_covered": n_shots, "sources": sorted(origins), "yt_cc": yt, "yt_full": yt_full,
            "shot_hits": dict(zip(shots, shot_hit)),
            "_prefetch": {"subject": subject.lower(), "cands": cands, "ladder": lad, "yt_rows": yt_rows},
            "detail": [{"source": on[k]["source"], "title": on[k]["title"][:60], "page": on[k]["page_url"]} for k in sorted(good)][:8]}
