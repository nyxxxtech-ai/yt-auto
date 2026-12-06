
import gc
import json
import shutil
import os
import re
import random
import subprocess
import time
import urllib.parse
import requests

_REJECTED_WIKI_IMAGE_URLS: set[str] = set()
_YOUTUBE_DL_CONSECUTIVE_FAILS: int = 0
_YOUTUBE_DL_DISABLED: bool = False
_WIKIMEDIA_COOLDOWN_UNTIL: float = 0.0
_BLOCKED_MEDIA_HOSTS: set[str] = set()
_BIO_SUPPLEMENTARY_BAN: tuple[str, ...] = (
    "ppat.", "pone.", "pbio.", "cell-trafficking", "lymph-nodes",
    "infected-cell", "fluorescence-microscopy", "sarcomere", "synapse",
)


def _save_broll_source_meta(segment_index: int, source_label: str, source_url: str = "") -> None:
    """Persist lightweight archival provenance for on-screen Vox citation badge."""
    try:
        os.makedirs("output", exist_ok=True)
        with open(f"output/broll_{segment_index}_source.json", "w") as sf:
            json.dump({"source_label": source_label, "url": source_url}, sf)
    except Exception:
        pass


def is_youtube_dl_disabled() -> bool:
    """True once runner transport fails consecutively so B-roll pivots straight to direct archives."""
    return _YOUTUBE_DL_DISABLED


def _note_youtube_result(transport_worked: bool) -> None:
    global _YOUTUBE_DL_CONSECUTIVE_FAILS, _YOUTUBE_DL_DISABLED
    if transport_worked:
        _YOUTUBE_DL_CONSECUTIVE_FAILS = 0
        _YOUTUBE_DL_DISABLED = False
        return
    _YOUTUBE_DL_CONSECUTIVE_FAILS += 1
    if _YOUTUBE_DL_CONSECUTIVE_FAILS >= 2 and not _YOUTUBE_DL_DISABLED:
        _YOUTUBE_DL_DISABLED = True
        print("[B-roll] YouTube transport blocked on this runner (>=2 clean failures); pivoting remaining segments to Pexels/Pixabay/Wikimedia/Archive.")

BANNED_IMAGE_PATTERNS = [
    "diagram", "drawing", "chart", "graph", "formula", "symbol", "icon", "logo", "flag",
    "schematic", "sketch", "map_", "plan_", "table", "plot", "spectrum", "curves",
    "render_3d_arrow", "arrows", "vector", "infographic", "illustration", "cartoon",
    "locator_map", "location_map", "blank", "phylogen", "cladogram", "taxonomy",
    "classification", "tree", "pterygota", "neoptera", "paleoptera", "hierarchy",
    "structure", "systematics", "evolutionary", "schema", "graphical", "poster",
    "infograph", "slide", "presentation", "figure_", "fig_", "plate_", "model_",
    "screenshot", "screen_shot", "screencap", "screengrab", "cookie", "notice",
    "popup", "dialog", "browser", "webpage", "website", "software", "interface",
    "user_interface", "gui_", "window_", "desktop_capture", "app_store", "software_window",
    "consent", "gdpr", "settings_cookie", "cookie_notice", "settings_dialog",
    "3d-balls", "unit-cell", "unit_cell", "ball-and-stick", "chemical_structure",
    "molecular_model", "crystal_structure", "lewis_structure", "dispersive",
    "sex_toy", "sex toy", "vibrator", "dildo", "erotic", "nsfw", "fetish", "nude",
]

def _validate_and_normalize_image(img_path: str) -> bool:
    """Validates image with PIL, converts to standard 8-bit RGB JPEG, caps dimensions to 2560px, returns True if valid."""
    try:
        from PIL import Image
        import numpy as np
        if not os.path.exists(img_path) or os.path.getsize(img_path) < 1000:
            return False
        with Image.open(img_path) as im:
            im.verify()
        with Image.open(img_path) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                alpha_arr = np.array(im.convert("RGBA"))[:, :, 3]
                trans_ratio = float(np.mean(alpha_arr < 32))
                if trans_ratio > 0.25:
                    print(f"[B-roll] Image rejected as transparent cutout/diagram PNG (trans={trans_ratio:.1%}).")
                    return False
            im = im.convert("RGB")
            w, h = im.size
            # Reject tiny thumbnails that pixelate heavily when scaled up or punched into 1080p/1920p
            if max(w, h) < 720 or min(w, h) < 420:
                print(f"[B-roll] Image rejected as too low-resolution ({w}x{h} < 720px).")
                return False
            if max(w, h) > 2560:
                scale = 2560 / max(w, h)
                im = im.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)

            # 1-3. Fast uint8 luminance + compact 720px OCR checks (cuts 160 MB RAM arrays & 12x OCR CPU)
            ocr_im = im.copy()
            if max(ocr_im.size) > 720:
                ocr_im.thumbnail((720, 720), Image.Resampling.BILINEAR)
            gray = np.asarray(ocr_im.convert("L"), dtype=np.uint8)
            ch, cw = gray.shape
            center_crop = gray[int(ch*0.25):int(ch*0.75), int(cw*0.15):int(cw*0.85)]
            black_void_ratio = float(np.mean(gray < 10))
            if float(np.mean(center_crop)) < 18.0 or float(np.std(center_crop)) < 14.0 or black_void_ratio > 0.55:
                print(f"[B-roll] Image rejected as blank/CAD-void frame (mean={float(np.mean(center_crop)):.1f}, std={float(np.std(center_crop)):.1f}, black_void={black_void_ratio:.1%}).")
                return False

            arr = np.asarray(ocr_im, dtype=np.uint8)
            mx = np.max(arr, axis=2)
            mn = np.min(arr, axis=2)
            paper_ratio = float(np.mean((mn > 170) & ((mx - mn) < 20)))
            _ocr_txt = None
            def _get_ocr():
                nonlocal _ocr_txt
                if _ocr_txt is None:
                    import pytesseract
                    _ocr_txt = pytesseract.image_to_string(ocr_im, config="--oem 1 --psm 6", timeout=3).lower()
                return _ocr_txt
            if paper_ratio > 0.35:
                try:
                    words = re.findall(r'\b[a-z]{3,}\b', _get_ocr())
                    if len(words) >= 3 or paper_ratio > 0.65:
                        print(f"[B-roll] Image rejected as scientific diagram/paper slide (paper_ratio={paper_ratio:.1%}, words={len(words)}).")
                        return False
                except Exception:
                    if paper_ratio > 0.60:
                        print(f"[B-roll] Image rejected as scientific diagram/white plate (paper_ratio={paper_ratio:.1%}).")
                        return False

            try:
                dialog_txt = _get_ocr()
                ui_tokens = {"cookie", "cookies", "settings", "privacy", "consent", "gdpr", "accept", "decline", "terms", "browser", "dialog", "wikipedia.org", "en.m.wikipedia", "confirm", "preferences", "opt-out", "sign in", "login", "password", "username", "account", "click here", "webpage", "website", "http", "https", "url", "www."}
                found_ui = [tok for tok in ui_tokens if re.search(r'\b' + re.escape(tok) + r'\b', dialog_txt)]
                if len(found_ui) >= 2 or any(k in dialog_txt for k in ["cookie notice", "settings cookie", "en.m.wikipedia", "wikipedia.org wants to", "accept all cookies"]):
                    print(f"[B-roll] Image rejected as software/browser UI/cookie dialog (found tokens: {found_ui}).")
                    return False
            except Exception:
                pass

            im.save(img_path, "JPEG", quality=95)
        return True
    except Exception as e:
        print(f"[B-roll] Image validation/normalization failed for {img_path}: {e}")
        if os.path.exists(img_path):
            try:
                os.remove(img_path)
            except Exception:
                pass
        return False

def _verify_image_file_with_vision(img_path: str, narration: str, query: str = "", topic: str = "") -> tuple[bool, str]:
    """
    Validates a still image against narration and topic using Gemini Vision.
    Strictly catches corporate office buildings, sea creatures when discussing
    chips/physics, solar panels, irrelevant street scenes, portraits, etc.
    """
    if not narration or not os.path.exists(img_path) or os.path.getsize(img_path) < 1000:
        return True, "No narration or file missing"
    if os.environ.get("BYPASS_VISION_MATCH") == "1":
        return True, "Vision match bypassed"
    try:
        with open(img_path, "rb") as f:
            img_bytes = f.read()
        from pipeline.vision_match import verify_video_frames
        return verify_video_frames([img_bytes], narration=narration, query=query, topic=topic)
    except Exception as e:
        print(f"[B-roll] Image vision check exception: {e}")
        return False, f"Vision check exception ({e}) - strictly rejecting candidate"

def _wikipedia_hd_image(query: str, img_path: str, used_urls: set[str] | None = None, topic: str = "", narration: str = "") -> bool:
    """
    Fetches official high-resolution authentic photograph/micrograph of entity from Wikipedia/Wikimedia.
    Enforces strict topic/query relevance, rejects 2D diagrams/charts/flags, office buildings, and prevents duplicate reuse.
    """
    try:
        STOPLIST = {
            "footage", "real", "authentic", "documentary", "megaproject", "construction", "colossal", "machinery",
            "what", "inside", "secret", "incredible", "shocking", "4k", "1080p", "hd", "video", "broll", "clip",
            "the", "and", "for", "with", "this", "that", "from", "into", "over", "under", "about", "scene", "view",
            "why", "how", "when", "where", "does", "did", "can", "could", "would", "should", "you", "your",
            "making", "makes", "make", "hitting", "hit", "putting", "puts", "creating", "create", "turned", "turns",
            "toy", "test", "way", "using", "instant", "instantly", "sudden", "suddenly", "like",
        }
        _clean_q_s = _sanitize_broll_query(query)
        _clean_t_s = _sanitize_broll_query(topic) if topic else ""
        query_words = [w.lower() for w in re.sub(r'[^a-zA-Z0-9\s]', '', _clean_q_s).split() if len(w) > 2 and w.lower() not in STOPLIST]
        topic_words = [w.lower() for w in re.sub(r'[^a-zA-Z0-9\s]', '', _clean_t_s).split() if len(w) > 2 and w.lower() not in STOPLIST] if _clean_t_s else []
        anchor_words = set(query_words + topic_words)
        if not anchor_words:
            return False

        search_terms = []
        if query_words:
            search_terms.append(" ".join(query_words[:4]))
            if len(query_words) >= 3:
                search_terms.append(" ".join(query_words[-2:]))
            if len(query_words) >= 2:
                search_terms.append(" ".join(query_words[:2]))
        if topic_words:
            search_terms.append(" ".join(topic_words[:3]))
            if len(topic_words) >= 2:
                search_terms.append(" ".join(topic_words[:2]))
        search_terms = list(dict.fromkeys(t for t in search_terms if t))

        try:
            from pipeline.open_sources import UA as _OSRC_UA
        except Exception:
            _OSRC_UA = "yt-auto-bot/2.0 (https://github.com/nyxxxtech-ai/yt-auto)"
        headers = {"User-Agent": _OSRC_UA}

        IRRELEVANT_PATTERNS = [
            "headquarters", "corporate_office", "office_building", "campus", "exterior",
            "statue", "monument", "bust_of", "portrait_of", "tomb", "gravesite",
            "portrait", "bust", "quadrangle", "colonnade", "hallway", "corridor",
            "library_building", "university_hall", "sepia", "carte_de_visite",
            "monk", "saint", "religious_icon", "cleric", "fresco_of", "icon_of",
            "elevator", "lift", "stairwell", "staircase", "evacuation_plan", "fire_exit",
            "emergency_exit", "rubber_glove", "medical_glove",
            "screenshot", "dialog", "cookie", "popup", "browser", "webpage", "website",
            "software", "interface", "settings", "terms_of_service", "gdpr",
            "user_interface", "app_store", "screengrab", "screencap",
            "refrigerator_inside", "kitchen_appliance", "washing_machine", "bacon",
            "air_conditioner", "air conditioner", "ac_units", "chrysler", "appliance", "boiler",
            "sewing", "cabinet", "nara_-_17475", "kitchen_sink", "beaker_hotplate",
            "angry_bird", "catapult_game", "arcade_game", "board_game", "video_game", "plush",
        ]
        GENERIC_HOMONYM_PAGES = {
            "refrigerator", "freezer", "oven", "microwave", "washing machine",
            "dryer", "kitchen", "bacon", "rock", "dust", "water", "ice", "cloud",
            "beaker", "hot plate", "air conditioning", "chrysler",
        }
        q_top_lower = f"{query} {topic}".lower()
        generic_anchor_words = {"refrigerator", "machine", "device", "system", "chamber", "room", "table", "ground", "dust", "rock", "close", "water", "glass", "metal", "light", "wave", "cell", "shield", "vault"}
        specific_q_words = [w for w in query_words if w not in generic_anchor_words]
        is_bio_q = any(k in q_top_lower for k in ("cell", "dna", "virus", "bacteria", "immune", "tissue", "shrimp", "biology", "embryo", "microbe", "viper", "snake", "animal", "species"))

        def _is_valid_image(url: str, title: str = "") -> bool:
            if not url or not url.startswith("http"):
                return False
            if used_urls is not None and url in used_urls:
                return False
            if url in _REJECTED_WIKI_IMAGE_URLS:
                return False
            url_lower = url.lower()
            title_lower = title.lower()
            if not is_bio_q and any(bp in url_lower or bp in title_lower for bp in _BIO_SUPPLEMENTARY_BAN):
                return False
            if title_lower.replace("file:", "").strip() in GENERIC_HOMONYM_PAGES:
                return False
            if any(p in url_lower or p in title_lower for p in BANNED_IMAGE_PATTERNS):
                return False
            if any(p in title_lower or p in url_lower for p in IRRELEVANT_PATTERNS):
                if not any(k in q_top_lower for k in ["headquarters", "building", "statue", "monument", "portrait", "architecture", "biography"]):
                    return False
            if title_lower:
                t_words = set(re.sub(r'[^a-zA-Z0-9\s]', ' ', title_lower).split())
                if not (t_words & anchor_words):
                    return False
                # Disambiguate compound queries (e.g. 'dilution refrigerator' must NOT accept 'Refrigerator')
                if specific_q_words and not any(sw in title_lower for sw in specific_q_words):
                    if len(t_words & set(topic_words)) == 0:
                        return False
            return True

        vision_checks = 0

        def _try_wiki_thumb(thumb: str, title: str, log_prefix: str, ok_msg: str) -> bool:
            nonlocal vision_checks
            if not _is_valid_image(thumb, title):
                return False
            if narration and vision_checks >= 5:
                return False
            r_img = requests.get(thumb, headers=headers, timeout=12)
            if r_img.status_code != 200 or len(r_img.content) <= 10_000:
                return False
            with open(img_path, "wb") as f:
                f.write(r_img.content)
            if not _validate_and_normalize_image(img_path):
                _REJECTED_WIKI_IMAGE_URLS.add(thumb)
                return False
            if narration:
                vision_checks += 1
                is_v, v_reason = _verify_image_file_with_vision(img_path, narration=narration, query=query, topic=topic)
                if not is_v:
                    print(f"[B-roll] {log_prefix} '{title}' rejected by vision check: {v_reason}")
                    _REJECTED_WIKI_IMAGE_URLS.add(thumb)
                    if os.path.exists(img_path):
                        try:
                            os.remove(img_path)
                        except Exception:
                            pass
                    return False
            if used_urls is not None:
                used_urls.add(thumb)
            print(ok_msg)
            return True

        url_wiki = "https://en.wikipedia.org/w/api.php"
        url_comm = "https://commons.wikimedia.org/w/api.php"

        for st in search_terms:
            if narration and vision_checks >= 5:
                break
            # 1. Direct Wikipedia title match
            r = requests.get(url_wiki, params={
                "action": "query", "titles": st, "prop": "pageimages", "format": "json", "pithumbsize": 1920
            }, headers=headers, timeout=8)
            if r.status_code == 200:
                pages = r.json().get("query", {}).get("pages", {})
                for pid, pdata in pages.items():
                    if pid != "-1":
                        thumb = pdata.get("thumbnail", {}).get("source")
                        p_title = pdata.get("title", "")
                        if _try_wiki_thumb(thumb, p_title, "Wikipedia candidate", f"[B-roll] Fetched official Wikipedia HD photo for '{p_title}'."):
                            return True

            # 2. Wikipedia generator search
            r_gen = requests.get(url_wiki, params={
                "action": "query", "generator": "search", "gsrsearch": st, "gsrlimit": "6",
                "prop": "pageimages", "pithumbsize": 1920, "format": "json"
            }, headers=headers, timeout=8)
            if r_gen.status_code == 200:
                pages = r_gen.json().get("query", {}).get("pages", {})
                for pid, pdata in pages.items():
                    thumb = pdata.get("thumbnail", {}).get("source")
                    p_title = pdata.get("title", "")
                    if _try_wiki_thumb(thumb, p_title, "Wikipedia candidate", f"[B-roll] Fetched search-matched Wikipedia HD photo for '{p_title}'."):
                        return True

            # 3. Wikimedia Commons photo archive (gsrlimit 15, photos only)
            r_comm = requests.get(url_comm, params={
                "action": "query", "generator": "search", "gsrsearch": f"{st} -diagram -drawing -chart filetype:bitmap",
                "gsrnamespace": "6", "gsrlimit": "15", "prop": "imageinfo", "iiprop": "url|mime",
                "iiurlwidth": "1920", "format": "json"
            }, headers=headers, timeout=8)
            if r_comm.status_code == 200:
                pages = r_comm.json().get("query", {}).get("pages", {})
                for pid, pdata in pages.items():
                    ii_list = pdata.get("imageinfo", [])
                    if not ii_list:
                        continue
                    ii = ii_list[0]
                    thumb = ii.get("thumburl") or ii.get("url")
                    f_title = pdata.get("title", "")
                    if _try_wiki_thumb(thumb, f_title, "Commons candidate", f"[B-roll] Fetched authentic Commons archive photo for '{f_title}'."):
                        return True
    except Exception as e:
        print(f"[B-roll] Authentic HD photo fetch note: {e}")
    if os.path.exists(img_path):
        try:
            os.remove(img_path)
        except Exception:
            pass
    return False

def _get_ytdlp_bin() -> list[str]:
    import shutil, sys
    for p in ["/opt/yt-auto-fleet/venv/bin/yt-dlp", "/usr/local/bin/yt-dlp", "/mnt/g/yt-auto-fleet/venv/bin/yt-dlp", "/home/manveer2/venv_yt_auto/bin/yt-dlp"]:
        if os.path.exists(p) and os.access(p, os.X_OK):
            return [p]
    bin_path = shutil.which("yt-dlp")
    if bin_path:
        return [bin_path]
    return [sys.executable, "-m", "yt_dlp"]

import socket
socket.setdefaulttimeout(15.0)
import os
import re
import random
import requests
import urllib.parse
import subprocess
import time
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pipeline.config import PEXELS_API_KEY, PIXABAY_API_KEY, COVERR_API_KEY, NASA_API_KEY, KLIPY_API_KEY, NASA_BROLL_ENABLED, GEMINI_API_BASE, GEMINI_FLASH



SPACE_KEYWORDS = {
    "space", "nasa", "planet", "planetary", "galaxy", "galaxies", "telescope",
    "orbit", "orbital", "astronomy", "astrophysics", "cosmos", "cosmic", "rocket", "rockets",
    "satellite", "satellites", "mars", "moon", "lunar", "solar system", "interstellar",
    "nebula", "black hole", "supernova", "asteroid", "comet", "exoplanet", "exoplanets",
    "spacecraft", "astronaut", "astronauts", "esa", "jwst", "hubble", "pulsar", "quasar",
    "deep space", "space station", "iss", "artemis", "apollo", "voyager",
    "cosmology", "meteorite", "meteor", "alien planet", "milky way", "spacex", "propulsion",
    "reentry", "launch vehicle", "booster", "constellation", "orbital mechanics"
}


def is_space_topic(query: str = "", topic: str = "", channel: str = "") -> bool:
    """Returns True ONLY if query, topic, or channel is genuinely related to space/astronomy."""
    if channel in ["space", "astronomy", "astrophysics"]:
        return True
    combined = f"{query or ''} {topic or ''}".lower()
    return any(re.search(r'\b' + re.escape(w) + r'\b', combined) for w in SPACE_KEYWORDS)


def _nasa_params(query: str, media_type: str, page_size: int) -> dict:
    clean_q = re.sub(r"[^\w\s-]", " ", query or "")
    words = [w for w in clean_q.split() if w.lower() not in {"the", "a", "an", "and", "or", "to", "in", "of", "for", "with", "on", "at", "by", "from", "4k", "hd", "real", "footage", "clip"}]
    clean_q = " ".join(words[:4]).strip()
    return {
        "q": clean_q,
        "media_type": media_type,
        "page_size": page_size,
    }


def _walk_urls(obj) -> list[str]:
    urls: list[str] = []
    if isinstance(obj, dict):
        for value in obj.values():
            urls.extend(_walk_urls(value))
    elif isinstance(obj, list):
        for value in obj:
            urls.extend(_walk_urls(value))
    elif isinstance(obj, str) and obj.startswith("http"):
        urls.append(obj)
    return urls


def _pick_klipy_urls(item: dict) -> tuple[str | None, str | None]:
    urls = _walk_urls(item)
    video_url = None
    thumb_url = None
    for ext in (".mp4", ".webm", ".gif"):
        video_url = next((u for u in urls if ext in u.lower()), None)
        if video_url:
            break
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        thumb_url = next((u for u in urls if ext in u.lower()), None)
        if thumb_url:
            break
    if not thumb_url:
        thumb_url = video_url
    return video_url, thumb_url


def _klipy_candidates(query: str, n: int = 4) -> list[dict]:
    if not KLIPY_API_KEY:
        return []
    try:
        r = requests.get(
            f"https://api.klipy.com/api/v1/{KLIPY_API_KEY}/gifs/search",
            params={"q": query, "per_page": max(8, n), "rating": "pg-13", "locale": "en_US"},
            headers={"User-Agent": "yt-auto/1.0"},
            timeout=25,
        )
        r.raise_for_status()
        data = r.json()
        items = data.get("data") or data.get("results") or data.get("gifs") or []
        if isinstance(items, dict):
            items = list(items.values())
        candidates = []
        for item in items:
            if not isinstance(item, dict):
                continue
            video_url, thumb_url = _pick_klipy_urls(item)
            if video_url and thumb_url:
                candidates.append({
                    "video_url": video_url,
                    "thumb_url": thumb_url,
                    "source": "Klipy"
                })
            if len(candidates) >= n:
                break
        return candidates
    except Exception as e:
        print(f"[B-roll] Klipy search failed for '{query}': {e}")
        return []


def _klipy_video(query: str) -> str | None:
    candidates = _klipy_candidates(query, n=1)
    return candidates[0]["video_url"] if candidates else None


# ── Source 1: Pexels Candidates ──────────────────────────────────────────────

def _pexels_candidates(query: str, orientation: str, n: int = 8) -> list[dict]:
    if not PEXELS_API_KEY:
        return []
    try:
        r = requests.get(
            "https://api.pexels.com/videos/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={
                "query": query,
                "per_page": min(80, max(n * 4, 20)),
                "orientation": orientation,
            },
            timeout=25,
        )
        r.raise_for_status()
        videos = r.json().get("videos", [])
        candidates = []
        for video in videos:
            image_url = video.get("image")
            video_files = [f for f in video.get("video_files", []) if f.get("link")]
            if image_url and video_files:
                # Prefer crisp Full HD (1080p) matching output canvas; avoid huge 4K downloads unless only option
                target_w = 1080 if orientation == "portrait" else 1920
                hd_1080 = [f for f in video_files if 1080 <= f.get("width", 0) <= 2160]
                if hd_1080:
                    hd_1080.sort(key=lambda f: abs(f.get("width", 0) - target_w))
                    chosen_vf = hd_1080[0]
                else:
                    video_files.sort(key=lambda f: f.get("width", 0), reverse=True)
                    chosen_vf = video_files[0]
                v_page_url = video.get("url", "")
                slug = v_page_url.rstrip("/").split("/")[-1]
                slug_clean = re.sub(r'-\d+$', '', slug).replace("-", " ")
                
                tags_list = []
                for t in video.get("tags", []):
                    if isinstance(t, dict):
                        tags_list.append(t.get("name", ""))
                    elif isinstance(t, str):
                        tags_list.append(t)

                _user_obj = video.get("user") or {}
                _uploader = str(_user_obj.get("name") or "").strip() if isinstance(_user_obj, dict) else ""
                candidates.append({
                    "video_url": chosen_vf["link"],
                    "width": chosen_vf.get("width"),
                    "height": chosen_vf.get("height"),
                    "thumb_url": image_url,
                    # V6.1: frames across the clip so vision judges the clip, not just its poster frame
                    "preview_pics": [p.get("picture") for p in (video.get("video_pictures") or []) if p.get("picture")],
                    "duration": video.get("duration"),
                    "page_url": v_page_url,
                    "title": slug_clean,
                    "tags": tags_list,
                    "author": _uploader,
                    "uploader_name": _uploader or "Pexels",
                    "source": "Pexels"
                })
        return candidates
    except Exception as e:
        print(f"[B-roll] Pexels search failed for '{query}': {e}")
        return []


# ── Source 2: Pixabay ────────────────────────────────────────────────────────

def _pixabay_video(query: str) -> str | None:
    if not PIXABAY_API_KEY:
        return None
    clean_q = _sanitize_broll_query(query)[:80]
    if not clean_q:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            params={
                "key": PIXABAY_API_KEY,
                "q": clean_q,
                "per_page": min(50, max(3 * 3, 10)),
                "order": "popular",
                "safesearch": "true",
                "min_width": 1920
            },
            timeout=30,
        )
        r.raise_for_status()
        hits = r.json().get("hits", [])
        if not hits:
            return None
        videos_data = hits[0].get("videos", {})
        for size in ["large", "medium", "small", "tiny"]:
            url = videos_data.get(size, {}).get("url")
            if url:
                return url
        return None
    except Exception as e:
        print(f"[B-roll] Pixabay failed for '{clean_q}': {e}")
        return None


# ── Source 3: Coverr (cinematic, high quality) ───────────────────────────────

def _extract_coverr_stream(item: dict) -> tuple[str | None, int, int]:
    urls = item.get("urls", {})
    if not isinstance(urls, dict) or not urls:
        return None, 0, 0
    is_vert = item.get("is_vertical", False)
    w = item.get("max_width") or item.get("width") or (1080 if is_vert else 1920)
    h = item.get("max_height") or item.get("height") or (1920 if is_vert else 1080)
    for k in ["4k", "2160p", "1080p", "hd", "mp4_download", "mp4"]:
        val = urls.get(k)
        if isinstance(val, str) and val.startswith("http"):
            return val, w, h
        elif isinstance(val, dict):
            for res_k in ["4k", "2160p", "1080p", "hd", "sd"]:
                res_url = val.get(res_k)
                if isinstance(res_url, str) and res_url.startswith("http"):
                    return res_url, w, h
    return None, 0, 0


def _coverr_video(query: str, orientation: str = "landscape") -> str | None:
    if not COVERR_API_KEY:
        return None
    try:
        cands = _coverr_candidates(query, orientation=orientation, n=1)
        if cands:
            return cands[0]["video_url"]
        return None
    except Exception as e:
        print(f"[B-roll] Coverr failed for '{query}': {e}")
        return None


def _coverr_candidates(query: str, orientation: str = "landscape", n: int = 4) -> list[dict]:
    if not COVERR_API_KEY:
        return []
    try:
        from pipeline import open_sources as _osrc
        raw_cands = _osrc.coverr_videos(_sanitize_broll_query(query) or query, n=max(n, 4))
        is_port = (orientation == "portrait")
        out = []
        for c in raw_cands:
            u = c.get("url") or c.get("video_url")
            th = c.get("thumb_url")
            w = int(c.get("width") or 1920)
            h = int(c.get("height") or 1080)
            if u and th:
                out.append({
                    "video_url": u,
                    "thumb_url": th,
                    "is_vertical": h > w,
                    "source": "Coverr",
                    "title": c.get("title", query),
                    "tags": c.get("tags", []),
                    "width": w,
                    "height": h,
                    "duration": float(c.get("duration") or 0.0),
                })
        out.sort(key=lambda x: (x["is_vertical"] == is_port, x["width"]), reverse=True)
        return out[:n]
    except Exception as e:
        print(f"[B-roll] Coverr candidates search failed for '{query}': {e}")
        return []


def _pixabay_candidates(query: str, n: int = 4) -> list[dict]:
    if not PIXABAY_API_KEY:
        return []
    clean_q = _sanitize_broll_query(query)[:80]
    if not clean_q:
        return []
    try:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            params={
                "key": PIXABAY_API_KEY,
                "q": clean_q,
                "per_page": min(50, max(n * 4, 15)),
                "order": "popular",
                "safesearch": "true",
                "video_type": "film",  # V9.21: real footage only (Pixabay "animation" = CGI the judge rejects)
            },
            timeout=25,
        )
        r.raise_for_status()
        hits = r.json().get("hits", [])
        candidates = []
        for item in hits:
            videos_data = item.get("videos", {})
            sized = [
                (s, videos_data.get(s, {}))
                for s in ("medium", "large", "small", "tiny")
                if videos_data.get(s, {}).get("url")
            ]
            chosen_v = None
            for _, vobj in sized:
                vw = int(vobj.get("width") or 0)
                vh = int(vobj.get("height") or 0)
                if 1080 <= max(vw, vh) <= 2160 and (vw >= 1080 or vh >= 1080):
                    chosen_v = vobj
                    break
            if not chosen_v:
                for _, vobj in sized:
                    if max(int(vobj.get("width") or 0), int(vobj.get("height") or 0)) >= 1280:
                        chosen_v = vobj
                        break
            if not chosen_v and sized:
                chosen_v = sized[0][1]
            video_url = chosen_v.get("url") if chosen_v else None
            vid_w = chosen_v.get("width") if chosen_v else None
            vid_h = chosen_v.get("height") if chosen_v else None
            thumb = None
            for s_name in ("large", "medium", "small", "tiny"):
                t_cand = videos_data.get(s_name, {}).get("thumbnail")
                if t_cand:
                    thumb = t_cand
                    break
            if not thumb:
                thumb = item.get("userImageURL") or "https://pixabay.com/favicon.ico"

            if video_url:
                tags_str = item.get("tags", "")
                page_url = item.get("pageURL", "")
                slug = page_url.rstrip("/").split("/")[-1].replace("-", " ")
                candidates.append({
                    "video_url": video_url,
                    "width": vid_w,
                    "height": vid_h,
                    "thumb_url": thumb,
                    "title": slug or tags_str or clean_q,
                    "tags": [t.strip() for t in tags_str.split(",") if t.strip()],
                    "source": "Pixabay"
                })
        return candidates
    except Exception as e:
        print(f"[B-roll] Pixabay candidates failed for '{clean_q}': {e}")
        return []


def _nasa_candidates(query: str, n: int = 3, topic: str = "", channel: str = "") -> list[dict]:
    if not is_space_topic(query=query, topic=topic, channel=channel):
        return []
    try:
        r = requests.get(
            "https://images-api.nasa.gov/search",
            params=_nasa_params(query, "video", n * 3),
            headers={"User-Agent": "yt-auto/1.0"},
            timeout=20,
        )
        r.raise_for_status()
        items = r.json().get("collection", {}).get("items", [])
        if not items:
            clean_words = re.sub(r"[^\w\s-]", " ", query or "").split()
            fallback_words = [w for w in clean_words if w.lower() not in {"the", "a", "an", "and", "or", "to", "in", "of", "for", "with", "on", "4k", "hd", "footage", "clip"}]
            if len(fallback_words) >= 2:
                r_fb = requests.get(
                    "https://images-api.nasa.gov/search",
                    params={"q": " ".join(fallback_words[-2:]), "media_type": "video", "page_size": n * 2},
                    headers={"User-Agent": "yt-auto/1.0"},
                    timeout=15,
                )
                if r_fb.status_code == 200:
                    items = r_fb.json().get("collection", {}).get("items", [])
        if not items:
            return []

        candidates = []
        for item in items:
            if len(candidates) >= n:
                break
            nasa_id = item.get("data", [{}])[0].get("nasa_id")
            links = item.get("links", [])
            thumb_url = None
            for link in links:
                if link.get("rel") == "preview" or link.get("render") == "image":
                    thumb_url = link.get("href")
                    break
            if not nasa_id or not thumb_url:
                continue

            r_asset = requests.get(
                f"https://images-api.nasa.gov/asset/{urllib.parse.quote(nasa_id)}",
                headers={"User-Agent": "yt-auto/1.0"},
                timeout=12,
            )
            if r_asset.status_code != 200:
                continue
            items_asset = r_asset.json().get("collection", {}).get("items", [])
            video_url = None
            for a in items_asset:
                href = a.get("href", "")
                if href.endswith("~medium.mp4") or href.endswith("~mobile.mp4"):
                    video_url = href
                    break
            if not video_url:
                for a in items_asset:
                    href = a.get("href", "")
                    if href.endswith(".mp4"):
                        video_url = href
                        break
            if video_url:
                if str(video_url).startswith("http://images-assets.nasa.gov/"):
                    video_url = "https://" + video_url[7:]
                if str(thumb_url).startswith("http://images-assets.nasa.gov/"):
                    thumb_url = "https://" + thumb_url[7:]
                candidates.append({
                    "video_url": video_url,
                    "thumb_url": thumb_url,
                    "source": "NASA",
                    "title": item.get("data", [{}])[0].get("title", query)
                })
        return candidates
    except Exception as e:
        print(f"[B-roll] NASA candidate search failed for '{query}': {e}")
        return []


def _nasa_video_candidate(query: str, topic: str = "", channel: str = "") -> dict | None:
    if not is_space_topic(query=query, topic=topic, channel=channel):
        return None
    cands = _nasa_candidates(query, n=1, topic=topic, channel=channel)
    return cands[0] if cands else None


try:
    from pipeline.open_sources import UA as WIKIMEDIA_USER_AGENT
except Exception:
    WIKIMEDIA_USER_AGENT = "yt-auto-bot/2.0 (https://github.com/nyxxxtech-ai/yt-auto)"


def _wikimedia_candidates(query: str, n: int = 5) -> list[dict]:
    global _WIKIMEDIA_COOLDOWN_UNTIL
    if time.monotonic() < _WIKIMEDIA_COOLDOWN_UNTIL:
        return []
    clean_q = _sanitize_broll_query(query)[:80]
    if not clean_q:
        return []
    try:
        from pipeline import open_sources as _osrc
        raw_cands = _osrc.commons_videos(clean_q, [clean_q], n=n)
        out = []
        for c in raw_cands:
            v_url = c.get("url") or c.get("video_url")
            pfs = [pu for _, pu in (c.get("preview_frames") or []) if pu]
            t_url = c.get("thumb_url") or (pfs[0] if pfs else v_url)
            if v_url:
                out.append({
                    "video_url": v_url,
                    "thumb_url": t_url,
                    "preview_pics": pfs,
                    "source": "Wikimedia",
                    "title": c.get("title", clean_q),
                    "tags": c.get("tags") or [],
                    "width": int(c.get("width") or 1280),
                    "height": int(c.get("height") or 720),
                    "duration": float(c.get("duration") or 0.0),
                    "page_url": c.get("page_url") or "",
                    "license": c.get("license") or "",
                })
        return out[:n]
    except Exception as e:
        _WIKIMEDIA_COOLDOWN_UNTIL = time.monotonic() + 90.0
        print(f"[B-roll] Wikimedia candidate search failed for '{clean_q}': {e}")
        return []


def _pexels_photo(query: str, orientation: str = "portrait", used_urls: set[str] | None = None) -> str | None:
    """Fetch crisp high-res real photography from Pexels Photos API (authenticated via PEXELS_API_KEY)."""
    if not PEXELS_API_KEY:
        return None
    clean_q = _sanitize_broll_query(query)[:70]
    if not clean_q:
        return None
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={"query": clean_q, "per_page": 6, "orientation": orientation},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        for photo in r.json().get("photos", []):
            alt = str(photo.get("alt") or "").lower()
            if any(b in alt for b in ("bacon", "grocery", "washing machine", "laundry", "convenience store", "fridge", "refrigerator", "makeup", "lip")):
                continue
            src = photo.get("src") or {}
            u = src.get("large2x") or src.get("original") or src.get("large")
            if u and (used_urls is None or u not in used_urls) and u not in _REJECTED_WIKI_IMAGE_URLS:
                return u
    except Exception:
        pass
    return None


def _pixabay_photo(query: str, used_urls: set[str] | None = None) -> str | None:
    """Fetch real high-resolution photography via Pixabay Photos API (free registered key)."""
    if not PIXABAY_API_KEY:
        return None
    clean_q = _sanitize_broll_query(query)[:70]
    if not clean_q:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/",
            params={"key": PIXABAY_API_KEY, "q": clean_q, "image_type": "photo", "safesearch": "true", "per_page": 6},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        for hit in r.json().get("hits", []):
            tags = str(hit.get("tags") or "").lower()
            if any(b in tags for b in ("illustration", "vector", "cartoon", "bacon", "washing machine", "refrigerator", "fridge")):
                continue
            u = hit.get("largeImageURL") or hit.get("fullHDURL")
            if u and (used_urls is None or u not in used_urls) and u not in _REJECTED_WIKI_IMAGE_URLS:
                return u
    except Exception:
        pass
    return None


def _smithsonian_image(query: str, used_urls: set[str] | None = None) -> str | None:
    """Optional Smithsonian Open Access CC0 search (used when SMITHSONIAN_API_KEY is configured)."""
    s_key = os.environ.get("SMITHSONIAN_API_KEY", "").strip()
    if not s_key:
        return None
    clean_q = _sanitize_broll_query(query)[:60]
    if not clean_q:
        return None
    try:
        r = requests.get(
            "https://api.si.edu/openaccess/api/v1.0/search",
            params={"api_key": s_key, "q": clean_q, "rows": "8"},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        for row in r.json().get("response", {}).get("rows", []):
            media = row.get("content", {}).get("descriptiveNonRepeating", {}).get("online_media", {}).get("media", [])
            for m in media:
                u = m.get("content") or m.get("thumbnail")
                if u and str(u).startswith("http") and (used_urls is None or u not in used_urls):
                    return u
    except Exception:
        pass
    return None


def _wikimedia_video_candidate(query: str) -> dict | None:
    cands = _wikimedia_candidates(query, n=1)
    return cands[0] if cands else None





# ── Source 4: NASA Image & Video Library (no key — public domain) ─────────────

def _nasa_image(query: str, topic: str = "", channel: str = "") -> str | None:
    """Fetches a real NASA image for science/space topics. Completely free, no key."""
    if not is_space_topic(query=query, topic=topic, channel=channel):
        return None
    try:
        r = requests.get(
            "https://images-api.nasa.gov/search",
            params={
                **_nasa_params(query, "image", 5),
            },
            headers={"User-Agent": "yt-auto/1.0 (educational-pipeline)"},
            timeout=20,
        )
        r.raise_for_status()
        items = r.json().get("collection", {}).get("items", [])
        if not items:
            clean_words = re.sub(r"[^\w\s-]", " ", query or "").split()
            fallback_words = [w for w in clean_words if w.lower() not in {"the", "a", "an", "and", "or", "to", "in", "of", "for", "with", "on", "4k", "hd", "footage", "clip"}]
            if len(fallback_words) >= 2:
                r_fb = requests.get(
                    "https://images-api.nasa.gov/search",
                    params={"q": " ".join(fallback_words[-2:]), "media_type": "image", "page_size": 5},
                    headers={"User-Agent": "yt-auto/1.0 (educational-pipeline)"},
                    timeout=15,
                )
                if r_fb.status_code == 200:
                    items = r_fb.json().get("collection", {}).get("items", [])
        if not items:
            return None
        item = random.choice(items[:3])
        links = item.get("links", [])
        for link in links:
            href = link.get("href", "")
            if href and href.startswith("http"):
                return href
        return None
    except Exception as e:
        print(f"[B-roll] NASA failed for '{query}': {e}")
        return None


# ── Source 5: Wikipedia article thumbnail ────────────────────────────────────

def _wikipedia_image(query: str, used_urls: set[str] | None = None) -> str | None:
    """
    Fetches the Wikipedia official HD article image for the query topic using summary + generator search.
    No API key required. Perfect for named people, species, megaprojects, and historical events.
    """
    STOPLIST = [
        "footage", "real", "authentic", "documentary", "megaproject", "construction", "colossal", "machinery",
        "what", "inside", "secret", "incredible", "shocking", "alps", "subterranean", "disaster", "radiation",
        "next-generation", "nextgen", "futuristic", "super", "bright", "visualization", "concept", "impossible",
        "amazing", "presenting", "presentation", "laboratory", "transparent", "unlock", "unlocked", "unlocking"
    ]
    words = [w for w in re.sub(r'[^a-zA-Z0-9\s]', '', query).split() if len(w) > 2 and w.lower() not in STOPLIST]
    clean_q = " ".join(words[:3]) if words else query
    try:
        url = "https://en.wikipedia.org/w/api.php"
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": clean_q,
            "gsrlimit": "6",
            "prop": "pageimages",
            "pithumbsize": 1920,
            "format": "json"
        }
        r = requests.get(url, params=params, headers={"User-Agent": "yt-auto/1.0 (educational-pipeline)"}, timeout=10)
        if r.status_code == 200:
            pages = r.json().get("query", {}).get("pages", {})
            for pid, pdata in pages.items():
                thumb = pdata.get("thumbnail", {}).get("source")
                if thumb and (used_urls is None or thumb not in used_urls):
                    return thumb
    except Exception as e:
        print(f"[B-roll] Wikipedia search image failed for '{query}': {e}")
    return None


def _wikimedia_image(query: str, used_urls: set[str] | None = None) -> str | None:
    """Search Wikimedia Commons for authentic high-resolution documentary and scientific photos/diagrams."""
    clean_q = _sanitize_broll_query(query)[:80]
    if not clean_q:
        return None
    try:
        url = "https://commons.wikimedia.org/w/api.php"
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": f"{clean_q} filetype:bitmap",
            "gsrnamespace": "6",
            "gsrlimit": "15",
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "iiurlwidth": "1920",
            "format": "json"
        }
        headers = {"User-Agent": WIKIMEDIA_USER_AGENT}
        r = requests.get(url, params=params, headers=headers, timeout=12)
        if r.status_code == 200:
            pages = r.json().get("query", {}).get("pages", {})
            if not pages:
                words = clean_q.split()
                if len(words) > 2:
                    short_q = " ".join(words[:2])
                    params["gsrsearch"] = f"{short_q} filetype:bitmap"
                    r_short = requests.get(url, params=params, headers=headers, timeout=12)
                    if r_short.status_code == 200:
                        pages = r_short.json().get("query", {}).get("pages", {})
            q_words = set(re.sub(r'[^a-zA-Z0-9\s]', ' ', clean_q.lower()).split())
            COMM_IRRELEVANT = [
                "headquarters", "corporate_office", "office_building", "campus", "exterior",
                "statue", "monument", "bust_of", "portrait_of", "tomb", "gravesite"
            ]
            for pid, pdata in pages.items():
                ii_list = pdata.get("imageinfo", [])
                if ii_list:
                    ii = ii_list[0]
                    mime = ii.get("mime", "")
                    if "image" in mime and not mime.endswith("svg+xml"):
                        title = pdata.get("title", "").lower()
                        thumb = ii.get("thumburl") or ii.get("url")
                        if any(p in title or (thumb and p in thumb.lower()) for p in BANNED_IMAGE_PATTERNS):
                            continue
                        if any(p in title or (thumb and p in thumb.lower()) for p in COMM_IRRELEVANT):
                            if not any(k in clean_q.lower() for k in ["headquarters", "building", "statue", "monument", "portrait"]):
                                continue
                        if q_words:
                            t_words = set(re.sub(r'[^a-zA-Z0-9\s]', ' ', title).split())
                            if not (t_words & q_words):
                                continue
                        if thumb and (used_urls is None or thumb not in used_urls):
                            return thumb
    except Exception as e:
        print(f"[B-roll] Wikimedia image search failed for '{clean_q}': {e}")
    return None


def _wikimedia_video(query: str, used_urls: set = None) -> str | None:
    """Search Wikimedia Commons for CC-licensed educational videos and fetch actual URL. No API key needed."""
    cands = _wikimedia_candidates(query, n=10)
    for c in cands:
        u = c.get("video_url")
        if u and (used_urls is None or u not in used_urls):
            return u
    return None


def resolve_dvids_mp4(page_url: str) -> str | None:
    try:
        r = requests.get(page_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, timeout=10)
        if r.status_code == 200:
            mp4s = re.findall(r'https?://[^\"]+\.mp4[^\"]*', r.text)
            if mp4s:
                return mp4s[0]
    except Exception:
        pass
    return None


def _dvids_candidates(query: str, n: int = 3) -> list[dict]:
    dvids_key = os.environ.get("DVIDS_API_KEY", "")
    candidates = []
    if dvids_key:
        try:
            r = requests.get(
                "https://api.dvidshub.net/v1/search",
                params={"api_key": dvids_key, "q": query, "type": "video", "max_results": n * 2},
                headers={"User-Agent": "yt-auto/1.0"},
                timeout=10,
            )
            if r.status_code == 200:
                results = r.json().get("results", [])
                for item in results:
                    v = item.get("download_url") or item.get("file_url")
                    t = item.get("thumbnail_url") or item.get("image_url")
                    if v and t:
                        candidates.append({
                            "video_url": v,
                            "thumb_url": t,
                            "source": "DVIDS",
                            "title": item.get("title", query),
                            "id": item.get("id"),
                            "width": 1920
                        })
        except Exception:
            pass

    if not candidates:
        try:
            r = requests.get(
                "https://www.dvidshub.net/rss/search",
                params={"q": query, "filter[type]": "video"},
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                timeout=10,
            )
            if r.status_code == 200:
                import xml.etree.ElementTree as ET
                root = ET.fromstring(r.content)
                items = root.findall(".//item")
                for item in items:
                    if len(candidates) >= n:
                        break
                    title = item.findtext("title") or ""
                    link = item.findtext("link") or ""
                    thumb = None
                    for elem in item.iter():
                        if "thumbnail" in elem.tag and "url" in elem.attrib:
                            thumb = elem.attrib["url"]
                            break
                    vid_id = None
                    if thumb:
                        m = re.search(r'video/\d+/(\d+)/', thumb)
                        if m:
                            vid_id = m.group(1)
                    if not vid_id and link:
                        m = re.search(r'video/(\d+)', link)
                        if m:
                            vid_id = m.group(1)
                    if vid_id and thumb:
                        page_url = f"https://www.dvidshub.net/video/{vid_id}"
                        direct_mp4 = resolve_dvids_mp4(page_url)
                        video_target = direct_mp4 if direct_mp4 else page_url
                        candidates.append({
                            "video_url": video_target,
                            "thumb_url": thumb,
                            "source": "DVIDS",
                            "title": title,
                            "id": vid_id,
                            "width": 1920
                        })
        except Exception as e:
            print(f"[B-roll] DVIDS search failed for '{query}': {e}")

    return candidates[:n]

def _dvids_video(query: str) -> str | None:
    candidates = _dvids_candidates(query, n=1)
    return candidates[0]["video_url"] if candidates else None

def _openverse_image(query: str, orientation: str = "portrait", used_urls: set[str] | None = None) -> str | None:
    """Search Openverse CC0/CC-BY real photography archive with resolution & banned-pattern filtering."""
    clean_q = _sanitize_broll_query(query)[:80]
    if not clean_q:
        return None
    try:
        r = requests.get(
            "https://api.openverse.org/v1/images/",
            params={"q": clean_q, "license": "cc0,by", "page_size": 8},
            headers={"User-Agent": "yt-auto/2.0 (educational-pipeline)"},
            timeout=12,
        )
        r.raise_for_status()
        for item in r.json().get("results", []):
            title_l = str(item.get("title") or "").lower()
            u = str(item.get("url") or "")
            if not u.startswith("http") or any(p in title_l or p in u.lower() for p in BANNED_IMAGE_PATTERNS):
                continue
            w_r, h_r = int(item.get("width") or 0), int(item.get("height") or 0)
            if w_r and h_r and max(w_r, h_r) < 720:
                continue
            if (used_urls is None or u not in used_urls) and u not in _REJECTED_WIKI_IMAGE_URLS:
                return u
    except Exception as e:
        print(f"[B-roll] Openverse image search failed for '{clean_q}': {e}")
    return None

_ARCHIVE_COOLDOWN_UNTIL = 0.0


def _archive_candidates(query: str, n: int = 3) -> list[dict]:
    global _ARCHIVE_COOLDOWN_UNTIL
    if time.monotonic() < _ARCHIVE_COOLDOWN_UNTIL:
        return []

    import urllib.parse
    clean_q = _sanitize_broll_query(query)[:60]
    if not clean_q:
        return []
    headers = {"User-Agent": WIKIMEDIA_USER_AGENT}
    candidates = []

    try:
        r = requests.get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": f"({clean_q}) AND mediatype:movies",
                "fl[]": ["identifier", "title", "downloads"],
                "rows": str(n * 3),
                "output": "json"
            },
            headers=headers,
            timeout=10
        )
        if r.status_code in (502, 503, 504):
            _ARCHIVE_COOLDOWN_UNTIL = time.monotonic() + 90.0
            print(f"[B-roll] Internet Archive 503/502 unavailable; cooling down 90s.")
            return []
        r.raise_for_status()
        docs = r.json().get("response", {}).get("docs", [])
        if not docs:
            words = clean_q.split()
            if len(words) > 2:
                short_q = " ".join(words[:2])
                r_short = requests.get(
                    "https://archive.org/advancedsearch.php",
                    params={
                        "q": f"({short_q}) AND mediatype:movies",
                        "fl[]": ["identifier", "title", "downloads"],
                        "rows": str(n * 3),
                        "output": "json"
                    },
                    headers=headers,
                    timeout=10
                )
                if r_short.status_code == 200:
                    docs = r_short.json().get("response", {}).get("docs", [])
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
        _ARCHIVE_COOLDOWN_UNTIL = time.monotonic() + 90.0
        print(f"[B-roll] Internet Archive timed out; cooling down 90s.")
        return []
    except Exception as e:
        print(f"[B-roll] Archive search failed for '{clean_q}': {e}")
        docs = []

    # Strict keyword matching to reject unrelated fiction films
    query_keywords = [w.lower() for w in clean_q.split() if len(w) > 2]

    for doc in docs:
        if len(candidates) >= n:
            break
        identifier = doc.get("identifier")
        title = doc.get("title", "")
        if not identifier:
            continue
        title_lower = title.lower()
        # Strictly reject fiction films, TV dramas, and trailers
        if any(bad in title_lower for bad in ["brighter summer day", "feature film", "drama", "episode", "season", "trailer", "short film"]):
            continue
        # If keywords exist, enforce that title or identifier matches at least one keyword
        if query_keywords and not (any(kw in title_lower for kw in query_keywords) or any(kw in identifier.lower() for kw in query_keywords)):
            continue
        try:
            r_files = requests.get(
                f"https://archive.org/metadata/{urllib.parse.quote(identifier)}",
                headers=headers,
                timeout=15
            )
            r_files.raise_for_status()
            files = r_files.json().get("files", [])
            
            video_url = None
            for f in files:
                name = f.get("name", "")
                f_size = int(f.get("size") or 0)
                if (name.endswith(".mp4") or name.endswith(".webm") or name.endswith(".mkv") or name.endswith(".avi")) and 10_000 < f_size < 40_000_000:
                    video_url = f"https://archive.org/download/{identifier}/{urllib.parse.quote(name)}"
                    break
            
            if not video_url:
                continue
                
            thumb_url = None
            for f in files:
                name = f.get("name", "")
                if name.endswith("__ia_thumb.jpg") or name.lower().endswith((".jpg", ".png", ".jpeg")):
                    thumb_url = f"https://archive.org/download/{identifier}/{urllib.parse.quote(name)}"
                    break
            if not thumb_url:
                thumb_url = f"https://archive.org/services/img/{identifier}"
                
            candidates.append({
                "video_url": video_url,
                "thumb_url": thumb_url,
                "source": "Archive",
                "title": title,
                "id": identifier
            })
        except Exception as e:
            print(f"[B-roll] Archive metadata fetch failed for '{identifier}': {e}")
            
    return candidates


def _nasa_video(query: str, topic: str = "", channel: str = "") -> str | None:
    """Fetches a real NASA video for science/space topics. Completely free, no key."""
    if not is_space_topic(query=query, topic=topic, channel=channel):
        return None
    try:
        r = requests.get(
            "https://images-api.nasa.gov/search",
            params={
                **_nasa_params(query, "video", 5),
            },
            headers={"User-Agent": "yt-auto/1.0 (educational-pipeline)"},
            timeout=20,
        )
        r.raise_for_status()
        items = r.json().get("collection", {}).get("items", [])
        if not items:
            clean_words = re.sub(r"[^\w\s-]", " ", query or "").split()
            fallback_words = [w for w in clean_words if w.lower() not in {"the", "a", "an", "and", "or", "to", "in", "of", "for", "with", "on", "4k", "hd", "footage", "clip"}]
            if len(fallback_words) >= 2:
                r_fb = requests.get(
                    "https://images-api.nasa.gov/search",
                    params={"q": " ".join(fallback_words[-2:]), "media_type": "video", "page_size": 5},
                    headers={"User-Agent": "yt-auto/1.0 (educational-pipeline)"},
                    timeout=15,
                )
                if r_fb.status_code == 200:
                    items = r_fb.json().get("collection", {}).get("items", [])
        if not items:
            return None

        # Pick one from top 3
        item = random.choice(items[:3])
        nasa_id = item.get("data", [{}])[0].get("nasa_id")
        if not nasa_id:
            return None

        r_asset = requests.get(
            f"https://images-api.nasa.gov/asset/{urllib.parse.quote(nasa_id)}",
            headers={"User-Agent": "yt-auto/1.0 (educational-pipeline)"},
            timeout=15,
        )
        r_asset.raise_for_status()
        items_asset = r_asset.json().get("collection", {}).get("items", [])
        for a in items_asset:
            href = a.get("href", "")
            if href.endswith("~medium.mp4") or href.endswith("~mobile.mp4"):
                return href
        for a in items_asset:
            href = a.get("href", "")
            if href.endswith(".mp4"):
                return href
        return None
    except Exception as e:
        print(f"[B-roll] NASA video failed for '{query}': {e}")
        return None


def _archive_video(query: str, used_urls: set = None) -> str | None:
    """Search Internet Archive for public domain movies. No API key needed."""
    clean_q = _sanitize_broll_query(query)[:60]
    if not clean_q:
        return None
    words = [w for w in re.sub(r'[^a-zA-Z0-9\s]', '', clean_q).split() if len(w) > 2][:3]
    search_queries = []
    if len(words) >= 2:
        search_queries.append(f'"{words[0]} {words[1]}"')
    if words:
        search_queries.append(" ".join(words))
    if clean_q not in search_queries:
        search_queries.append(clean_q)

    headers = {"User-Agent": "yt-auto/2.0 (educational-video-harvester)"}
    for sq in search_queries:
        try:
            r = requests.get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": f"({sq}) AND mediatype:(movies)",
                    "fl[]": "identifier",
                    "rows": "8",
                    "output": "json",
                },
                headers=headers,
                timeout=12,
            )
            if r.status_code != 200:
                continue
            docs = r.json().get("response", {}).get("docs", [])
            for doc in docs:
                identifier = doc.get("identifier")
                if not identifier:
                    continue
                try:
                    r_files = requests.get(
                        f"https://archive.org/metadata/{urllib.parse.quote(identifier)}",
                        headers=headers,
                        timeout=10,
                    )
                    if r_files.status_code != 200:
                        continue
                    files = r_files.json().get("files", [])
                    for f in files:
                        name = f.get("name", "")
                        fsize = int(f.get("size", 0) or 0)
                        if (name.endswith(".mp4") or name.endswith(".webm")) and 1_000_000 < fsize < 40_000_000:
                            vurl = f"https://archive.org/download/{identifier}/{urllib.parse.quote(name)}"
                            if used_urls is None or vurl not in used_urls:
                                return vurl
                except Exception:
                    continue
        except Exception as e:
            print(f"[B-roll] Internet Archive search failed for '{sq}': {e}")
            continue
    return None


def _parse_iso_duration(duration_str: str) -> float:
    import re
    match = re.match(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', duration_str)
    if not match:
        return 0.0
    hours = int(match.group(1)) if match.group(1) else 0
    minutes = int(match.group(2)) if match.group(2) else 0
    seconds = int(match.group(3)) if match.group(3) else 0
    return float(hours * 3600 + minutes * 60 + seconds)


def _reddit_candidates(query: str, n: int = 4, channel: str = "general") -> list[dict]:
    """
    Search Reddit for genuine viral user footage, sightings, anomalies, and authentic video posts.
    Uses multi-tiered RedditVideoEngine (PullPush streams + semantic community footage grounding)
    and captures post author / subreddit for on-screen Fair Use attribution.
    """
    try:
        from pipeline.reddit_engine import get_reddit_engine
        engine = get_reddit_engine()
        cands = engine.get_reddit_candidates(query, niche=channel, n=n)
        if cands:
            return cands
    except Exception as e:
        print(f"[B-roll] Reddit engine note for '{query}': {e}")

    import urllib.parse
    candidates = []
    seen = set()
    clean_q = re.sub(r'[^a-zA-Z0-9\s]', '', query).strip()
    if not clean_q:
        return []
    
    url = f"https://api.pullpush.io/reddit/search/submission/?q={urllib.parse.quote(clean_q)}&is_video=true&size=15"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
        if r.status_code == 200:
            items = r.json().get("data", [])
            for it in items:
                media = it.get("media") or {}
                r_vid = media.get("reddit_video") if isinstance(media, dict) else None
                f_url = r_vid.get("fallback_url") if r_vid else None
                if not f_url and it.get("is_video") and it.get("url", "").endswith(".mp4"):
                    f_url = it.get("url")
                if not f_url:
                    continue
                if f_url in seen:
                    continue
                seen.add(f_url)
                
                sub = it.get("subreddit") or "Reddit"
                author = it.get("author") or "RedditUser"
                title = it.get("title", "")
                thumb = it.get("thumbnail")
                if not thumb or thumb in ["self", "default", "nsfw", "spoiler"]:
                    preview = it.get("preview") or {}
                    images = preview.get("images") or []
                    if images and images[0].get("source", {}).get("url"):
                        thumb = images[0]["source"]["url"].replace("&amp;", "&")
                    else:
                        thumb = f_url
                
                handle = f"u/{author} (r/{sub})"
                candidates.append({
                    "source": "Reddit",
                    "video_url": f_url,
                    "thumb_url": thumb,
                    "title": title,
                    "duration": float(r_vid.get("duration", 10.0)) if r_vid else 10.0,
                    "uploader_name": f"r/{sub}",
                    "uploader_handle": handle,
                    "channel_url": f"https://reddit.com/r/{sub}"
                })
                if len(candidates) >= n:
                    break
    except Exception as e:
        print(f"[B-roll] Reddit fallback note for '{query}': {e}")
    return candidates


def _clean_query_terms(query: str) -> str:
    """Strip all buzzwords, resolutions, and narrative fluff for search recall."""
    fluff = {
        "4k", "1080p", "720p", "hd", "uhd", "footage", "real", "authentic",
        "cinematic", "documentary", "b-roll", "broll", "video", "clip", "clips",
        "macro", "close", "up", "closeup", "slow", "motion", "slowmotion", "research"
    }
    words = [w for w in re.sub(r'[^a-zA-Z0-9\s-]', ' ', query).split() if w.lower() not in fluff and len(w) > 2]
    return " ".join(words)


def _youtube_candidates(query: str, n: int = 5, topic: str = "", narration: str = "") -> list[dict]:
    """
    Search YouTube for matchable B-roll clips using clean, high-intent 2-4 word entity queries.
    Captures uploader channel handle for on-screen Fair Use attribution.
    Filters out conflicting organisms and irrelevant tourism/scenery vlogs.
    """
    import yt_dlp
    import urllib.parse
    import re
    
    candidates = []
    seen_urls = set()
    
    # Extract potential scientific Latin binomials (e.g., "Regimbartia attenuata") without false positives on sentence caps
    _ENG_CAP_STOP = {
        "while", "when", "where", "because", "although", "before", "after", "under", "above", "below",
        "cooler", "warmer", "hotter", "colder", "higher", "lower", "faster", "slower", "deeper",
        "these", "those", "their", "there", "ancient", "modern", "roman", "greek", "early", "first",
        "inside", "outside", "using", "across", "around", "every", "some", "many", "most", "only", "even",
        "water", "metal", "sound", "heat", "light", "heavy", "dense", "thin", "thick", "near", "from", "with",
    }
    combined_ctx = f"{topic} {query} {narration}"
    latin_matches = [
        m for m in re.findall(r'\b([A-Z][a-z]{3,}\s+[a-z]{3,})\b', combined_ctx)
        if m.split()[0].lower() not in _ENG_CAP_STOP
    ]
    
    clean_q = _clean_query_terms(query)
    clean_words = clean_q.split()
    
    search_queries = []
    
    # Priority 1: Exact Latin scientific species name if found (highest recall for scientific discoveries!)
    for lm in latin_matches:
        if lm not in search_queries:
            search_queries.append(lm)
            
    # Priority 2: Clean 2-4 word query as-is
    if 2 <= len(clean_words) <= 4 and clean_q not in search_queries:
        search_queries.append(clean_q)
    elif len(clean_words) > 4:
        # Take first 2-3 subject words
        q_head = " ".join(clean_words[:3])
        if q_head not in search_queries:
            search_queries.append(q_head)
        # S-V-O anchor pair (first word + last word)
        q_pair = f"{clean_words[0]} {clean_words[-1]}"
        if q_pair not in search_queries:
            search_queries.append(q_pair)
            
    # Priority 3: Clean topic keywords
    if topic:
        clean_top = _clean_query_terms(topic)
        top_words = clean_top.split()
        if 2 <= len(top_words) <= 4 and clean_top not in search_queries:
            search_queries.append(clean_top)
        elif len(top_words) > 4:
            t_head = " ".join(top_words[:3])
            if t_head not in search_queries:
                search_queries.append(t_head)

    # Priority 4: Fallback to raw query if nothing yet
    if not search_queries:
        search_queries.append(clean_q or query)
    
    ydl_opts = {
        'quiet': True,
        'extract_flat': True,
        'nocheckcertificate': True,
        'force_generic_extractor': False,
        'extractor_args': {
            'youtube': {
                'player_client': ['android', 'ios', 'mweb', 'web_creator', 'web']
            }
        }
    }
    try:
        import socket as _sock
        with _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM) as _s:
            _s.settimeout(0.3)
            if _s.connect_ex(("127.0.0.1", 40000)) == 0:
                ydl_opts['proxy'] = os.environ.get("WARP_SOCKS_PROXY", "socks5h://127.0.0.1:40000")
    except Exception:
        pass
    
    for sq in search_queries:
        if len(candidates) >= n:
            break
        try:
            print(f"[B-roll] Searching YouTube for: '{sq}'...")
            from pipeline.media_policy import youtube_search_target
            search_target, _lic_opts = youtube_search_target(sq, n * 2)
            with yt_dlp.YoutubeDL({**ydl_opts, **_lic_opts}) as ydl:
                result = ydl.extract_info(search_target, download=False)
                entries = result.get('entries', []) if result else []
                
                for entry in entries:
                    if not entry:
                        continue
                    title = entry.get('title', '')
                    url = entry.get('url', '')
                    duration = entry.get('duration')
                    
                    duration_secs = float(duration) if duration else 0.0
                    if duration_secs > 0.0 and (duration_secs < 10.0 or duration_secs > 1800.0):
                        continue
                    
                    title_lower = title.lower()
                    
                    # Pre-download negative filtering:
                    # 1. Reject conflicting prey/creature titles when searching for an insect/beetle
                    if any(w in combined_ctx.lower() for w in ["beetle", "attenuata", "coleoptera"]):
                        conflicting = ["frog vs fly", "eats fly", "eating fly", "eats dragonfly", "eating dragonfly", "frog eating grasshopper", "frog vs wasp"]
                        if any(cf in title_lower for cf in conflicting):
                            print(f"[B-roll] Skipping conflicting prey YouTube candidate: '{title}'")
                            continue
                            
                    # 2. Reject scenery / travel / postcard titles
                    scenery_words = ["postcard from", "walking tour", "travel vlog", "vacation in", "relaxing pond sound", "ambient pond"]
                    if any(sw in title_lower for sw in scenery_words):
                        print(f"[B-roll] Skipping scenery/ambient YouTube candidate: '{title}'")
                        continue
                    
                    # Filter out lecture/classroom/blackboard/explainer/text-heavy titles unless explicitly requested
                    bad_title_keywords = [
                        "lecture", "classroom", "blackboard", "chalkboard", "whiteboard", "tutorial", "course",
                        "teacher", "presentation", "lesson", "slides", "powerpoint",
                        "free stock", "watermark", "videohive", "shutterstock",
                        "stocksubmitter", "knot9", "depositphotos", "dreamstime", "getty", "pond5", "envato",
                        "istock", "buy", "store", "price", "aliexpress", "amazon", "ebay", "shopping"
                    ]
                    if any(bad in title_lower for bad in bad_title_keywords):
                        print(f"[B-roll] Skipping promotional/classroom YouTube candidate: '{title}'")
                        continue
                    
                    video_id = entry.get('id')
                    if not video_id and url:
                        m_id = re.search(r'(?:v=|\/shorts\/|\/embed\/|\/)([a-zA-Z0-9_-]{11})', url)
                        if m_id:
                            video_id = m_id.group(1)
                    
                    if not video_id or len(video_id) != 11 or video_id == "shorts":
                        continue
                        
                    full_url = f"https://www.youtube.com/watch?v={video_id}"
                    if full_url in seen_urls:
                        continue
                    seen_urls.add(full_url)
                    
                    channel = entry.get('channel') or entry.get('uploader') or ""
                    uploader_id = entry.get('uploader_id') or ""
                    
                    if uploader_id and str(uploader_id).startswith('@'):
                        handle = str(uploader_id).strip()
                    elif channel:
                        clean_c = re.sub(r'[^a-zA-Z0-9_-]', '', str(channel)).strip()
                        handle = f"@{clean_c}" if clean_c else "@YouTube"
                    elif uploader_id:
                        clean_u = re.sub(r'[^a-zA-Z0-9_-]', '', str(uploader_id)).strip()
                        handle = f"@{clean_u}" if clean_u else "@YouTube"
                    else:
                        handle = "@YouTube"
                    
                    uploader_name = channel or uploader_id or "YouTube"
                    channel_url = entry.get('channel_url') or entry.get('uploader_url') or (f"https://www.youtube.com/{handle}" if handle != "@YouTube" else "")
                    thumb_url = f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg"
                    
                    candidates.append({
                        "source": "YouTube",
                        "video_url": full_url,
                        "thumb_url": thumb_url,
                        "title": title,
                        "description": entry.get('description', '') or "",
                        "duration": duration_secs,
                        "uploader_name": str(uploader_name).strip(),
                        "uploader_handle": str(handle).strip(),
                        "channel_url": str(channel_url).strip()
                    })
                    
                    if len(candidates) >= n:
                        break
        except Exception as e:
            print(f"[B-roll] YouTube search failed for '{sq}': {e}")
            
    print(f"[B-roll] Found {len(candidates)} YouTube candidate clips.")
    return candidates


def _download_video_robust(
    url: str,
    out_path: str,
    segment_index: int | str,
    candidate_info: dict | None = None,
    query: str = "",
    narration: str = "",
    topic: str = "",
) -> bool:
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        duration_secs = 0.0
        if candidate_info and candidate_info.get("duration"):
            try:
                duration_secs = float(candidate_info.get("duration", 0.0))
            except Exception:
                duration_secs = 0.0
        
        slice_dur = 10.0
        is_reddit = "v.redd.it" in url or "reddit.com" in url or (candidate_info and candidate_info.get("source") == "Reddit")
        is_youtube = "youtube.com" in url or "youtu.be" in url or (candidate_info and candidate_info.get("source") == "YouTube")

        # 1. Reddit HLS / DASH stream download via FFmpeg with intro skip
        if is_reddit:
            print(f"[B-roll] Downloading authentic Reddit video slice for segment {segment_index}: {url}...")
            hls_url = url
            m_vid = re.search(r'v\.redd\.it\/([a-zA-Z0-9_-]+)', url)
            if m_vid:
                vid_id = m_vid.group(1)
                hls_url = f"https://v.redd.it/{vid_id}/HLSPlaylist.m3u8"
            
            # Skip opening 3s if duration > 8s
            r_start = 3.5 if duration_secs > 8.0 or duration_secs == 0.0 else 0.0
            cmd_red = [
                "ffmpeg", "-y",
                "-headers", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36\r\n",
                "-ss", f"{r_start:.3f}",
                "-i", hls_url,
                "-t", str(slice_dur),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-c:a", "aac",
                "-avoid_negative_ts", "make_zero",
                out_path
            ]
            try:
                res_r = subprocess.run(cmd_red, capture_output=True, text=True, timeout=30)
                if res_r.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                    if query or narration:
                        passed_win, reason_win = _deep_inspect_video_frames(out_path, query=query, narration=narration, topic=topic)
                        if not passed_win:
                            print(f"[B-roll] Reddit slice rejected by inspection: {reason_win}")
                            try: os.remove(out_path)
                            except Exception: pass
                            return False
                    print(f"[B-roll] Reddit authentic video slice download SUCCESS!")
                    c_name = candidate_info.get("uploader_name", "Reddit") if candidate_info else "Reddit"
                    c_handle = candidate_info.get("uploader_handle", "r/Reddit") if candidate_info else "r/Reddit"
                    credit_data = {
                        "source": "Reddit",
                        "uploader_name": str(c_name),
                        "uploader_handle": str(c_handle),
                        "channel_url": candidate_info.get("channel_url", "https://reddit.com") if candidate_info else "https://reddit.com",
                        "video_url": url,
                        "title": candidate_info.get("title", "") if candidate_info else ""
                    }
                    try:
                        with open(f"output/broll_{segment_index}_credit.json", "w") as cf:
                            json.dump(credit_data, cf, indent=2)
                    except Exception: pass
                    return True
                else:
                    print(f"[B-roll] Reddit FFmpeg failed: {res_r.stderr[:200]}")
            except Exception as e_red:
                print(f"[B-roll] Reddit download exception: {e_red}")
            return False

        # 2. YouTube video download with multi-window sampling and frame verification
        if is_youtube:
            if _YOUTUBE_DL_DISABLED:
                return False
            print(f"[B-roll] Downloading YouTube authentic video slice for segment {segment_index}: {url}...")
            ytdlp_bin_cmd = _get_ytdlp_bin()
            temp_full = f"output/yt_full_temp_{segment_index}.mp4"
            if os.path.exists(temp_full):
                try: os.remove(temp_full)
                except Exception: pass

            # Prefer WARP SOCKS5 (40000); skip Privoxy (8118) when 40000 exists because Privoxy throws HTTP 503 on googlevideo range requests.
            proxy_args = []
            try:
                import socket
                warp_sock_ok = False
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.settimeout(0.4)
                    if s.connect_ex(("127.0.0.1", 40000)) == 0:
                        proxy_args = ["--proxy", os.environ.get("WARP_SOCKS_PROXY", "socks5h://127.0.0.1:40000")]
                        warp_sock_ok = True
                if not warp_sock_ok:
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                        s.settimeout(0.4)
                        if s.connect_ex(("127.0.0.1", 8118)) == 0:
                            proxy_args = ["--proxy", os.environ.get("WARP_HTTP_PROXY", "http://127.0.0.1:8118")]
            except Exception:
                pass

            js_args = ["--js-runtimes", "node"]
            client_options = ["android,web", "web"]
            format_selector = "bestvideo[ext=mp4][height<=720]/best[ext=mp4][height<=720]/bestvideo[height<=720]/best[height<=720]/best"

            if duration_secs >= 60.0:
                candidate_starts = [
                    max(15.0, duration_secs * 0.25),
                    max(25.0, duration_secs * 0.50),
                ]
            elif duration_secs >= 25.0:
                candidate_starts = [
                    max(8.0, duration_secs * 0.25),
                    max(14.0, duration_secs * 0.55),
                ]
            elif duration_secs >= 10.0:
                candidate_starts = [
                    max(3.0, duration_secs * 0.20),
                    max(6.0, duration_secs * 0.50),
                ]
            else:
                candidate_starts = [15.0, 35.0]

            yt_start_time = time.monotonic()
            any_transport_worked = False
            for client_str in client_options:
                if time.monotonic() - yt_start_time > 22.0:
                    print(f"[B-roll] YouTube download budget (22s) reached for {url[:50]}. Aborting.")
                    break
                transport_worked = False
                for target_start in candidate_starts:
                    if time.monotonic() - yt_start_time > 22.0:
                        break
                    target_end = int(target_start + slice_dur + 2)
                    if os.path.exists(temp_full):
                        try: os.remove(temp_full)
                        except Exception: pass

                    cmd_dl_section = ytdlp_bin_cmd + proxy_args + js_args + [
                        "--extractor-args", f"youtube:player_client={client_str}",
                        "--format", format_selector,
                        "--download-sections", f"*{int(target_start)}-{target_end}",
                        "--force-keyframes-at-cuts",
                        "--no-check-certificates",
                        "--socket-timeout", "8",
                        "-o", temp_full,
                        url
                    ]
                    try:
                        subprocess.run(cmd_dl_section, capture_output=True, text=True, timeout=13)
                        if os.path.exists(temp_full) and os.path.getsize(temp_full) > 10_000:
                            transport_worked = True
                            any_transport_worked = True
                            cmd_cut = [
                                "ffmpeg", "-y", "-threads", "2",
                                "-ss", "0.5",
                                "-i", temp_full,
                                "-t", str(slice_dur),
                                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-an",
                                "-avoid_negative_ts", "make_zero",
                                out_path
                            ]
                            subprocess.run(cmd_cut, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
                            try: os.remove(temp_full)
                            except Exception: pass

                            if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                                if query or narration:
                                    passed_win, reason_win = _deep_inspect_video_frames(out_path, query=query, narration=narration, topic=topic)
                                    if not passed_win:
                                        print(f"[B-roll] YouTube slice at t={target_start:.1f}s rejected by inspection: {reason_win}. Trying next timestamp window...")
                                        try: os.remove(out_path)
                                        except Exception: pass
                                        continue

                                print(f"[B-roll] YouTube authentic slice cut from t={target_start:.1f}s with client {client_str}!")
                                c_name = candidate_info.get("uploader_name", "YouTube") if candidate_info else "YouTube"
                                c_handle = candidate_info.get("uploader_handle", "@YouTube") if candidate_info else "@YouTube"
                                credit_data = {
                                    "source": "YouTube",
                                    "uploader_name": str(c_name),
                                    "uploader_handle": str(c_handle),
                                    "channel_url": candidate_info.get("channel_url", "") if candidate_info else "",
                                    "video_url": url,
                                    "title": candidate_info.get("title", "") if candidate_info else ""
                                }
                                try:
                                    with open(f"output/broll_{segment_index}_credit.json", "w") as cf:
                                        json.dump(credit_data, cf, indent=2)
                                except Exception: pass
                                _note_youtube_result(True)
                                return True
                    except Exception:
                        pass

                # If transport already worked and all slices failed visual inspection, or budget passed 14s, skip full-video download
                if transport_worked or (time.monotonic() - yt_start_time > 14.0):
                    break

                # Fallback: full download probe only if section download failed cleanly early
                try:
                    cmd_dl_full = ytdlp_bin_cmd + proxy_args + js_args + [
                        "--extractor-args", f"youtube:player_client={client_str}",
                        "--format", format_selector,
                        "--max-filesize", "35M",
                        "--no-check-certificates",
                        "--socket-timeout", "8",
                        "-o", temp_full,
                        url
                    ]
                    subprocess.run(cmd_dl_full, capture_output=True, text=True, timeout=16)
                    if os.path.exists(temp_full) and os.path.getsize(temp_full) > 10_000:
                        any_transport_worked = True
                        actual_dur = _get_video_duration(temp_full)
                        if actual_dur >= 60.0:
                            fallback_starts = [max(15.0, actual_dur * 0.25), max(25.0, actual_dur * 0.50)]
                        elif actual_dur >= 25.0:
                            fallback_starts = [max(8.0, actual_dur * 0.25), max(14.0, actual_dur * 0.55)]
                        elif actual_dur >= 6.0:
                            fallback_starts = [min(1.5, actual_dur * 0.15), max(3.0, actual_dur * 0.40)]
                        else:
                            fallback_starts = [0.0]

                        for f_start in fallback_starts:
                            cmd_cut = [
                                "ffmpeg", "-y", "-threads", "2",
                                "-ss", f"{f_start:.3f}",
                                "-i", temp_full,
                                "-t", str(slice_dur),
                                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-an",
                                "-avoid_negative_ts", "make_zero",
                                out_path
                            ]
                            subprocess.run(cmd_cut, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
                            if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                                if query or narration:
                                    passed_win, reason_win = _deep_inspect_video_frames(out_path, query=query, narration=narration, topic=topic)
                                    if not passed_win:
                                        print(f"[B-roll] YouTube fallback slice at t={f_start:.1f}s rejected: {reason_win}. Trying next slice...")
                                        try: os.remove(out_path)
                                        except Exception: pass
                                        continue

                                print(f"[B-roll] YouTube authentic slice cut from t={f_start:.1f}s (skipped intro) with client {client_str}!")
                                try: os.remove(temp_full)
                                except Exception: pass
                                c_name = candidate_info.get("uploader_name", "YouTube") if candidate_info else "YouTube"
                                c_handle = candidate_info.get("uploader_handle", "@YouTube") if candidate_info else "@YouTube"
                                credit_data = {
                                    "source": "YouTube",
                                    "uploader_name": str(c_name),
                                    "uploader_handle": str(c_handle),
                                    "channel_url": candidate_info.get("channel_url", "") if candidate_info else "",
                                    "video_url": url,
                                    "title": candidate_info.get("title", "") if candidate_info else ""
                                }
                                try:
                                    with open(f"output/broll_{segment_index}_credit.json", "w") as cf:
                                        json.dump(credit_data, cf, indent=2)
                                except Exception: pass
                                _note_youtube_result(True)
                                return True
                        try: os.remove(temp_full)
                        except Exception: pass
                        break
                except Exception as e_yt:
                    print(f"[B-roll] YouTube download exception ({client_str}): {e_yt}")
            _note_youtube_result(any_transport_worked)
            return False

        # 3. Direct HTTP/HTTPS Video stream (NASA, Archive.org, DVIDS, Wikimedia, Pexels, Pixabay)
        global _WIKIMEDIA_COOLDOWN_UNTIL
        parsed_init = urllib.parse.urlparse(url)
        netloc_low = parsed_init.netloc.lower()
        if netloc_low in _BLOCKED_MEDIA_HOSTS:
            return False
        if "wikimedia.org" in netloc_low and time.monotonic() < _WIKIMEDIA_COOLDOWN_UNTIL:
            return False
        print(f"[B-roll] Slicing direct media stream for segment {segment_index}: {url[:80]}...")
        stream_ua = WIKIMEDIA_USER_AGENT if "wikimedia.org" in url else "yt-auto/2.0 (educational-video-pipeline)"

        def _accept_stream_slice(slice_p: str, at_t: float) -> bool:
            if not os.path.exists(slice_p) or os.path.getsize(slice_p) <= 10_000:
                return False
            try:
                probe_res = subprocess.check_output([
                    "ffprobe", "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", slice_p,
                ], timeout=8).decode().strip()
                if "x" in probe_res:
                    pw, ph = map(int, probe_res.split("x")[:2])
                    if pw < 720 and ph < 720:
                        print(f"[B-roll] REJECTED low-res clip ({pw}x{ph} < 720p) for seg {segment_index}.")
                        return False
            except Exception:
                pass
            if query or narration:
                passed_win, reason_win = _deep_inspect_video_frames(slice_p, query=query, narration=narration, topic=topic)
                if not passed_win:
                    print(f"[B-roll] Direct stream slice at t={at_t:.1f}s rejected: {reason_win}. Trying next slice...")
                    return False
            return True

        # Fast-path: HTTP Range seek directly via FFmpeg (downloads ~2-4MB instead of 45MB!)
        range_downloaded = False
        is_mp4_stream = ".mp4" in urllib.parse.urlparse(url).path.lower()
        for seek_t in [3.0, 9.0, 0.5]:
            cmd_rng_copy = [
                "ffmpeg", "-y", "-threads", "2", "-analyzeduration", "500000", "-probesize", "500000",
                "-user_agent", stream_ua,
                "-ss", f"{seek_t:.1f}", "-i", url,
                "-t", str(slice_dur),
                "-c:v", "copy", "-an", "-avoid_negative_ts", "make_zero",
                out_path,
            ]
            cmd_rng = [
                "ffmpeg", "-y", "-threads", "2", "-analyzeduration", "500000", "-probesize", "500000",
                "-user_agent", stream_ua,
                "-ss", f"{seek_t:.1f}", "-i", url,
                "-t", str(slice_dur),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "17",
                "-pix_fmt", "yuv420p", "-threads", "2", "-an", "-avoid_negative_ts", "make_zero",
                out_path,
            ]
            try:
                if is_mp4_stream:
                    res_cp = subprocess.run(cmd_rng_copy, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
                    if res_cp.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000 and _get_video_duration_fast(out_path) >= 3.0:
                        range_downloaded = True
                        if _accept_stream_slice(out_path, seek_t):
                            return True
                        try: os.remove(out_path)
                        except Exception: pass
                        continue
                res_rng = subprocess.run(cmd_rng, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
                if res_rng.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                    range_downloaded = True
                    if _accept_stream_slice(out_path, seek_t):
                        return True
                    try: os.remove(out_path)
                    except Exception: pass
            except Exception:
                pass

        if range_downloaded:
            return False

        # Fallback: chunked HTTP download (when remote host forbids HTTP Range seek)
        try:
            r = requests.get(url, stream=True, timeout=30, headers={"User-Agent": stream_ua})
            r.raise_for_status()
        except requests.HTTPError as he:
            st_code = he.response.status_code if he.response is not None else 0
            err_host = urllib.parse.urlparse(str(he.response.url) if he.response is not None else url).netloc.lower()
            if st_code in (401, 403):
                _BLOCKED_MEDIA_HOSTS.add(err_host)
                return False
            if st_code == 429:
                if "wikimedia.org" in url:
                    _WIKIMEDIA_COOLDOWN_UNTIL = time.monotonic() + 180.0
                    print("[B-roll] Wikimedia returned 429; cooling down Wikimedia streams for 180s to stop rate-limit retries.")
                    return False
                warp_proxy = os.environ.get("WARP_SOCKS_PROXY", "socks5h://127.0.0.1:40000")
                print(f"[B-roll] Direct stream returned 429. Retrying via WARP proxy ({warp_proxy})...")
                r = requests.get(url, stream=True, timeout=30, headers={"User-Agent": stream_ua}, proxies={"http": warp_proxy, "https": warp_proxy})
                r.raise_for_status()
            else:
                raise he

        content_type = r.headers.get("Content-Type", "").lower()
        if "html" in content_type or "text" in content_type:
            print("[B-roll] URL returned HTML/text, not a video stream. Rejecting.")
            return False

        cl = r.headers.get("Content-Length")
        if cl and cl.isdigit() and int(cl) > int(os.environ.get("BROLL_MAX_MB", "120")) * 1024 * 1024:
            print(f"[B-roll] Content-Length {cl} exceeds {os.environ.get('BROLL_MAX_MB', '120')}MB cap. Rejecting to prevent runner timeout.")
            return False

        parsed = urllib.parse.urlparse(url)
        path = parsed.path.lower()
        is_webm = path.endswith(".webm") or path.endswith(".ogv") or "webm" in content_type
        is_gif = path.endswith(".gif") or "gif" in content_type

        temp_ext = ".webm" if is_webm else ".gif" if is_gif else ".mp4"
        temp_file = f"output/temp_dl_{segment_index}{temp_ext}"
        max_bytes = 28 * 1024 * 1024
        downloaded = 0
        try:
            with open(temp_file, "wb") as f:
                for chunk in r.iter_content(chunk_size=32768):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if downloaded > max_bytes:
                            print(f"[B-roll] Direct download reached {downloaded} bytes (>28MB). Truncating stream.")
                            break

            if os.path.exists(temp_file) and os.path.getsize(temp_file) > 10_000:
                actual_dur = _get_video_duration(temp_file)
                if actual_dur >= 60.0:
                    candidate_starts = [max(15.0, actual_dur * 0.25), max(25.0, actual_dur * 0.50)]
                elif actual_dur >= 20.0:
                    candidate_starts = [max(5.0, actual_dur * 0.15), max(10.0, actual_dur * 0.50)]
                elif actual_dur >= 6.0:
                    candidate_starts = [min(1.5, actual_dur * 0.15), max(3.0, actual_dur * 0.40)]
                else:
                    candidate_starts = [0.0]

                for stream_start in candidate_starts:
                    if temp_ext == ".mp4":
                        cmd_copy = [
                            "ffmpeg", "-y", "-threads", "2", "-analyzeduration", "500000", "-probesize", "500000",
                            "-ss", f"{stream_start:.3f}",
                            "-i", temp_file,
                            "-t", str(slice_dur),
                            "-c:v", "copy", "-an", "-avoid_negative_ts", "make_zero",
                            out_path
                        ]
                        res_cp = subprocess.run(cmd_copy, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                        if res_cp.returncode == 0 and _get_video_duration_fast(out_path) >= 3.0 and _accept_stream_slice(out_path, stream_start):
                            return True
                        try: os.remove(out_path)
                        except Exception: pass
                    cmd = [
                        "ffmpeg", "-y", "-threads", "2", "-analyzeduration", "500000", "-probesize", "500000",
                        "-ss", f"{stream_start:.3f}",
                        "-i", temp_file,
                        "-t", str(slice_dur),
                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "17",
                        "-pix_fmt", "yuv420p", "-threads", "2", "-an",
                        "-avoid_negative_ts", "make_zero",
                        out_path
                    ]
                    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=75)
                    if res.returncode == 0 and _accept_stream_slice(out_path, stream_start):
                        return True
                    try: os.remove(out_path)
                    except Exception: pass
            return False
        finally:
            if os.path.exists(temp_file):
                try: os.remove(temp_file)
                except Exception: pass
    except Exception as e:
        print(f"[B-roll] Robust download failed for {url}: {e}")
        return False

def _get_video_duration_fast(path: str) -> float:
    """Returns duration in seconds via ffprobe, or 0.0 on error."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            stderr=subprocess.DEVNULL, timeout=8
        ).decode().strip()
        return float(out)
    except Exception:
        return 0.0


def _image_to_ken_burns_video(
    img_path: str,
    out_path: str,
    w: int,
    h: int,
    duration: float = 6.0,
    niche: str = "general",
    caption: str = "",
    start_offset: float = 0.0,
):
    """
    Converts a static image or video clip to a high-sharpness normalized video.
    Prescales images to 1.6x target canvas before cosine zoompan and uses visually lossless
    intermediate -crf 15 -preset superfast so Step 7 produces crisp 1080p masters faster.
    """
    ext = os.path.splitext(img_path)[1].lower()
    is_video = ext in [".mp4", ".webm", ".ogv", ".mov", ".avi"] or "video" in img_path.lower() or img_path.endswith("_video")
    lowram_in = ["-threads", "2", "-analyzeduration", "500000", "-probesize", "500000"]

    if is_video and start_offset <= 0.05 and os.environ.get("BROLL_COPY_READY", "1") == "1":
        # V9.6: footage cuts (yt_moments) are already WxH yuv420p H.264; re-encoding them here only changed fps
        # (~70 s per clip on 1/8 OCPU, plus one more generation of loss). Phase 7 re-times to 30 fps with
        # -stream_loop anyway, so a canvas-ready clip that is long enough is copied as is.
        try:
            pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                 "stream=codec_name,width,height,pix_fmt:format=duration", "-of", "json", img_path],
                                capture_output=True, text=True, timeout=30)
            info = json.loads(pr.stdout or "{}")
            st = (info.get("streams") or [{}])[0]
            d_in = float((info.get("format") or {}).get("duration") or 0)
            if (st.get("codec_name") == "h264" and int(st.get("width") or 0) == int(w)
                    and int(st.get("height") or 0) == int(h) and st.get("pix_fmt") == "yuv420p"
                    and d_in >= duration - 0.05):
                shutil.copyfile(img_path, out_path)
                print(f"[B-roll] Canvas-ready clip copied without re-encode: {img_path} -> {out_path} ({d_in:.2f}s)")
                return
        except Exception as e:
            print(f"[B-roll] canvas-ready probe failed ({e}); normalizing")
    if is_video:
        print(f"[B-roll] Normalizing video asset: {img_path} -> {out_path} (offset={start_offset:.2f}s)")
        cmd = ["ffmpeg", "-y", *lowram_in]
        if start_offset > 0.05:
            cmd.extend(["-ss", f"{start_offset:.2f}"])
        cmd.extend([
            "-stream_loop", "-1", "-i", img_path,
            "-vf", f"scale=trunc({w}/2)*2:trunc({h}/2)*2:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1",
            "-t", f"{duration:.3f}", "-r", "30",
            "-c:v", "libx264", "-preset", "superfast", "-crf", "16", "-pix_fmt", "yuv420p",
            "-threads", "2", "-an", out_path,
        ])
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
            return
        print(f"[B-roll] Video normalization returned non-zero ({res.returncode}), falling back to procedural synth...")

    # Force DISABLE_HYPERFRAMES to prevent tech HUD borders/grid overlays over B-roll clips
    os.environ["DISABLE_HYPERFRAMES"] = "1"

    if not is_video:
        if not _validate_and_normalize_image(img_path):
            print(f"[B-roll] Image invalid for Ken Burns, synthesizing with PIL: {img_path}")
            _pil_placeholder("", w, h, img_path)

    fps = 30
    dur_safe = max(1.0, float(duration))
    # Dynamic YUV pan/tilt crop on 1.18x oversampled still: 5x faster & <80MB RAM vs zoompan (233MB)
    pre_w = (int(w * 1.18) // 2) * 2
    pre_h = (int(h * 1.18) // 2) * 2
    prescale = f"scale=trunc({pre_w}/2)*2:trunc({pre_h}/2)*2:force_original_aspect_ratio=increase,crop={pre_w}:{pre_h}"
    norm_t = f"min(1\\,t/{dur_safe:.3f})"
    ease = f"(0.5*(1-cos(PI*{norm_t})))"

    styles = [
        f"{prescale},crop={w}:{h}:x='(in_w-out_w)*0.5':y='(in_h-out_h)*(1-{ease})'",
        f"{prescale},crop={w}:{h}:x='(in_w-out_w)*0.5':y='(in_h-out_h)*{ease}'",
        f"{prescale},crop={w}:{h}:x='(in_w-out_w)*{ease}':y='(in_h-out_h)*0.35'",
        f"{prescale},crop={w}:{h}:x='(in_w-out_w)*(1-{ease})':y='(in_h-out_h)*0.40'",
    ]
    vf = random.choice(styles)

    cmd = [
        "ffmpeg", "-y", *lowram_in, "-loop", "1", "-i", img_path,
        "-vf", f"{vf},fps={fps},setsar=1,format=yuv420p",
        "-t", f"{duration:.3f}", "-r", str(fps),
        "-c:v", "libx264", "-preset", "superfast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "17", "-pix_fmt", "yuv420p",
        "-threads", "2", "-an", out_path,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
            return
    except subprocess.CalledProcessError as e:
        err_msg = e.stderr.decode("utf-8", errors="ignore") if e.stderr else str(e)
        print(f"[B-roll] Dynamic crop motion failed ({e.returncode}): {err_msg[:200]}. Falling back to safe scale...")

    # Robust fallback: simple scale and crop without zoompan
    fallback_cmd = [
        "ffmpeg", "-y", *lowram_in, "-loop", "1", "-i", img_path,
        "-vf", f"scale=trunc({w}/2)*2:trunc({h}/2)*2:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1",
        "-t", f"{duration:.3f}", "-r", str(fps),
        "-c:v", "libx264", "-preset", "superfast", "-crf", "17", "-pix_fmt", "yuv420p",
        "-threads", "2", "-an", out_path,
    ]
    try:
        subprocess.run(fallback_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e2:
        print(f"[B-roll] Safe scale also failed ({e2}). Synthesizing fallback video...")
        _pil_placeholder("", w, h, img_path)
        subprocess.run(fallback_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)



# ── Fallback: Pollinations.ai (AI-generated, 4K resolution) ────────────────

def rotate_models_safe(rm, first: str) -> list:
    try:
        return list(rm([first]))
    except Exception:
        return [first]


def _pollinations_image(query: str, img_path: str, w: int = 1080, h: int = 1920) -> bool:
    """Returns True if 4K cinematic stock image was downloaded successfully via Pollinations AI."""
    # V9.37: AI-generated images are AI slop on a real-footage documentary channel (the judge's own rule 6 bans
    # CGI/renders). Off unless explicitly re-enabled; callers fall through to real archival media / the shot hold.
    if os.environ.get("ALLOW_AI_IMAGES", "0") != "1":
        print("[B-roll] AI image fallback disabled (real footage only)")
        return False
    banned_words = {
        "conan", "barbarian", "frankenstein", "godzilla", "monster", "werewolf", "beast",
        "footage", "real", "authentic", "documentary", "megaproject", "construction", "colossal", "machinery"
    }
    if query.strip().startswith("4k cinematic"):
        clean_prompt = query.strip()
    else:
        words = [w for w in re.sub(r'[^a-zA-Z0-9\s]', '', query).split() if len(w) > 2 and w.lower() not in banned_words]
        clean_q = " ".join(words[:8]) if words else query[:60]
        clean_prompt = f"4k cinematic documentary photo of {clean_q}, national geographic photography, hyperrealistic, 8k, highly detailed, photorealistic, no text, no watermark, no slides, no humans"

    req_w, req_h = (w, h) if (w and h) else (1080, 1920)
    encoded_prompt = urllib.parse.quote(clean_prompt[:240])
    for model, t_out in [("flux", 25), ("turbo", 15)]:
        try:
            seed = random.randint(1, 100000)
            url = (
                f"https://image.pollinations.ai/prompt/{encoded_prompt}"
                f"?width={req_w}&height={req_h}&model={model}&nologo=true&seed={seed}"
            )
            r = requests.get(url, timeout=t_out)
            if r.status_code == 200 and len(r.content) > 10_000:
                with open(img_path, "wb") as f:
                    f.write(r.content)
                # Strip Pollinations bottom watermark band before validation
                try:
                    from PIL import Image
                    with Image.open(img_path) as im_p:
                        im_p = im_p.convert("RGB")
                        pw, ph = im_p.size
                        im_p.crop((0, 0, pw, max(100, int(ph * 0.90)))).resize((pw, ph), Image.Resampling.LANCZOS).save(img_path, "JPEG", quality=95)
                except Exception:
                    pass
                if _validate_and_normalize_image(img_path):
                    print(f"[B-roll] Watermark-free Pollinations {model} image download OK.")
                    return True
        except Exception as e:
            print(f"[B-roll] Pollinations {model} failed: {e}")
    return False


# ── Last resort: PIL gradient placeholder ────────────────────────────────────

def _pil_placeholder(query: str, w: int, h: int, img_path: str):
    """
    Renders a bespoke high-contrast Vox-style technical blueprint / evidence frame instead of a
    dark featureless blank screen so visual verification NEVER encounters a dead 0/100 void.
    """
    try:
        from pipeline.editorial_overlays import render_documentary_evidence_plate
        clean_head = _sanitize_broll_query(query or "") or "ARCHIVAL INVESTIGATION"
        render_documentary_evidence_plate(
            headline_text=clean_head,
            accent_hex="#00E5FF",
            w=w,
            h=h,
            out_path=img_path,
            kicker="FIELD EVIDENCE PLATE",
        )
        return
    except Exception:
        pass
    from PIL import Image, ImageDraw
    import numpy as np
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0], arr[:, :, 1], arr[:, :, 2] = 28, 36, 52
    arr[::64, :, :] = np.clip(arr[::64, :, :].astype(np.int16) + 28, 0, 255).astype(np.uint8)
    arr[:, ::64, :] = np.clip(arr[:, ::64, :].astype(np.int16) + 28, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr)
    ImageDraw.Draw(img).ellipse([w // 2 - 220, h // 2 - 220, w // 2 + 220, h // 2 + 220], outline=(0, 229, 255), width=3)
    img.save(img_path, "JPEG", quality=92)


def _make_clean_fallback(query: str) -> str:
    stop_words = {
        "failure", "failed", "breaking", "broken", "broke",
        "damaged", "damage", "collapsed", "collapse", "slipping", "slipped",
        "slip", "during", "mechanism", "problems", "problem", "defect",
        "defective", "faulty", "error", "issue", "issues", "accident",
        "disaster", "ruined", "destroy", "destroyed", "destroying",
        "this", "that", "these", "those", "bizarre", "weird", "crazy",
        "actually", "never", "always", "really", "very",
        "a", "an", "the", "in", "on", "at", "to", "for", "with", "by", "of"
    }
    words = query.lower().split()
    filtered = [w for w in words if w not in stop_words]
    if filtered:
        return " ".join(filtered)
    return query


def _get_video_duration(filepath: str) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        filepath
    ]
    try:
        import subprocess
        return float(subprocess.check_output(cmd).decode().strip())
    except Exception:
        return 0.0

# ── Master fetch function ────────────────────────────────────────────────────


def _extract_collage_to_file(video_path: str, out_path: str) -> bool:
    try:
        from PIL import Image
        import subprocess
        # Get video duration
        cmd_dur = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path
        ]
        duration = float(subprocess.check_output(cmd_dur).decode().strip())
        if duration <= 0:
            return False
            
        # Extract 3 frames past initial 1.5s intro slide (at 25%, 55%, 85% of remaining duration)
        start_offset = 1.5 if duration > 4.0 else 0.0
        rem_dur = max(1.0, duration - start_offset)
        timestamps = [start_offset + rem_dur * 0.25, start_offset + rem_dur * 0.55, start_offset + rem_dur * 0.85]
        frames = []
        import numpy as np
        
        for idx, ts in enumerate(timestamps):
            temp_frame = f"{video_path}_collage_f_{idx}.jpg"
            # Extract frame at ts
            cmd = [
                "ffmpeg", "-y", "-ss", f"{ts:.3f}", "-i", video_path,
                "-vframes", "1", "-f", "image2", temp_frame
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            
            if os.path.exists(temp_frame):
                try:
                    img = Image.open(temp_frame).convert("RGB")
                    arr = np.array(img)
                    mean_lum = float(np.mean(arr))
                    std_lum = float(np.std(arr))
                    # Reject black screens, dark loading screens, or white flash screens
                    if mean_lum < 15.0 or mean_lum > 245.0 or std_lum < 8.0:
                        print(f"[B-roll] Rejecting dark/flash frame at {ts:.2f}s (mean_lum={mean_lum:.1f}, std={std_lum:.1f})")
                        os.remove(temp_frame)
                        continue
                    # Resize to keep aspect ratio but limit size (e.g. height 240)
                    img.thumbnail((320, 240))
                    frames.append((img, temp_frame))
                except Exception:
                    if os.path.exists(temp_frame):
                        os.remove(temp_frame)
                        
        if not frames:
            return False
            
        # Stitch frames horizontally
        widths, heights = zip(*(f[0].size for f in frames))
        total_width = sum(widths)
        max_height = max(heights)
        
        collage = Image.new('RGB', (total_width, max_height))
        x_offset = 0
        for img, path in frames:
            collage.paste(img, (x_offset, 0))
            x_offset += img.size[0]
            # Clean up temp frame
            os.remove(path)
            
        collage.save(out_path, "JPEG", quality=80)
        return True
    except Exception as e:
        print(f"[B-roll] Failed to create collage for {video_path}: {e}")
        return False


def _expand_query(query: str, channel: str, n: int = 5, narration: str = "", topic: str = "") -> list[str]:
    from pipeline.gemini import _post_with_rotation
    from pipeline.config import GEMINI_API_BASE, GEMINI_FLASH
    try:
        context_lines = []
        if topic:
            context_lines.append(f"Video Topic: '{topic}'")
        if narration:
            context_lines.append(f"Segment Narration: '{narration}'")
        context_str = ("\n" + "\n".join(context_lines) + "\n") if context_lines else ""
        prompt_text = (
            f"You are an expert documentary footage archivist. Base Query: '{query}'. Channel Niche: {channel}.{context_str}\n"
            f"Generate {n} SHORT, CONCRETE physical search terms (2-4 words maximum) that describe the ACTUAL physical science, machinery, specimen, or setting depicted in this narration.\n"
            f"CRITICAL RULES:\n"
            f"1. Use ONLY concrete physical objects, scientific apparatus, micrographs, specimens, or camera close-ups (e.g. 'microscope blood cells', 'rattlesnake striking slow motion', 'quantum laser cryostat', 'tunnel boring machine cutterhead').\n"
            f"2. NEVER use abstract metaphors or symbolic phrases (NO 'tiny warriors', 'antidote factory', 'quantum leaps all around', 'mind-blowing', 'concept').\n"
            f"3. Focus on real-world visual proof and authentic documentary footage.\n"
            f"Return ONLY a JSON array of strings."
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
            "generationConfig": {
                "temperature": 0.3,
                "responseMimeType": "application/json",
            },
        }
        resp = None
        from pipeline.gemini import rotate_models as _rmq
        for _qm in rotate_models_safe(_rmq, GEMINI_FLASH):  # V9.42: rotate on quota/overload like every call
            try:
                resp = _post_with_rotation(f"{GEMINI_API_BASE}/models/{_qm}:generateContent?key={{key}}", payload, timeout=30)
                if resp is not None and resp.status_code == 200:
                    break
            except Exception:
                resp = None
                continue
        if resp is None:
            raise RuntimeError("query expansion: no model answered")
        raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        items = json.loads(raw)
        if isinstance(items, list):
            res = []
            for item in items:
                if isinstance(item, str):
                    s = item.strip()
                    if s and s.lower() != query.lower():
                        res.append(s)
            seen = set()
            deduped = []
            for item in res:
                if item.lower() not in seen:
                    seen.add(item.lower())
                    deduped.append(item)
            return deduped
        return []
    except Exception:
        return []


def _score_candidate(item: dict, query: str, target_duration: float = 8.0, topic: str = "", channel: str = "") -> float:
    text_to_check = ""
    # V6: relevance from human-written metadata only (URLs/CDN paths produced false word matches)
    for field in ["title", "tags", "description"]:
        val = item.get(field)
        if isinstance(val, str):
            text_to_check += " " + val
        elif isinstance(val, list):
            text_to_check += " " + " ".join(str(v) for v in val)
    text_lower = text_to_check.lower()

    # Detect domain context from topic, query, and channel
    combined_context = f"{topic} {query} {channel}".lower()
    is_space = is_space_topic(query=query, topic=topic, channel=channel)
    is_nature = any(w in combined_context for w in [
        "ocean", "deep sea", "underwater", "marine", "shark", "whale", "fish", "snailfish", "coelacanth",
        "hydrothermal", "abyss", "trench", "coral", "species", "wildlife", "animal", "biology"
    ])
    is_history = any(w in combined_context for w in [
        "ancient", "roman", "greek", "medieval", "archaeology", "ruins", "pharaoh", "pyramid",
        "empire", "emperor", "gladiator", "antiquity", "century bc"
    ])

    # Disqualify NASA footage completely if the topic is not space
    cand_src = (item.get("source") or "").lower()
    if cand_src == "nasa" and not is_space:
        return -300.0

    # HARD DOMAIN NEGATIVE DISQUALIFIERS (Instant disqualification -200.0)
    if is_space:
        banned_space = [
            "foundry", "steel mill", "steel factory", "metal factory", "blast furnace", "smelting",
            "car factory", "traffic", "highway", "car driving", "modern office", "boardroom",
            "corporate office", "beach sunset", "tropical beach", "palm trees", "bikini",
            "coffee shop", "cocktail", "supermarket", "shopping mall", "skateboarding",
            "fashion model", "yoga", "kitchen cooking", "city skyline", "subway train"
        ]
        for bad in banned_space:
            if bad in text_lower:
                return -200.0

    if is_nature:
        banned_nature = [
            "factory floor", "modern office", "boardroom", "corporate meeting", "traffic jam",
            "highway driving", "assembly line", "warehouse", "nightclub", "casino", "cryptocurrency",
            "soldering", "circuit board", "circuit", "motherboard", "electronics", "technician",
            "computer repair", "hardware", "software", "programmer", "coding", "keyboard",
            "camera repair", "cleaning sensor", "hasselblad", "dslr", "workbench", "workshop",
            "repairman", "mechanic", "car repair", "engine", "welding", "automotive",
            "werewolf", "monster", "barbarian", "conan", "demon", "warlock",
            "piston", "cad", "instrument render", "mechanical render", "acoustic doppler",
            "hydraulic machine", "industrial render", "canister"
        ]
        for bad in banned_nature:
            if bad in text_lower:
                return -300.0

        # Bio-anchor check: if query/topic is microscopic/biological, reject mechanical/hardware footage
        is_bio_micro = any(w in combined_context for w in ["dna", "gene", "protein", "cell", "bacteri", "micro", "organism", "enzyme", "virus"])
        if is_bio_micro:
            has_bio_keyword = any(w in text_lower for w in ["dna", "cell", "bacteri", "micro", "organism", "protein", "enzyme", "biolog", "specimen", "nature", "wildlife", "animal"])
            if not has_bio_keyword:
                return -250.0

    is_engineering = (channel == "engineering") or any(w in (topic or "").lower() for w in ["tunnel", "dam", "bridge", "tbm", "skyscraper", "excavator", "pendulum", "damper", "crane"])
    if is_engineering:
        banned_eng = [
            "satellite payload", "space probe", "bunny suit", "cleanroom", "astronaut",
            "space shuttle", "iss", "orbital", "mars rover", "hubble", "james webb"
        ]
        for bad in banned_eng:
            if bad in text_lower:
                return -300.0

    if is_history:
        banned_history = [
            "modern office", "laptop", "smartphone", "skyscraper", "electric car",
            "jet airliner", "factory floor", "highway traffic"
        ]
        for bad in banned_history:
            if bad in text_lower:
                return -200.0

    # Strict negative household / grocery / party / polysemy slop filter for STEM, Engineering, Business & Nature
    slop_food_appliance = (
        "grocery", "supermarket", "bacon", "sausage", "steak", "burger", "kitchen",
        "baking", "cake", "flour", "cooking", "apron", "washing machine", "laundry",
        "dishwasher", "refrigerator", "fridge", "freezer", "microwave", "toaster", "oven",
        "newsstand", "convenience store", "checkout", "holi powder",
        "powder bowl", "makeup", "lipstick", "fashion model", "vj loop", "disco",
        "party lights", "dj background", "neon tunnel", "abstract tunnel",
        # Stock API lexical polysemy traps ('sled'->gym/husky, 'steel'->guitar, 'catapult'->latrine/carousel)
        "hip sled", "leg press", "squat", "gym workout", "fitness", "husky", "sled dog",
        "snow tube", "toddler", "pedal steel", "guitar", "latrine", "toilet",
        "christmas", "candle", "cricket", "wedding", "carousel", "cemetery", "grave marker",
        "drive-thru", "semi-truck",
    )
    if any(sf in text_lower for sf in slop_food_appliance):
        if not any(k in combined_context for k in ("food", "cooking", "kitchen", "retail", "store", "gym", "fitness", "music", "holiday", "pet", "dog", "sports")):
            return -500.0

    # Extract meaningful subject words (strip generic filler words)
    stop_words = {
        "4k", "1080p", "hd", "footage", "real", "authentic", "cinematic", "video",
        "broll", "the", "and", "for", "with", "from", "into", "that", "this", "science", "laboratory",
        "repair", "process", "mechanism", "action", "structure", "super", "fast", "like", "they", "tiny",
        "close", "closeup", "shot", "view", "macro", "wide", "ground", "background"
    }
    query_words = [w.strip(",.?!:;-()\"'").lower() for w in query.split()]
    meaningful_words = [w for w in query_words if len(w) > 2 and w not in stop_words]
    if not meaningful_words:
        meaningful_words = [w for w in query_words if len(w) > 2]

    # RELEVANCE GATING: Word-boundary match prevents substrings ('car' inside 'carbon') & demands specific coverage
    matches = sum(1 for w in meaningful_words if re.search(r'\b' + re.escape(w), text_lower)) if meaningful_words else 0
    if matches == 0:
        return 0.0
    if len(meaningful_words) >= 3 and matches < 2 and cand_src not in ("nasa", "wikimedia", "wikipedia", "archive", "loc", "cern"):
        # Require >=2 tokens on commercial stock multi-word searches to avoid random single-word matches
        overlap_score = (matches / len(meaningful_words)) * 75.0
    else:
        match_ratio = matches / len(meaningful_words) if meaningful_words else 0.0
        overlap_score = match_ratio * 165.0  # Strong bonus for multi-token semantic entity match

    # Anchor Entity check: if topic has a distinct subject, verify presence
    if topic:
        topic_words = [w.strip(",.?!:;-()\"'").lower() for w in topic.split() if len(w) > 3 and w.lower() not in stop_words]
        if topic_words:
            topic_matches = sum(1 for tw in topic_words if tw in text_lower)
            if topic_matches > 0:
                overlap_score += 50.0  # Big bonus for matching topic subject
            elif is_space and not any(sw in text_lower for sw in ["space", "planet", "nasa", "orbit", "astronomy", "galaxy", "telescope"]):
                return -150.0

        # Latin binomial species matching bonus (e.g. Regimbartia attenuata)
        latin_matches = re.findall(r'\b[A-Z][a-z]{3,}\s+[a-z]{3,}\b', topic)
        if latin_matches:
            for lm in latin_matches:
                parts = lm.lower().split()
                if len(parts) >= 2:
                    genus, species = parts[0], parts[1]
                    if genus in text_lower or species in text_lower:
                        overlap_score += 150.0  # Decisive bonus for exact species discovery match!

    # Negative disqualification for conflicting organisms or generic tourist scenery
    if is_nature:
        if any(w in (topic + " " + query).lower() for w in ["beetle", "attenuata", "coleoptera"]):
            if any(cf in text_lower for cf in ["frog vs fly", "eating fly", "eats fly", "dragonfly", "eating grasshopper", "wasp"]):
                return -300.0  # Instant disqualification on wrong organism
        if any(sc in text_lower for sc in ["postcard from", "walking tour", "travel vlog", "vacation in", "relaxing pond sound", "ambient pond"]):
            return -300.0  # Instant disqualification on scenic filler without subject

    # Negative penalty for watermarked previews, timecode overlays, vlogs, podcasts, reactions
    bad_keywords = [
        "stock footage", "preview", "watermark", "shutterstock", "getty", "pond5", 
        "storyblocks", "adobe stock", "timecode", "sample", "vlog", "podcast", 
        "interview", "talking head", "reaction", "daily vlog", "my day", "unboxing", "review", "vlogger"
    ]
    for bad_w in bad_keywords:
        if bad_w in text_lower:
            overlap_score -= 150.0

    width = item.get("width")
    height = item.get("height")
    res_score = 10.0
    url_str = str(item.get("video_url", "")).lower()
    w_num = float(width) if isinstance(width, (int, float)) and width > 0 else 0.0
    h_num = float(height) if isinstance(height, (int, float)) and height > 0 else 0.0
    max_dim = max(w_num, h_num)

    if max_dim > 0.0:
        # Judge HD tier by longest axis so native 1080x1920 vertical clips match 1920x1080 instead of penalized as sub-720p
        if max_dim >= 3840:
            res_score = 40.0   # 4K Ultra HD top tier
        elif max_dim >= 1920:
            res_score = 30.0   # 1080p Full HD (landscape or native vertical)
        elif max_dim >= 1280:
            res_score = 15.0   # 720p HD
        else:
            res_score = -80.0  # Disqualify sub-720p blurry/grainy clips
    else:
        if "4k" in url_str or "2160p" in url_str:
            res_score = 40.0
        elif "1080p" in url_str or "1920" in url_str:
            res_score = 30.0
        elif "720p" in url_str or "1280" in url_str:
            res_score = 15.0
        elif "480p" in url_str or "360p" in url_str:
            res_score = -80.0
        else:
            res_score = 15.0
            
    dur_score = 10.0
    item_dur = item.get("duration")
    if isinstance(item_dur, (int, float)) and item_dur > 0:
        diff = abs(item_dur - target_duration)
        dur_score = max(0.0, 20.0 - 2.0 * diff)
        
    # Authentic educational and documentary sources prioritized alongside HD stock
    source_weights = {
        "nasa": 40.0,
        "wikimedia": 35.0,
        "wikipedia": 35.0,
        "dvids": 35.0,
        "pexels": 35.0,
        "pixabay": 30.0,
        "youtube": 30.0,
        "archive": 25.0,
        "reddit": 20.0,
        "coverr": 10.0,
        "klipy": 0.0
    }
    source_lower = str(item.get("source", "")).lower()
    source_score = source_weights.get(source_lower, 15.0)
    
    if source_lower == "youtube" and item.get("uploader_handle"):
        source_score += 15.0
    
    return float(overlap_score + res_score + dur_score + source_score)


def sanitize_broll_query(query: str, topic: str = "") -> str:
    """
    Sanitize B-roll query by extracting 2-4 core topic nouns and stripping all
    question words, pronouns, auxiliary verbs, and meta-descriptions that break
    Pixabay (<=100 char limit), Wikimedia, Archive.org, and stock search APIs.
    """
    if not query:
        return ""
    q_clean = re.sub(r'\bcross[-_\s]+section\b', '', query, flags=re.IGNORECASE)
    noise_words = {
        # English question words & pronouns
        "what", "why", "how", "when", "where", "which", "who", "whom", "whose",
        "this", "that", "these", "those", "there", "their", "they", "them", "its", "it",
        "the", "a", "an", "and", "or", "but", "if", "because", "as", "until", "while",
        "does", "do", "did", "doing", "done", "have", "has", "had", "having",
        "with", "from", "into", "under", "over", "more", "most", "some", "such",
        "been", "being", "will", "would", "could", "should", "shall", "might", "must",
        "about", "above", "below", "between", "both", "each", "other", "than", "then",
        # Common narrative verbs that break index lookup
        "conceal", "conceals", "concealing", "reveal", "reveals", "revealing", "revealed",
        "contain", "contains", "containing", "contained", "hold", "holds", "holding", "held",
        "survive", "survives", "surviving", "survived", "dwell", "dwells", "dwelling",
        "inhabit", "inhabits", "inhabiting", "roam", "roams", "roaming", "roamed",
        "cause", "causes", "causing", "caused", "create", "creates", "creating", "created",
        "trigger", "triggers", "triggering", "triggered", "form", "forms", "forming", "formed",
        "rage", "rages", "raging", "raged", "move", "moves", "moving", "moved",
        "travel", "travels", "traveling", "traveled", "reach", "reaches", "reaching", "reached",
        "lie", "lies", "lying", "locate", "located", "exist", "exists", "existing", "existed",
        "make", "makes", "making", "made", "become", "becomes", "becoming", "became",
        # Meta narrative words, sensational adjectives & stock noise
        "violent", "extreme", "super", "massive", "gigantic", "immense", "intense", "harsh",
        "deadly", "rapid", "fast", "slow", "freezing", "burning", "cold", "hot", "huge",
        "animated", "animation", "defect", "defective", "dramatic", "unraveling", "stuck",
        "cross", "section", "burst", "shattered", "shatter", "betraying", "secret", "secrets",
        "flaw", "concept", "visualization", "illustration", "rendering", "cgi", "showing",
        "display", "unearthing", "typing", "close", "up", "closeup", "jarring", "macro", "loop",
        "pumping", "filtering", "survival", "municipal", "system", "process", "footage", "real",
        "authentic", "video", "4k", "1080p", "hd", "bizarre", "mysterious", "incredible",
        "shocking", "unbelievable", "really", "deeply", "actual", "true", "unseen", "look",
        "looks", "looking", "seems", "seemed", "found", "find", "inside", "one", "two", "three"
    }
    q_words = re.findall(r'[a-zA-Z0-9]+', q_clean.lower())
    clean_words = [w for w in q_words if w not in noise_words and len(w) > 2 and not w.isdigit()]
    if not clean_words and topic:
        topic_words = re.findall(r'[a-zA-Z0-9]+', topic.lower())
        clean_words = [w for w in topic_words if w not in noise_words and len(w) > 2 and not w.isdigit()]
    if not clean_words:
        fallback = [w for w in q_words if len(w) > 2 and not w.isdigit()]
        return " ".join(fallback[:3])[:80] if fallback else query[:80]
    return " ".join(clean_words[:4])[:80]


def _sanitize_broll_query(query: str, topic: str = "") -> str:
    return sanitize_broll_query(query, topic=topic)


def _has_baked_text_ocr(frame_path: str) -> bool:
    """
    Uses Tesseract OCR to detect hardcoded subtitle banners, text lines, PowerPoint slides,
    lecture bullet points, or watermark logos across candidate video frames.
    Uses PIL and CLI tesseract (or pytesseract if available), zero cv2 dependency.
    """
    if not frame_path or not os.path.exists(frame_path):
        return False
    try:
        from PIL import Image
        import re, subprocess, tempfile
        try:
            import pytesseract
            has_pytesseract = True
        except ImportError:
            has_pytesseract = False

        with Image.open(frame_path) as orig_im:
            img = orig_im.convert("RGB")
        w, h = img.size

        # If it is a multi-frame collage (w > h * 2), split into individual frame images
        frames = []
        if w > h * 2:
            fw = w // 3
            frames = [
                img.crop((0, 0, fw, h)),
                img.crop((fw, 0, fw * 2, h)),
                img.crop((fw * 2, 0, w, h)),
            ]
        else:
            frames = [img]

        watermark_words = {
            "stocksubmitter", "shutterstock", "watermark", "depositphotos", "dreamstime",
            "gettyimages", "videohive", "pond5", "envato", "rights reserved", "all rights",
            "copyright", "subscribe", "no copyright", "stock footage", "preview",
            "recommendatory", "disclaimer", "investment", "subject to", "terms",
            "upstox", "paytm", "zerodha", "groww", "download", "crystal maze",
            "welcome back", "my channel", "like and share", "bell icon", "patreon",
            "episode", "chapter", "presentation", "lecture", "bullet points", "definition",
            "summary", "overview", "agenda", "slide", "lesson", "diagram", "figure",
            "problem", "solution", "example", "formula",
            "cookie notice", "settings cookie", "en.m.wikipedia", "wikipedia.org", "accept all",
            "cookie policy", "terms of service", "privacy policy", "consent", "confirm settings",
            "browser cookies", "manage cookies"
        }

        def run_ocr(crop_im, psm=6) -> str:
            # Downscale oversized crops before OCR so 1-vCPU runners finish in ~0.3s instead of stalling
            work_im = crop_im
            if max(work_im.size) > 720:
                work_im = work_im.copy()
                work_im.thumbnail((720, 720))
            if has_pytesseract:
                try:
                    cfg = f"--oem 1 --psm {psm} -l eng"
                    return pytesseract.image_to_string(work_im, config=cfg, timeout=3)
                except Exception:
                    pass
            # CLI fallback using tesseract binary directly with a tempfile & 1 thread
            with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp:
                tpath = tmp.name
            try:
                work_im.save(tpath, "JPEG", quality=85)
                cmd = ['tesseract', tpath, 'stdout', '--oem', '1', '--psm', str(psm), '-l', 'eng']
                env_ocr = {**os.environ, "OMP_THREAD_LIMIT": "1"}
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=4, env=env_ocr)
                return res.stdout or ""
            except Exception:
                return ""
            finally:
                if os.path.exists(tpath):
                    try:
                        os.remove(tpath)
                    except Exception:
                        pass

        # V7.3: generic words ("example", "figure", "preview"...) only count when the frame really holds text;
        # alone they are OCR noise on textures / a 2-word lab label and cost us real footage.
        weak_words = {"episode", "chapter", "presentation", "lecture", "bullet points", "definition", "summary",
                      "overview", "agenda", "slide", "lesson", "diagram", "figure", "problem", "solution",
                      "example", "formula", "download", "preview", "terms", "subject to", "investment", "consent"}
        strong_words = watermark_words - weak_words

        def _hit(txt: str, n_words: int) -> bool:
            return any(wm in txt for wm in strong_words) or (n_words >= 5 and any(wm in txt for wm in weak_words))

        for f in frames:
            fw, fh = f.size

            # 1. Full frame check (catches slides, documents, and large banners)
            full_text = run_ocr(f, psm=6).lower()
            words_full = re.findall(r'\b[a-z]{3,}\b', full_text)
            if _hit(full_text, len(words_full)):
                return True
            slide_keywords = {"agenda", "summary", "conclusion", "presentation", "slide", "chapter", "overview", "bullet"}
            if any(sk in full_text for sk in slide_keywords) and len(words_full) >= 5:
                return True
            if len(words_full) >= 20:
                return True

            # 2. Lower subtitle/watermark band check (skips redundant mid/top scans that repeat full_text)
            sub_crop = f.crop((int(fw * 0.05), int(fh * 0.68), int(fw * 0.95), fh))
            sub_text = run_ocr(sub_crop, psm=6).lower()
            sub_words = re.findall(r'\b[a-z]{3,}\b', sub_text)
            if _hit(sub_text, len(sub_words)):
                return True
            if len(sub_words) >= 6:
                return True

        return False
    except Exception:
        return False


def _deep_inspect_video_frames(
    video_path: str,
    query: str = "",
    narration: str = "",
    topic: str = "",
    trusted: bool = False,
) -> tuple[bool, str]:
    """
    Extracts frames across candidate video and performs deep frame-by-frame verification:
    1. Duration & file integrity check
    2. Minimum resolution check (>= 720p)
    3. Luminance check (rejects pure black screens or blown-out white frames)
    4. Multi-crop Tesseract OCR check (rejects slides, presentations, intro text, subtitles)
    5. Gemini Flash Vision check on sample frames (rejects talking heads, vloggers, unrelated content)
    Returns (is_valid, reason). Zero cv2 dependency.
    """
    if not video_path or not os.path.exists(video_path) or os.path.getsize(video_path) < 10_000:
        return False, "Video file missing or corrupt (<10KB)"

    total_dur = _get_video_duration(video_path)
    if total_dur < 1.0:
        return False, f"Video duration too short ({total_dur:.2f}s)"

    # Resolution check (reject low-res/muddy 240p/360p upscaled videos)
    try:
        cmd_res = [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=s=x:p=0", video_path
        ]
        res_out = subprocess.check_output(cmd_res, text=True, timeout=5).strip()
        if res_out and "x" in res_out:
            dims = [int(dim) for dim in res_out.split("x") if dim.isdigit()]
            if len(dims) >= 2:
                vw, vh = dims[0], dims[1]
                if max(vw, vh) < 480 or min(vw, vh) < 320:
                    return False, f"Resolution too low ({vw}x{vh} < 360p minimum)"
    except Exception as e_res:
        pass

    from PIL import Image
    import numpy as np, tempfile

    # Sample 3 timestamps across duration: 15%, 50%, 85% at 540p for fast CPU extraction & OCR
    sample_timestamps = [
        max(0.1, total_dur * 0.15),
        max(0.3, total_dur * 0.50),
        max(0.5, min(total_dur - 0.2, total_dur * 0.85)),
    ]

    temp_frames = []
    frame_bytes_list = []

    try:
        for idx, ts in enumerate(sample_timestamps):
            with tempfile.NamedTemporaryFile(suffix=f"_frame_{idx}.jpg", delete=False) as tf:
                frame_file = tf.name
            temp_frames.append(frame_file)

            cmd = [
                "ffmpeg", "-y", "-threads", "2", "-ss", f"{ts:.3f}",
                "-i", video_path,
                "-vf", "scale=-2:540",
                "-vframes", "1",
                "-q:v", "2",
                frame_file
            ]
            try:
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
            except subprocess.TimeoutExpired:
                return False, f"Frame extraction timed out at t={ts:.2f}s"

            if not os.path.exists(frame_file) or os.path.getsize(frame_file) < 1000:
                return False, f"Failed to extract frame at t={ts:.2f}s"

            try:
                with Image.open(frame_file) as im:
                    gray = np.array(im.convert("L"))
            except Exception:
                return False, f"Frame at t={ts:.2f}s corrupted"

            # 1. Fast luminance and blank/murky featureless screen checks
            mean_lum = float(np.mean(gray))
            std_lum = float(np.std(gray))
            if std_lum < 12.0 or (mean_lum < 48.0 and std_lum < 14.0):
                # V7.2: backlit high-speed footage (white field, small sharp subject) has low std but strong
                # edges; a truly blank/flat frame has none. Only reject when edges are absent too.
                _g = gray.astype(np.int16)
                _edges = (np.abs(np.diff(_g, axis=1))[:-1, :] + np.abs(np.diff(_g, axis=0))[:, :-1]) > 30
                try:
                    from pipeline.vision_match import is_dark_subject as _ids
                    _dark_ok = trusted or _ids(f"{topic} {narration} {query}")
                except Exception:
                    _dark_ok = False
                if (std_lum < 3.0 or mean_lum < 6.0) if _dark_ok else (float(_edges.mean()) < 0.006 or std_lum < 3.0):
                    return False, f"Blank or dark featureless screen at t={ts:.2f}s (mean={mean_lum:.1f}, std={std_lum:.1f})"

            frac_white = float(np.mean(gray > 225))
            _gw = gray.astype(np.int16)
            _edge_w = float(((np.abs(np.diff(_gw, axis=1))[:-1, :] + np.abs(np.diff(_gw, axis=0))[:, :-1]) > 30).mean())
            # V7.3: white-backdrop studio / backlit lab footage with a real subject has edges; blank slides don't
            if ((mean_lum > 205.0 and std_lum < 35.0) or frac_white > 0.55) and (frac_white > 0.92 or _edge_w < 0.004):
                return False, f"Blank white screen detected at t={ts:.2f}s (mean={mean_lum:.1f}, std={std_lum:.1f}, frac_white={frac_white:.2f})"

            combined_text = f"{topic} {narration} {query}".lower()
            is_wildlife = bool(re.search(
                r"\b(?:rat|rodent|beetle|ant|ants|snake|worm|shark|squid|spider|bird|fish|"
                r"animal|mammal|predator|insect|frog|elephant|hyena|creature|organism)\b",
                combined_text,
            ))
            p10, p90 = float(np.percentile(gray, 10)), float(np.percentile(gray, 90))
            contrast = p90 - p10
            if not trusted and is_wildlife and contrast < 40.0 and mean_lum < 80.0:
                return False, f"Murky low-contrast empty frame at t={ts:.2f}s (contrast={contrast:.1f}, mean={mean_lum:.1f}) for wildlife topic"

            with open(frame_file, "rb") as fh:
                frame_bytes_list.append(fh.read())

        # 2. Fast NumPy heuristic check BEFORE slow OCR (avoids tesseract on rejected bars/walls/blur)
        try:
            from pipeline.vision_match import _heuristic_frame_check
            h_ok, h_reason = _heuristic_frame_check(frame_bytes_list, topic=topic, narration=narration, query=query, trusted=trusted)
            if not h_ok:
                return False, h_reason
        except Exception:
            pass

        # 3. Skip redundant Tesseract OCR on already-trusted stock sources
        if not trusted:
            for ocr_idx, tf_path in enumerate(temp_frames[:2]):
                if _has_baked_text_ocr(tf_path):
                    return False, f"Baked text / presentation slide detected in frame {ocr_idx}"

        # 4. Gemini Flash Vision check on extracted frames
        if (narration or query) and len(frame_bytes_list) >= 2:
            try:
                from pipeline.vision_match import verify_video_frames
                selected_frames = [frame_bytes_list[0], frame_bytes_list[1], frame_bytes_list[2]] if len(frame_bytes_list) >= 3 else frame_bytes_list
                is_valid, vision_reason = verify_video_frames(selected_frames, narration, query, topic=topic, trusted=trusted)
                if not is_valid:
                    return False, f"Vision rejected frames: {vision_reason}"
            except Exception as e_v:
                print(f"[B-roll] Vision verification exception: {e_v}. Strictly rejecting candidate.")
                return False, f"Vision verification exception: {e_v}"

        return True, "All frame inspections passed"

    finally:
        for f in temp_frames:
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass


def _candidate_fingerprint(item: dict) -> str:
    url = str(item.get("video_url", "")).strip()
    title = str(item.get("title", "")).strip().lower()
    yt_m = re.search(r'(?:v=|youtu\.be/|shorts/)([a-zA-Z0-9_-]{11})', url)
    if yt_m:
        return f"yt:{yt_m.group(1)}"
    red_m = re.search(r'comments/([a-zA-Z0-9]+)', url)
    if red_m:
        return f"reddit:{red_m.group(1)}"
    pex_m = re.search(r'pexels[^\d]*(\d+)', url)
    if pex_m:
        return f"pexels:{pex_m.group(1)}"
    pix_m = re.search(r'pixabay[^\d]*(\d+)', url)
    if pix_m:
        return f"pixabay:{pix_m.group(1)}"
    if title and len(title) > 8:
        title_slug = re.sub(r'[^a-z0-9]', '', title)[:30]
        return f"title:{title_slug}"
    return url.split("?")[0].rstrip("/")


MEDIA_LEDGER_PATH = os.environ.get("MEDIA_LEDGER_PATH", "media_ledger.json")
MEDIA_LEDGER_KEEP = 400


def _ledger_load() -> set[str]:
    """V6.1: per-channel clip ledger that SURVIVES runs (output/ is wiped every run), so a channel
    never reuses a clip from its last ~400 picks. Lives in the channel dir, not output/."""
    try:
        with open(MEDIA_LEDGER_PATH, "r") as f:
            return set(json.load(f))
    except Exception:
        return set()


def _ledger_add(fp: str) -> None:
    if not fp or not re.match(r"^(pexels|pixabay|yt|coverr|nasa|title):", fp):
        return
    try:
        cur = []
        if os.path.exists(MEDIA_LEDGER_PATH):
            with open(MEDIA_LEDGER_PATH, "r") as f:
                cur = json.load(f)
        if fp not in cur:
            cur = (cur + [fp])[-MEDIA_LEDGER_KEEP:]
            with open(MEDIA_LEDGER_PATH, "w") as f:
                json.dump(cur, f)
    except Exception:
        pass


def _mark_used_url(u: str, used_urls: set[str] | None = None):
    if not u or not isinstance(u, str):
        return
    u = u.strip()
    if not u:
        return
    _ledger_add(u)
    if used_urls is not None:
        try:
            from pipeline.open_sources import media_tokens as _mtok
            used_urls.update(_mtok(u))
        except Exception:
            used_urls.add(u)
    try:
        os.makedirs("output", exist_ok=True)
        cur = []
        ufile = "output/.used_media_urls.json"
        if os.path.exists(ufile):
            with open(ufile, "r") as f:
                cur = json.load(f)
        if u not in cur:
            cur.append(u)
            with open(ufile, "w") as f:
                json.dump(cur, f)
    except Exception:
        pass


def _maybe_extract_shot_b(
    segment_index: int,
    primary_video_path: str,
    w: int,
    h: int,
    duration: float,
    channel: str,
    secondary_ready_paths: list[str] | None = None,
    fallback_candidates: list[dict] | None = None,
    budget_fn=None,
    used_urls: set[str] | None = None,
    query: str = "",
    narration: str = "",
    topic: str = "",
    alt_queries: list[str] | None = None,
) -> None:
    """Extracts secondary sub-shot output/broll_{i}_b.mp4 when duration > 3.6s so cuts stay <= 3.5s."""
    if duration <= 3.6:
        return
    b_out = f"output/broll_{segment_index}_b.mp4"
    b_dur = round(max(1.8, duration * 0.48), 2)
    if secondary_ready_paths:
        for sec_p in secondary_ready_paths:
            if sec_p and os.path.exists(sec_p) and os.path.getsize(sec_p) > 10_000:
                print(f"[B-roll] Extracting Shot B from pre-verified candidate: {sec_p}")
                _image_to_ken_burns_video(sec_p, b_out, w, h, b_dur, niche=channel, start_offset=0.5)
                if os.path.exists(b_out) and os.path.getsize(b_out) > 10_000:
                    return
    if fallback_candidates and not (budget_fn and budget_fn()):
        for cand_idx, cand in enumerate(fallback_candidates[:2]):
            if budget_fn and budget_fn():
                break
            c_url_low = str(cand.get("video_url", "")).lower().split("?")[0]
            if c_url_low.endswith((".webm", ".ogv")):
                continue
            sec_tmp = f"output/temp_video_{segment_index}_b_{cand_idx}.mp4"
            try:
                if _download_video_robust(
                    cand["video_url"], sec_tmp, f"{segment_index}_b",
                    candidate_info=cand, query=query, narration=narration, topic=topic
                ):
                    ok_b, _ = _deep_inspect_video_frames(sec_tmp, query=query, narration=narration, topic=topic)
                    if ok_b:
                        _mark_used_url(cand["video_url"], used_urls)
                        _mark_used_url(_candidate_fingerprint(cand), used_urls)
                        print(f"[B-roll] Extracting Shot B from verified candidate {cand_idx}")
                        _image_to_ken_burns_video(sec_tmp, b_out, w, h, b_dur, niche=channel, start_offset=0.5)
                        if os.path.exists(b_out) and os.path.getsize(b_out) > 10_000:
                            return
            finally:
                if os.path.exists(sec_tmp):
                    try:
                        os.remove(sec_tmp)
                    except Exception:
                        pass
    is_vid_primary = os.path.splitext(primary_video_path)[1].lower() in (".mp4", ".webm", ".mov", ".mkv", ".ogv")
    if is_vid_primary:
        total_dur = _get_video_duration_fast(primary_video_path)
        if total_dur >= 7.0:
            cut_offset = round(min(max(2.5, total_dur - b_dur - 0.3), total_dur * 0.56), 2)
            print(f"[B-roll] Extracting Shot B jump-cut at offset {cut_offset:.2f}s / {total_dur:.2f}s")
            _image_to_ken_burns_video(primary_video_path, b_out, w, h, b_dur, niche=channel, start_offset=cut_offset)
            if os.path.exists(b_out) and os.path.getsize(b_out) > 10_000:
                return
    else:
        # Try fetching a distinct secondary archival angle photo if alt_queries provided & within budget
        sec_img = f"output/broll_{segment_index}_b_src.jpg"
        if alt_queries and not (budget_fn and budget_fn()) and narration:
            for aq in alt_queries[1:3]:
                if aq and _wikipedia_hd_image(aq, sec_img, used_urls=used_urls, topic=topic, narration=narration):
                    print(f"[B-roll] Secured verified alternate angle photo Shot B ('{aq}').")
                    return
        # Save 2.5D archival cutout / detail punch-in source output/broll_{i}_b_src.jpg (zero double-encode)
        if os.path.exists(primary_video_path) and os.path.getsize(primary_video_path) > 10_000:
            try:
                # V6.1: picture-in-picture "print lift" over a blurred copy reads as slop -> opt-in only;
                # default falls through to a full-bleed punch-in crop of the still (moved by the camera pass).
                if os.environ.get("ALLOW_PRINT_LIFT", "0") != "1":
                    raise RuntimeError("print lift disabled")
                from pipeline.editorial_overlays import render_archival_print_lift
                from pipeline.config import get_channel_profile
                accent_hex = get_channel_profile(channel).get("badge_border", "#00E5FF")
                if render_archival_print_lift(primary_video_path, accent_hex, w, h, sec_img, kicker=""):
                    print(f"[B-roll] Saved 2.5D archival print cutout Shot B for seg {segment_index}")
                    return
            except Exception:
                pass
            try:
                from PIL import Image
                with Image.open(primary_video_path) as im_src:
                    im_src = im_src.convert("RGB")
                    iw, ih = im_src.size
                    cw_d, ch_d = max(200, int(iw * 0.68)), max(200, int(ih * 0.68))
                    dx = int((iw - cw_d) * 0.5)
                    dy = int((ih - ch_d) * 0.28)
                    im_src.crop((dx, dy, dx + cw_d, dy + ch_d)).save(sec_img, "JPEG", quality=93)
                print(f"[B-roll] Saved macro detail punch-in source Shot B for seg {segment_index} (zero double-encode)")
            except Exception:
                pass


def fetch_broll(query: str, format_type: str, segment_index: int, duration: float = 6.0, narration: str = "", alt_queries: list[str] | None = None, used_urls: set[str] | None = None, channel: str = "general", topic: str = "", budget_seconds: int | None = None) -> str:
    """
    Unified B-roll candidate ranking across multiple platforms (Reddit & YouTube prioritized, Coverr, Pexels, Pixabay, NASA, Wikimedia)
    using Gemini Vision matching and URL de-duplication. Ensures deterministic GC cleanup on return.
    """
    try:
        return _fetch_broll_core(
            query=query, format_type=format_type, segment_index=segment_index,
            duration=duration, narration=narration, alt_queries=alt_queries,
            used_urls=used_urls, channel=channel, topic=topic, budget_seconds=budget_seconds,
        )
    finally:
        gc.collect()


def fetch_best_open_image_batch(
    query: str,
    img_path: str,
    segment_index: int = 0,
    narration: str = "",
    topic: str = "",
    channel: str = "general",
    format_type: str = "short",
    used_urls: set[str] | None = None,
    min_score: int = 68,
) -> dict | None:
    """V11.5 parallel multi-source open image acquisition + CLIP shortlist + single-batch Gemini Vision.

    Replaces slow 1-by-1 image guessing across Wikimedia Bitmaps, Openverse, iNaturalist, Pexels & Pixabay Photos.
    Downloads up to 12 thumbs in parallel, shortlists top 6 via local MobileCLIP, scores once via Vision,
    validates dimensions + visual dedup, and writes full CC attribution sidecar before returning winning dict.
    """
    from pipeline import open_sources as _osrc
    from pipeline import visual_dedup as _vd
    from pipeline.vision_match import vision_rank_broll_detailed
    from PIL import Image
    import io

    orientation = "portrait" if format_type == "short" else "landscape"
    ex_urls = set(used_urls or ()) | set(_REJECTED_WIKI_IMAGE_URLS)
    cands = _osrc.search_open_images(
        query=query, subject=_sanitize_broll_query(topic), niche=channel, n_per=4, exclude_urls=ex_urls, orientation=orientation
    )
    if not cands:
        return None
    print(f"[OpenImg] Segment {segment_index}: gathered {len(cands)} photo candidate(s) across "
          f"{sorted({c.get('source', '?') for c in cands})}")

    def _grab_thumb(item):
        idx, c = item
        tu = c.get("thumb_url") or c.get("url") or ""
        try:
            r = requests.get(tu, headers={"User-Agent": WIKIMEDIA_USER_AGENT}, timeout=8)
            if r.status_code != 200 or len(r.content) < 2500:
                return (idx, None)
            im = Image.open(io.BytesIO(r.content)).convert("RGB")
            im.thumbnail((420, 420))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
            return (idx, buf.getvalue())
        except Exception:
            return (idx, None)

    valid_cands, thumbs = [], []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for idx, tb in sorted(ex.map(_grab_thumb, list(enumerate(cands[:14]))), key=lambda x: x[0]):
            if tb:
                valid_cands.append(cands[idx])
                thumbs.append(tb)
    if not valid_cands:
        return None

    if len(valid_cands) > 6:
        try:
            from pipeline import clip_rank
            hints = [h for h in (narration[:180], query, topic) if h]
            sim = clip_rank.similarity(thumbs, hints)
            if sim is not None:
                cs = sim.max(axis=1)
                top_idx = sorted(range(len(valid_cands)), key=lambda i: -float(cs[i]))[:6]
                valid_cands = [valid_cands[i] for i in top_idx]
                thumbs = [thumbs[i] for i in top_idx]
        except Exception:
            valid_cands, thumbs = valid_cands[:6], thumbs[:6]
        finally:
            try:
                from pipeline import clip_rank
                clip_rank.release()
            except Exception:
                pass

    if format_type == "short":
        from pipeline.vision_match import _center_9_16
        thumbs = [_center_9_16(tb) for tb in thumbs]
    best_idx, match_found, scores = vision_rank_broll_detailed(
        thumbs, narration or query, query, topic=topic, titles=[str(c.get("title") or "") for c in valid_cands]
    )
    scored = []
    for i, c in enumerate(valid_cands):
        sc = int(scores[i]) if i < len(scores or []) else 0
        if match_found and i == best_idx and sc < min_score:
            sc = min_score
        c["_vscore"] = sc
        scored.append((sc, c))
    scored.sort(key=lambda x: -x[0])
    print(f"[OpenImg] Segment {segment_index}: batch scores = "
          + ", ".join(f"{c.get('source')}:{sc}" for sc, c in scored[:6]))

    for sc, chosen in scored:
        if sc < min_score:
            break
        u = chosen.get("url") or ""
        try:
            r_hi = requests.get(u, headers={"User-Agent": WIKIMEDIA_USER_AGENT}, timeout=15)
            if r_hi.status_code != 200 or len(r_hi.content) <= 10_000:
                continue
            with open(img_path, "wb") as f_out:
                f_out.write(r_hi.content)
            if not _validate_and_normalize_image(img_path):
                _REJECTED_WIKI_IMAGE_URLS.add(u)
                continue
            is_dup, dup_i, dup_d = _vd.is_visual_duplicate(img_path, segment_index)
            if is_dup:
                print(f"[OpenImg] Segment {segment_index}: rejected visual duplicate of Seg {dup_i + 1} (diff={dup_d:.1f})")
                try:
                    os.remove(img_path)
                except OSError:
                    pass
                continue
            if used_urls is not None:
                used_urls.add(u)
            _save_broll_source_meta(segment_index, f"{str(chosen.get('source', 'ARCHIVE')).upper()} // PHOTO", u)
            try:
                with open(f"output/broll_{segment_index}_credit.json", "w") as cf:
                    json.dump({
                        "source": chosen.get("source", ""),
                        "uploader_name": chosen.get("author") or chosen.get("source", ""),
                        "video_url": chosen.get("page_url") or u,
                        "title": chosen.get("title") or query,
                        "license": chosen.get("license") or "",
                        "license_url": chosen.get("license_url") or "",
                    }, cf)
                with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
                    json.dump({"matched_query": chosen.get("title") or query, "source": chosen.get("source", ""),
                               "vscore": sc}, wf)
            except Exception:
                pass
            print(f"[OpenImg] Segment {segment_index}: secured {chosen.get('source')} photo '{str(chosen.get('title'))[:45]}' vscore={sc}")
            return chosen
        except Exception:
            continue
    return None


def _fetch_broll_core(query: str, format_type: str, segment_index: int, duration: float = 6.0, narration: str = "", alt_queries: list[str] | None = None, used_urls: set[str] | None = None, channel: str = "general", topic: str = "", budget_seconds: int | None = None) -> str:
    orientation = "portrait" if format_type == "short" else "landscape"
    out_path    = f"output/broll_{segment_index}.mp4"
    img_path    = f"output/broll_{segment_index}.jpg"
    w, h        = (1080, 1920) if format_type == "short" else (1920, 1080)
    budget_default = "100" if format_type == "short" else "240"
    budget_seconds = int(budget_seconds) if budget_seconds is not None else int(os.environ.get("BROLL_SEGMENT_BUDGET_SECONDS", budget_default))
    if os.environ.get("FAST_BROLL_FALLBACK") == "1":
        budget_seconds = min(budget_seconds, 45)
    deadline = time.monotonic() + budget_seconds
    _cap_s = max(budget_seconds * 1.4, 130) if format_type == "short" else max(budget_seconds * 1.6, 300)
    if os.environ.get("FAST_BROLL_FALLBACK") == "1":
        _cap_s = min(_cap_s, 120)
    seg_hard_deadline = time.monotonic() + _cap_s

    # Synchronize used_urls with disk-backed cross-segment registry
    try:
        os.makedirs("output", exist_ok=True)
        ufile = "output/.used_media_urls.json"
        if os.path.exists(ufile):
            with open(ufile, "r") as uf:
                disk_urls = set(json.load(uf))
                if used_urls is not None:
                    used_urls.update(disk_urls)
    except Exception:
        pass

    # If topic is not provided, try reading from output/topic.json
    if not topic and os.path.exists("output/topic.json"):
        try:
            with open("output/topic.json", "r") as tf:
                topic_data = json.load(tf)
                topic = topic_data.get("topic", "")
        except Exception:
            pass

    os.makedirs("output", exist_ok=True)
    is_space_active = is_space_topic(query=query, topic=topic, channel=channel)
    is_space_topic_flag = is_space_active

    # Return cached clip if already valid before clearing sidecar metadata
    if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
        print(f"[B-roll] Segment {segment_index}: using cached clip.")
        return out_path

    # Ensure any stale credit/source/winner metadata from previous attempts is wiped
    for f_stale in [
        f"output/broll_{segment_index}_b.mp4",
        f"output/broll_{segment_index}_b_src.jpg",
        f"output/broll_{segment_index}_credit.json",
        f"output/broll_{segment_index}_source.json",
        f"output/broll_{segment_index}_winner.json",
        f"output/broll_{segment_index}_0_credit.json",
        f"output/broll_{segment_index}_1_credit.json",
        f"output/broll_{segment_index}_2_credit.json",
        f"output/broll_{segment_index}_3_credit.json",
    ]:
        if os.path.exists(f_stale):
            try:
                os.remove(f_stale)
            except Exception:
                pass

    # ── V7 precision engine first: literal licensed stock + vision strips + subject hold ──
    try:
        from pipeline import precision_broll
        _pp = precision_broll.fetch(query, format_type, segment_index, duration, narration,
                                    alt_queries, used_urls, channel, topic)
        if _pp:
            return _pp
    except Exception as _pe:
        print(f"[Precision] engine error seg {segment_index}: {_pe}")

    def budget_exceeded() -> bool:
        if time.monotonic() <= deadline:
            return False
        print(f"[B-roll] Segment {segment_index}: time budget exceeded ({budget_seconds}s). Using fast fallback.")
        return True

    # Build fallback queries with sanitization
    sanitized_q = _sanitize_broll_query(query)
    clean_fallback = _make_clean_fallback(query)
    general_fallback = sanitized_q or query
    
    # Only keep compact, high-intent queries (strip long conversational sentences)
    queries_to_try = [sanitized_q, clean_fallback]
    if len(query.split()) <= 4 and query.lower() not in [x.lower() for x in queries_to_try if x]:
        queries_to_try.append(query)

    if alt_queries:
        for q in alt_queries:
            sq = _sanitize_broll_query(q)
            if sq and sq not in queries_to_try:
                queries_to_try.append(sq)
        
    # Generate ultra-targeted 2-3 noun keyword queries for search APIs
    stop_stock = {"4k", "1080p", "hd", "footage", "real", "authentic", "video", "discovery", "breakthrough", "logic", "superposition", "unprecedented", "fundamental", "revolution"}
    core_nouns = [w for w in re.sub(r'[^a-zA-Z0-9\s]', '', query).split() if len(w) > 2 and w.lower() not in stop_stock]
    if len(core_nouns) >= 2:
        anchor = core_nouns[0]
        q_pair1 = " ".join(core_nouns[:2])
        q_pair2 = f"{anchor} {core_nouns[-1]}"  # Retain anchor noun so subject entity is NEVER lost
        if q_pair1 not in queries_to_try: queries_to_try.insert(0, q_pair1)
        if q_pair2 not in queries_to_try: queries_to_try.insert(1, q_pair2)
    if len(core_nouns) >= 3:
        q_tri = " ".join(core_nouns[:3])
        if q_tri not in queries_to_try: queries_to_try.insert(0, q_tri)

    def _passes_dedup(media_path: str, src_lbl: str = "") -> bool:
        try:
            from pipeline import visual_dedup as _vd
            _is_dup, _dup_i, _dup_d = _vd.is_visual_duplicate(media_path, segment_index)
            if _is_dup:
                print(f"[B-roll] Segment {segment_index}: rejected {src_lbl or 'candidate'} — visual duplicate of Seg {_dup_i + 1} (diff={_dup_d:.1f})")
                return False
        except Exception:
            pass
        return True

    if not budget_exceeded():
        expanded = _expand_query(sanitized_q or query, channel=channel, n=4, narration=narration, topic=topic)
        queries_to_try.extend(expanded)

    candidates = []

    if os.environ.get("BROLL_REPAIR_MODE") == "1" and os.environ.get("SKIP_DUP_WEB_SCAN") != "1" and not budget_exceeded():
        try:
            from pipeline import open_sources as _osrc
            _issue_hint = os.environ.get(f"BROLL_ISSUE_{segment_index}", "")
            _angles, _web_cands = _osrc.diverse_web_broll_scan(
                subject=topic or query, narration=narration, query=sanitized_q or query,
                niche=channel, issue=_issue_hint, exclude_ids=used_urls, n_per=4,
            )
            for _aq in _angles:
                _saq = _sanitize_broll_query(_aq)
                if _saq and _saq not in queries_to_try:
                    queries_to_try.insert(0, _saq)
            for _wc in _web_cands:
                if not _wc.get("url"):
                    continue
                _pfs = [u for _, u in (_wc.get("preview_frames") or []) if u]
                candidates.append({
                    "source": _wc.get("source", "Archive"),
                    "video_url": _wc["url"],
                    "thumb_url": _pfs[0] if _pfs else "",
                    "preview_pics": _pfs,
                    "title": _wc.get("title", ""),
                    "tags": _wc.get("tags") or [],
                    "width": _wc.get("width"),
                    "height": _wc.get("height"),
                    "duration": _wc.get("duration") or 0.0,
                    "page_url": _wc.get("page_url") or "",
                    "license": _wc.get("license") or "",
                    "uploader_name": _wc.get("author") or _wc.get("source", ""),
                })
            if _web_cands:
                print(f"[B-roll] Segment {segment_index}: diverse web scan pre-loaded {len(_web_cands)} candidates ({sorted({c.get('source') for c in _web_cands})}).")
        except Exception as _dwe:
            print(f"[B-roll] Diverse web scan note: {_dwe}")

    if os.environ.get("ENABLE_ENTITY_HARVESTER") == "1" and not budget_exceeded():
        try:
            from pipeline.video_harvester_engine import get_video_harvester
            harvester = get_video_harvester()
            profile, harvested = harvester.harvest_for_sentence(narration or query, niche=channel, max_candidates=6, topic=topic)
            if harvested:
                print(f"[B-roll] Segment {segment_index}: Entity Harvester identified anchor '{profile.anchor_entity}' ({profile.entity_category}) with {len(harvested)} verified authentic candidates.")
                for hc in harvested:
                    cand_dict = {
                        "source": hc.platform.capitalize(),
                        "video_url": hc.stream_url or hc.url,
                        "thumb_url": hc.thumbnail_url or (f"https://img.youtube.com/vi/{hc.id}/hqdefault.jpg" if "youtube" in hc.platform.lower() else ""),
                        "title": hc.title,
                        "description": hc.description,
                        "duration": hc.duration,
                        "uploader_name": hc.channel_name,
                        "uploader_handle": hc.channel_name if str(hc.channel_name).startswith(("@", "u/")) else f"@{hc.channel_name}",
                        "channel_url": hc.url,
                        "_score": float(hc.score + 50.0)
                    }
                    candidates.append(cand_dict)
        except Exception as e_harv:
            print(f"[B-roll] Entity Harvester note: {e_harv}")

    # Deduplicate final query list (case-insensitive while preserving order)
    seen_q = set()
    queries_to_try_dedup = []
    for q in queries_to_try:
        if q and q.lower() not in seen_q:
            seen_q.add(q.lower())
            queries_to_try_dedup.append(q)
    queries_to_try = queries_to_try_dedup

    # Prioritize authentic institutional archives first across all channels (100% unblocked on cloud runners)
    CHANNEL_SOURCE_PRIORITY = {
        "mystery":     ["wikimedia", "archive", "youtube", "pexels", "pixabay"],
        "history":     ["wikimedia", "archive", "youtube", "pexels", "pixabay"],
        "nature":      ["wikimedia", "youtube", "pexels", "pixabay"],
        "science":     (["nasa"] if is_space_active else []) + ["wikimedia", "youtube", "pexels", "pixabay", "archive"],
        "space":       ["nasa", "wikimedia", "youtube", "archive", "pexels", "pixabay"],
        "engineering": (["nasa"] if is_space_active else []) + ["wikimedia", "youtube", "pexels", "pixabay", "dvids", "archive"],
        "business":    ["youtube", "pexels", "pixabay", "wikimedia", "archive"],
        "military":    ["dvids", "archive", "wikimedia", "youtube", "pexels"],
        "general":     ["wikimedia", "youtube", "pexels", "pixabay", "archive"],
    }

    _yt_queries_seen: set[str] = set()

    def run_source_query(source: str, q: str) -> list[dict]:
        try:
            if source == "reddit":
                return _reddit_candidates(q, n=4, channel=channel)
            elif source == "youtube":
                _yt_queries_seen.add(str(q or "").strip().lower())
                return _youtube_candidates(q, n=5, topic=topic, narration=narration)
            elif source == "nasa":
                if not NASA_BROLL_ENABLED or not is_space_active:
                    return []
                return _nasa_candidates(q, n=3, topic=topic, channel=channel)
            elif source == "wikimedia":
                return _wikimedia_candidates(q, n=3)
            elif source == "dvids":
                return _dvids_candidates(q, n=3)
            elif source == "coverr":
                if not COVERR_API_KEY:
                    return []
                return _coverr_candidates(q, orientation, n=2)
            elif source == "klipy":
                if not KLIPY_API_KEY:
                    return []
                return _klipy_candidates(q, n=2)
            elif source == "pexels":
                if not PEXELS_API_KEY:
                    return []
                return _pexels_candidates(q, orientation, n=2)
            elif source == "pixabay":
                if not PIXABAY_API_KEY:
                    return []
                return _pixabay_candidates(q, n=2)
            elif source == "archive":
                return _archive_candidates(q, n=3)
        except Exception as e:
            print(f"[B-roll] Source {source} query '{q}' failed: {e}")
        return []

    sources = list(CHANNEL_SOURCE_PRIORITY.get(channel, CHANNEL_SOURCE_PRIORITY["general"]))
    # V6 licensing policy: licensed stock + PD archives first, YouTube only via Creative Commons filter
    for _lic_src in ("pexels", "pixabay", "coverr"):
        if _lic_src not in sources:
            sources.append(_lic_src)
    try:
        from pipeline.media_policy import reorder_sources
        sources = reorder_sources(sources)
    except Exception as _lp_err:
        print(f"[B-roll] media policy note: {_lp_err}")
    if _YOUTUBE_DL_DISABLED and "youtube" in sources:
        sources = [s for s in sources if s != "youtube"]
    # Round-robin fast HTTP API sources before yt-dlp so Pexels/Pixabay/Coverr/Wikimedia/DVIDS never starve behind slow subprocesses
    fast_sources = [s for s in sources if s != "youtube"]
    slow_sources = [s for s in sources if s == "youtube"]
    tasks = []
    if not budget_exceeded():
        for qi in range(min(5, len(queries_to_try))):
            for source in fast_sources:
                tasks.append((source, queries_to_try[qi]))
        for qi in range(min(3, len(queries_to_try))):
            for source in slow_sources:
                tasks.append((source, queries_to_try[qi]))

    seen_gathering = set()
    source_counts = {src: 0 for src in sources}

    if tasks:
        # Cap total per-segment fallback time without reviving an already-expired budget
        deadline = min(seg_hard_deadline, max(deadline, time.monotonic() + min(budget_seconds, 90)))
    remaining_budget = max(15.0, deadline - time.monotonic())
    timeout = max(12, min(35, int(remaining_budget * 0.45)))

    gather_workers = max(4, min(6, len(tasks))) if tasks else 1
    if tasks:
        print(f"[B-roll] Segment {segment_index}: starting parallel candidate gathering ({len(tasks)} tasks, workers={gather_workers}, timeout={timeout}s) for sources: {sources}...")

    executor = ThreadPoolExecutor(max_workers=gather_workers)
    try:
        future_to_info = {}
        for source, q in tasks:
            f = executor.submit(run_source_query, source, q)
            future_to_info[f] = (source, q)

        try:
            for future in as_completed(future_to_info.keys(), timeout=timeout):
                source, q = future_to_info[future]
                try:
                    res = future.result()
                    if res:
                        added_count = 0
                        for cand in res:
                            if not isinstance(cand, dict):
                                continue
                            v_url = cand.get("video_url")
                            if v_url and v_url not in seen_gathering:
                                seen_gathering.add(v_url)
                                if "source" not in cand:
                                    cand["source"] = source
                                candidates.append(cand)
                                added_count += 1
                        source_counts[source] += added_count
                except Exception as e:
                    print(f"[B-roll] Future failed for source {source} query '{q}': {e}")
        except Exception as e:
            if "TimeoutError" in type(e).__name__:
                print(f"[B-roll] Parallel gathering timed out after {timeout} seconds.")
            else:
                print(f"[B-roll] Error during parallel gathering: {e}")
    finally:
        # Never block on hung yt-dlp worker threads after timeout expired
        executor.shutdown(wait=False, cancel_futures=True)

    # Bounded post-gathering runway within the segment hard cap
    deadline = min(seg_hard_deadline, max(deadline, time.monotonic() + 75.0))

    for src in sources:
        print(f"[B-roll] Source '{src}' returned {source_counts[src]} unique candidates.")

    # Apply de-duplication: filter out candidates already used in this video OR in this channel's ledger
    if used_urls is None:
        used_urls = set()
    if True:
        original_count = len(candidates)
        filtered_cands = []
        _ledger = _ledger_load()
        for c in candidates:
            vurl = c.get("video_url", "")
            fp = _candidate_fingerprint(c)
            _auth = str(c.get("uploader_name") or c.get("author") or "").strip().lower()
            if _auth and f"author:{_auth}" in used_urls:
                continue
            if vurl in used_urls or fp in used_urls or fp in _ledger:
                continue
            filtered_cands.append(c)
        candidates = filtered_cands
        if len(candidates) < original_count:
            print(f"[B-roll] De-duplicated candidates: filtered out {original_count - len(candidates)} already used clips.")

    # Score all candidates
    for c in candidates:
        c["_score"] = _score_candidate(c, query, target_duration=duration, topic=topic, channel=channel)

    # Disqualify candidates that triggered domain bans, disabled YouTube transport, or scored <= 0
    if _YOUTUBE_DL_DISABLED:
        candidates = [c for c in candidates if str(c.get("source", "")).lower() != "youtube"]
    candidates = [c for c in candidates if c.get("_score", 0.0) > 0.0]
    # ── V6.1 subject-literal ranking: the video's SUBJECT must be what the clip shows ─────────
    try:
        from pipeline.visual_feasibility import _key_words as _vk, _relevant as _vr
        _tj = {}
        if os.path.exists("output/topic.json"):
            with open("output/topic.json", "r") as _tf:
                _tj = json.load(_tf)
        _subj = set(_vk(str(_tj.get("subject") or "")))
        _vshots = [v for v in (_tj.get("verified_shots") or []) if isinstance(v, str)]
        _qwords = set(_vk(query)) | {w for aq in (alt_queries or []) for w in _vk(str(aq or ""))}
        _shot_hit = next((v for v in _vshots if set(_vk(v)) & _qwords), None)
        _is_repair_now = os.environ.get("BROLL_REPAIR_MODE") == "1"
        if _subj or _qwords:
            for c in candidates:
                src = str(c.get("source", "")).lower()
                if src not in ("pexels", "pixabay", "coverr"):
                    continue
                tags = c.get("tags")
                meta = f"{c.get('title', '')} {' '.join(map(str, tags)) if isinstance(tags, list) else tags or ''}"
                if _subj and _vr(meta, sorted(_subj)):
                    c["_score"] = c.get("_score", 0.0) + 45.0
                    if _shot_hit and _vr(meta, _vk(_shot_hit)):
                        c["_score"] += 25.0
                elif _qwords and _vr(meta, sorted(_qwords)):
                    c["_score"] = c.get("_score", 0.0) + (25.0 if _is_repair_now else 18.0)
                else:
                    c["_score"] = c.get("_score", 0.0) - (12.0 if _is_repair_now else 20.0)
            print(f"[B-roll] Subject+visual ranking applied (subject={sorted(_subj)}, verified_shot={_shot_hit!r}).")
            candidates = [c for c in candidates if c.get("_score", 0.0) > 0.0]
    except Exception as _sl_err:
        print(f"[B-roll] subject-literal ranking note: {_sl_err}")

    try:
        from pipeline.media_policy import reddit_enabled as _reddit_ok2
        if not _reddit_ok2():
            candidates = [c for c in candidates if str(c.get("source", "")).lower() not in ("reddit", "tiktok")]
    except Exception:
        pass

    # Multi-platform diversity interleaving: guarantee top candidates include Reddit, Archive, Wikimedia, NASA alongside YouTube
    platform_buckets = {}
    for c in candidates:
        src = c.get("source", "Other").lower()
        if src not in platform_buckets:
            platform_buckets[src] = []
        platform_buckets[src].append(c)

    # Sort each platform's candidates by score descending
    for src in platform_buckets:
        platform_buckets[src].sort(key=lambda x: x.get("_score", 0.0), reverse=True)

    # Multi-platform diversity interleaving: cap <= 3 per source so commercial stock never saturates all vision slots
    interleaved_candidates = []
    _src_pick_counts: dict[str, int] = {}
    source_priority_order = (["nasa"] if is_space_active else []) + ["wikimedia", "europeana", "archive", "dvids", "eso", "coverr", "pexels", "pixabay", "youtube"]
    try:
        from pipeline.media_policy import reddit_enabled as _reddit_ok
        if _reddit_ok():
            source_priority_order.insert(-1, "reddit")
    except Exception:
        pass
    for _round in range(3):
        for sp in source_priority_order:
            if len(interleaved_candidates) >= 12:
                break
            if sp in platform_buckets and platform_buckets[sp]:
                interleaved_candidates.append(platform_buckets[sp].pop(0))
                _src_pick_counts[sp] = _src_pick_counts.get(sp, 0) + 1

    # Fill remaining slots (up to 12) respecting <= 3 per single commercial source when alternatives exist
    remaining_all = []
    for src, clist in platform_buckets.items():
        remaining_all.extend(clist)
    remaining_all.sort(key=lambda x: x.get("_score", 0.0), reverse=True)
    for rc in remaining_all:
        if len(interleaved_candidates) >= 12:
            break
        _rsrc = str(rc.get("source", "Other")).lower()
        if rc not in interleaved_candidates and _src_pick_counts.get(_rsrc, 0) < 3:
            interleaved_candidates.append(rc)
            _src_pick_counts[_rsrc] = _src_pick_counts.get(_rsrc, 0) + 1

    candidates = interleaved_candidates if interleaved_candidates else candidates[:12]

    # Print the top sources in order so the log shows ranking
    if candidates:
        ranking_str = ", ".join(f"{c.get('source', 'Unknown')} (score: {c.get('_score', 0.0):.1f})" for c in candidates)
        print(f"[B-roll] Top candidates after scoring: {ranking_str}")

    # Run Gemini Vision matching on candidates (parallel thumbnail fetch <= 10s so all 8 candidates rank cleanly)
    if candidates:
        thumbs = []
        valid_candidates = []

        def _fetch_one_thumb(item_tuple):
            idx, cand = item_tuple
            t_url = cand["thumb_url"]
            is_wiki_thumb = ("wikimedia.org" in t_url or "wikipedia.org" in t_url)
            headers = {
                "User-Agent": WIKIMEDIA_USER_AGENT if is_wiki_thumb else "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*",
            }
            try:
                from PIL import Image
                import io
                pics = [u for u in (cand.get("preview_pics") or []) if u]
                if len(pics) >= 3:
                    # V6.1: 3-frame strip (start / middle / end) -> vision sees what the clip actually shows
                    picks = [pics[0], pics[len(pics) // 2], pics[-1]]
                    frames = []
                    for pu in picks:
                        rp = requests.get(pu, headers=headers, timeout=6)
                        rp.raise_for_status()
                        im = Image.open(io.BytesIO(rp.content)).convert("RGB")
                        im.thumbnail((360, 360))
                        frames.append(im)
                    hgt = min(f.height for f in frames)
                    frames = [f.resize((max(1, int(f.width * hgt / f.height)), hgt)) for f in frames]
                    strip = Image.new("RGB", (sum(f.width for f in frames) + 8 * (len(frames) - 1), hgt), (0, 0, 0))
                    x = 0
                    for f in frames:
                        strip.paste(f, (x, 0)); x += f.width + 8
                    buf = io.BytesIO(); strip.save(buf, "JPEG", quality=85)
                    return (idx, cand, buf.getvalue(), None)
                r_thumb = requests.get(t_url, headers=headers, timeout=6)
                r_thumb.raise_for_status()
                Image.open(io.BytesIO(r_thumb.content)).verify()
                return (idx, cand, r_thumb.content, None)
            except Exception as e:
                return (idx, cand, None, str(e))

        with ThreadPoolExecutor(max_workers=4) as tp_thumb:
            futs = {tp_thumb.submit(_fetch_one_thumb, (i, c)): (i, c) for i, c in enumerate(candidates)}
            ordered_res = {}
            try:
                for fut in as_completed(futs, timeout=14):
                    try:
                        idx, cand, t_bytes, t_err = fut.result()
                        ordered_res[idx] = (cand, t_bytes, t_err)
                    except Exception:
                        pass
            except Exception:
                pass
        for idx in range(len(candidates)):
            cand = candidates[idx]
            if idx not in ordered_res:
                print(f"[B-roll] Failed/invalid thumbnail {idx} from {cand.get('source', 'Unknown')}: timeout")
                continue
            cand, t_bytes, t_err = ordered_res[idx]
            if t_bytes:
                thumbs.append(t_bytes)
                valid_candidates.append(cand)
            else:
                print(f"[B-roll] Failed/invalid thumbnail {idx} from {cand.get('source', 'Unknown')}: {t_err}")

        if valid_candidates:
            print(f"[B-roll] Segment {segment_index}: Ranking {len(valid_candidates)} candidates from: {', '.join(set(c.get('source', 'Unknown') for c in valid_candidates))}…")
            from pipeline.vision_match import vision_rank_broll_detailed, _center_9_16
            if format_type == "short":
                thumbs = [_center_9_16(tb) for tb in thumbs]
            best_idx, match_found, cand_scores = vision_rank_broll_detailed(
                thumbs, narration, query, topic=topic, titles=[str(c.get("title") or "") for c in valid_candidates]
            )
            max_cand_score = max(cand_scores) if cand_scores else 0
            stock_all_rejected = (match_found is False and max_cand_score < 45)

            def _is_yt(cand_obj: dict) -> bool:
                return str(cand_obj.get("source", "")).lower() == "youtube" or "youtube.com" in str(cand_obj.get("video_url", ""))

            def _save_winner(chosen_obj: dict, matched_q: str):
                _save_broll_source_meta(segment_index, f"{str(chosen_obj.get('source', 'ARCHIVE')).upper()} // FOOTAGE", chosen_obj.get("video_url", ""))
                try:
                    with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
                        json.dump({"matched_query": matched_q, "source": chosen_obj.get("source", "")}, wf)
                except Exception:
                    pass

            if match_found is True and best_idx is not None and best_idx < len(valid_candidates):
                # Order fallback indices by Vision score desc (preferring fast direct HTTPS clips when score >= 55)
                rest_indices = [i for i in range(len(valid_candidates)) if i != best_idx]
                rest_indices.sort(
                    key=lambda i: (
                        (cand_scores[i] if i < len(cand_scores) else 0),
                        1 if not _is_yt(valid_candidates[i]) else 0,
                    ),
                    reverse=True,
                )
                ordered_indices = [best_idx] + [i for i in rest_indices if not (_YOUTUBE_DL_DISABLED and _is_yt(valid_candidates[i]))]
                fast_vid_deadline = min(seg_hard_deadline, max(deadline, time.monotonic() + 28.0))
                tried_non_yt = 0
                for try_idx in ordered_indices[:5]:
                    chosen = valid_candidates[try_idx]
                    is_yt_cand = _is_yt(chosen)
                    if is_yt_cand and _YOUTUBE_DL_DISABLED:
                        continue
                    if try_idx != best_idx and budget_exceeded():
                        # Never starve fast direct HTTPS MP4s (Pexels/Pixabay/Wikimedia/Archive) just because YouTube timed out!
                        if is_yt_cand or tried_non_yt >= 3 or time.monotonic() > fast_vid_deadline:
                            break
                    if not is_yt_cand:
                        tried_non_yt += 1
                    print(f"[B-roll] Trying candidate {try_idx} ({chosen.get('source', 'Unknown')}, vscore={cand_scores[try_idx] if try_idx < len(cand_scores) else '?'}): {chosen['video_url'][:60]}...")
                    temp_video_path = f"output/temp_video_{segment_index}.mp4"
                    if _download_video_robust(chosen["video_url"], temp_video_path, segment_index, candidate_info=chosen, query=query, narration=narration, topic=topic):
                        # Deep frame-by-frame inspection before accepting into video
                        passed, reason = _deep_inspect_video_frames(temp_video_path, query=query, narration=narration, topic=topic)
                        if not passed or not _passes_dedup(temp_video_path, chosen.get("source", "")):
                            print(f"[B-roll] Candidate {try_idx} REJECTED: {reason if not passed else 'visual duplicate'}. Trying next candidate...")
                            if os.path.exists(temp_video_path):
                                try:
                                    os.remove(temp_video_path)
                                except Exception:
                                    pass
                            continue

                        # Frame inspection passed!
                        _mark_used_url(chosen["video_url"], used_urls)
                        _mark_used_url(_candidate_fingerprint(chosen), used_urls)
                        _save_winner(chosen, chosen.get("title") or query)
                        print(f"[B-roll] Candidate {try_idx} VERIFIED frame-by-frame! Normalizing into assembly format...")
                        _image_to_ken_burns_video(temp_video_path, out_path, w, h, duration, niche=channel, caption="")
                        rem_cands = [valid_candidates[j] for j in ordered_indices if j != try_idx]
                        _maybe_extract_shot_b(
                            segment_index, temp_video_path, w, h, duration, channel,
                            fallback_candidates=rem_cands, budget_fn=budget_exceeded,
                            used_urls=used_urls, query=query, narration=narration, topic=topic,
                        )
                        if os.path.exists(temp_video_path):
                            try:
                                os.remove(temp_video_path)
                            except Exception:
                                pass
                        return out_path
                    else:
                        print(f"[B-roll] Video download failed for candidate {try_idx}. Trying next candidate...")
            elif match_found is None:
                print(f"[B-roll] Segment {segment_index}: Vision API unavailable/exhausted. Auditing top-scoring candidates with deep frame inspection...")
                sorted_cands = sorted(valid_candidates, key=lambda c: c.get("_score", 0.0), reverse=True)
                trusted_sources = {"nasa", "mbari", "noaa", "dvids", "wikimedia", "wikipedia"}
                licensed_stock = {"pexels", "pixabay", "coverr"}
                # V6: case-insensitive (harvester emits "Nasa"), and licensed stock is allowed when its OWN
                # title/tags/slug contain the shot's key words (metadata relevance, no vision call needed).
                try:
                    from pipeline.visual_feasibility import _key_words, _relevant
                    _kw = _key_words(query)
                except Exception:
                    _kw, _relevant = [], (lambda t, w: False)
                def _meta_text(c):
                    tags = c.get("tags")
                    tags = " ".join(map(str, tags)) if isinstance(tags, list) else str(tags or "")
                    return f"{c.get('title', '')} {tags} {str(c.get('page_url') or c.get('url') or '').replace('-', ' ')}"
                high_quality_cands = [
                    c for c in sorted_cands
                    if (str(c.get("source", "")).lower() in trusted_sources and c.get("_score", 0.0) >= 50)
                    or (str(c.get("source", "")).lower() in licensed_stock and c.get("_score", 0.0) >= 55 and _relevant(_meta_text(c), _kw))
                ]
                if not high_quality_cands:
                    print(f"[B-roll] Segment {segment_index}: No trusted institutional archives available while Vision API is down. Skipping unverified commercial stock to prevent mismatches.")
                    high_quality_cands = []

                for try_idx, chosen in enumerate(high_quality_cands[:3]):
                    if try_idx > 0 and budget_exceeded():
                        break
                    print(f"[B-roll] Trying heuristic candidate {try_idx} ({chosen.get('source', 'Unknown')}, score={chosen.get('_score', 0.0):.1f}): {chosen['video_url'][:60]}...")
                    temp_video_path = f"output/temp_video_{segment_index}.mp4"
                    if _download_video_robust(chosen["video_url"], temp_video_path, segment_index, candidate_info=chosen, query=query, narration=narration, topic=topic):
                        passed, reason = _deep_inspect_video_frames(temp_video_path, query=query, narration=narration, topic=topic)
                        if not passed or not _passes_dedup(temp_video_path, chosen.get("source", "")):
                            print(f"[B-roll] Heuristic candidate {try_idx} REJECTED: {reason if not passed else 'visual duplicate'}. Trying next candidate...")
                            if os.path.exists(temp_video_path):
                                try:
                                    os.remove(temp_video_path)
                                except Exception:
                                    pass
                            continue

                        _mark_used_url(chosen["video_url"], used_urls)
                        _mark_used_url(_candidate_fingerprint(chosen), used_urls)
                        _save_winner(chosen, chosen.get("title") or query)
                        print(f"[B-roll] Heuristic candidate {try_idx} VERIFIED frame-by-frame! Normalizing into assembly format...")
                        _image_to_ken_burns_video(temp_video_path, out_path, w, h, duration, niche=channel, caption="")
                        rem_hq = [c for j, c in enumerate(high_quality_cands[:3]) if j != try_idx]
                        _maybe_extract_shot_b(
                            segment_index, temp_video_path, w, h, duration, channel,
                            fallback_candidates=rem_hq, budget_fn=budget_exceeded,
                            used_urls=used_urls, query=query, narration=narration, topic=topic,
                        )
                        if os.path.exists(temp_video_path):
                            try:
                                os.remove(temp_video_path)
                            except Exception:
                                pass
                        return out_path
            else:
                sorted_cands = sorted(valid_candidates, key=lambda c: c.get("_score", 0.0), reverse=True)
                inst_sources = {"nasa", "wikimedia", "wikipedia", "archive", "dvids", "mbari", "noaa"}
                inst_direct = [c for c in sorted_cands if str(c.get("source", "")).lower() in inst_sources]
                # Fast Zero-Waste Pivot: NEVER burn 90s downloading & Vision-scanning bacon/washing-machine MP4s when thumbnails all scored <45!
                if stock_all_rejected and not inst_direct:
                    print(f"[B-roll] Segment {segment_index}: All commercial stock thumbnails scored <45 (max={max_cand_score}). Fast-pivoting straight to Institutional Archives (<1s)!")
                    direct_pool = []
                else:
                    print(f"[B-roll] Segment {segment_index}: Thumbnail vision check found no match on promotional thumbnails. Directly inspecting top candidates...")
                    non_yt_direct = [c for c in sorted_cands if not _is_yt(c)]
                    direct_pool = (inst_direct or (non_yt_direct if _YOUTUBE_DL_DISABLED else sorted_cands))[:3]
                fast_direct_deadline = min(seg_hard_deadline, max(deadline, time.monotonic() + 24.0))
                for try_idx, chosen in enumerate(direct_pool):
                    if try_idx > 0 and time.monotonic() > fast_direct_deadline:
                        break
                    print(f"[B-roll] Directly inspecting candidate {try_idx} ({chosen.get('source', 'Unknown')}): {chosen['video_url'][:60]}...")
                    temp_video_path = f"output/temp_video_{segment_index}.mp4"
                    if _download_video_robust(chosen["video_url"], temp_video_path, segment_index, candidate_info=chosen, query=query, narration=narration, topic=topic):
                        passed, reason = _deep_inspect_video_frames(temp_video_path, query=query, narration=narration, topic=topic)
                        if not passed or not _passes_dedup(temp_video_path, chosen.get("source", "")):
                            print(f"[B-roll] Candidate {try_idx} REJECTED: {reason if not passed else 'visual duplicate'}. Trying next...")
                            if os.path.exists(temp_video_path):
                                try: os.remove(temp_video_path)
                                except Exception: pass
                            continue

                        _mark_used_url(chosen["video_url"], used_urls)
                        _mark_used_url(_candidate_fingerprint(chosen), used_urls)
                        print(f"[B-roll] Candidate {try_idx} VERIFIED by direct frame inspection! Normalizing into assembly format...")
                        _image_to_ken_burns_video(temp_video_path, out_path, w, h, duration, niche=channel, caption="")
                        rem_sc = [c for j, c in enumerate(direct_pool) if j != try_idx]
                        _maybe_extract_shot_b(
                            segment_index, temp_video_path, w, h, duration, channel,
                            fallback_candidates=rem_sc, budget_fn=budget_exceeded,
                            used_urls=used_urls, query=query, narration=narration, topic=topic,
                        )
                        if os.path.exists(temp_video_path):
                            try: os.remove(temp_video_path)
                            except Exception: pass
                        return out_path
                    else:
                        print(f"[B-roll] Video download failed for candidate {try_idx}. Trying next...")

    # ── Fallback 1: Single Frame fallback search on other videos waterfall ─────────────────
    wf_deadline = min(seg_hard_deadline, max(deadline, time.monotonic() + 24.0))
    _wf_enabled = time.monotonic() <= seg_hard_deadline - 10.0
    if not _wf_enabled:
        print(f"[B-roll] Segment {segment_index}: hard time cap ({_cap_s}s) reached; skipping waterfall.")
        other_videos = []
    else:
        print(f"[B-roll] Segment {segment_index}: falling back to parallel waterfall search...")
        _wf_q1 = sanitized_q or clean_fallback
        _wf_q2 = clean_fallback if (clean_fallback and clean_fallback.lower() != _wf_q1.lower()) else ""
        other_videos = [
            ("Wikimedia video (main)", lambda q=_wf_q1: _wikimedia_video(q, used_urls=used_urls)),
            ("Archive video (main)", lambda q=_wf_q1: _archive_video(q, used_urls=used_urls)),
        ]
        if _wf_q2:
            other_videos.extend([
                ("Wikimedia video (fallback)", lambda q=_wf_q2: _wikimedia_video(q, used_urls=used_urls)),
                ("Archive video (fallback)", lambda q=_wf_q2: _archive_video(q, used_urls=used_urls)),
            ])
        # NASA strictly for space, astronomy, planetary topics
        if is_space_active and NASA_BROLL_ENABLED:
            other_videos.append(("NASA video (main)", lambda q=_wf_q1: _nasa_video(q, topic=topic, channel=channel)))
            if _wf_q2:
                other_videos.append(("NASA video (fallback)", lambda q=_wf_q2: _nasa_video(q, topic=topic, channel=channel)))
        # DVIDS for military/defense/aviation topics
        is_military_topic = channel in ["military", "defense", "aviation", "geopolitics"] or any(w in query.lower() for w in ["military", "warfare", "army", "navy", "warship", "fighter jet", "weapon"])
        if is_military_topic:
            other_videos.append(("DVIDS video (main)", lambda q=_wf_q1: _dvids_video(q)))
            if _wf_q2:
                other_videos.append(("DVIDS video (fallback)", lambda q=_wf_q2: _dvids_video(q)))
        # 2. YouTube CC (single call — never evaluate _youtube_candidates twice!)
        if not _YOUTUBE_DL_DISABLED:
            def _wf_yt(q):
                _yt_queries_seen.add(str(q or "").strip().lower())
                return (_youtube_candidates(q, n=1, topic=topic, narration=narration) or [{}])[0].get("video_url")
            other_videos.append(("YouTube CC (main)", lambda q=_wf_q1: _wf_yt(q)))
            if _wf_q2:
                other_videos.append(("YouTube CC (fallback)", lambda q=_wf_q2: _wf_yt(q)))
        # 3. Direct HD stock fallbacks (Coverr + Pexels + Pixabay, never skip due to YouTube timeout)
        other_videos.extend([
            ("Coverr (main)", lambda q=_wf_q1: _coverr_video(q, orientation=orientation)),
            ("Pexels (main)", lambda q=_wf_q1: (_pexels_candidates(q, orientation, n=1) or [{}])[0].get("video_url")),
            ("Pixabay (main)", lambda q=_wf_q1: _pixabay_video(q)),
        ])
        if _wf_q2:
            other_videos.append(("Pixabay (fallback)", lambda q=_wf_q2: _pixabay_video(q)))

    # Gather candidate URLs to download in parallel (up to 4) within the segment hard cap
    candidates_to_download = []
    seen_urls = set()
    for label, fetch_url_fn in other_videos:
        if time.monotonic() > wf_deadline:
            break
        try:
            video_url = fetch_url_fn()
            if video_url and video_url not in seen_urls:
                if used_urls and video_url in used_urls:
                    continue
                seen_urls.add(video_url)
                candidates_to_download.append({
                    "label": label,
                    "video_url": video_url
                })
                if len(candidates_to_download) >= 4:
                    break
        except Exception as e:
            print(f"[B-roll] Failed to fetch URL for {label}: {e}")

    # Helper function for parallel downloads and frame extraction
    def download_and_extract_frame(cand, idx):
        if time.monotonic() > min(seg_hard_deadline + 10.0, wf_deadline + 12.0):
            return None
        lbl = cand["label"]
        vurl = cand["video_url"]
        temp_v = f"output/temp_video_{segment_index}_{idx}.mp4"
        temp_f = f"output/temp_frame_{segment_index}_{idx}.jpg"
        
        for p in [temp_v, temp_f]:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        
        print(f"[B-roll] Downloading video from {lbl} in parallel...")
        if _download_video_robust(vurl, temp_v, f"{segment_index}_{idx}", query=query, narration=narration, topic=topic):
            passed, reason = _deep_inspect_video_frames(temp_v, query=query, narration=narration, topic=topic)
            if not passed or not _passes_dedup(temp_v, lbl):
                print(f"[B-roll] Skipping candidate '{lbl}': {reason if not passed else 'visual duplicate'}")
            elif _extract_collage_to_file(temp_v, temp_f):
                with open(temp_f, "rb") as fh:
                    f_data = fh.read()
                return {
                    "label": lbl,
                    "video_url": vurl,
                    "temp_v": temp_v,
                    "temp_f": temp_f,
                    "frame_data": f_data
                }
        
        # Cleanup on failure
        for p in [temp_v, temp_f]:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        return None

    # Download candidates in parallel threads
    import concurrent.futures
    downloaded_results = []
    if candidates_to_download:
        max_workers = min(len(candidates_to_download), int(os.environ.get("BROLL_GATHER_WORKERS", "4")))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [
                executor.submit(download_and_extract_frame, cand, i)
                for i, cand in enumerate(candidates_to_download)
            ]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    res = fut.result()
                    if res:
                        downloaded_results.append(res)
                except Exception as e:
                    print(f"[B-roll] Thread download failed: {e}")

    # Rank downloaded candidates using Gemini Vision Match in one batch
    from pipeline.vision_match import vision_rank_broll
    if downloaded_results:
        print(f"[B-roll] Segment {segment_index}: Ranking {len(downloaded_results)} downloaded candidates in batch...")
        thumbs = [r["frame_data"] for r in downloaded_results]
        wf_best_idx, wf_match = vision_rank_broll(thumbs, narration, query, topic=topic)

        if wf_match is True and wf_best_idx is not None and 0 <= wf_best_idx < len(downloaded_results):
            winner_idx = wf_best_idx
            winner = downloaded_results[winner_idx]
            print(f"[B-roll] Parallel winner chosen by Vision Match! Source: {winner['label']} (Index: {winner_idx})")
        else:
            # All candidates in downloaded_results already passed _deep_inspect_video_frames!
            # Prioritize institutional/authentic sources (NASA, MBARI, NOAA, DVIDS, Wikimedia, Archive, YouTube)
            trusted_labels = ["nasa", "wikimedia", "archive", "dvids", "mbari", "noaa", "youtube"]
            chosen_tuple = None
            for tl in trusted_labels:
                for idx_c, r_cand in enumerate(downloaded_results):
                    if tl in r_cand.get("label", "").lower():
                        chosen_tuple = (idx_c, r_cand)
                        break
                if chosen_tuple:
                    break
            if not chosen_tuple:
                chosen_tuple = (0, downloaded_results[0])
            winner_idx, winner = chosen_tuple
            print(f"[B-roll] Parallel candidate {winner_idx} accepted (pre-verified by deep frame inspection)! Source: {winner['label']}")

        # Run the video through Ken Burns normalization
        print(f"[B-roll] Winner video. Running video normalization...")
        _image_to_ken_burns_video(winner["temp_v"], out_path, w, h, duration, niche=channel, caption="")
        extra_vids = [r["temp_v"] for i_r, r in enumerate(downloaded_results) if i_r != winner_idx]
        _maybe_extract_shot_b(
            segment_index, winner["temp_v"], w, h, duration, channel,
            secondary_ready_paths=extra_vids,
        )

        # Copy winner credit metadata if present
        winner_credit_file = f"output/broll_{segment_index}_{winner_idx}_credit.json"
        target_credit_file = f"output/broll_{segment_index}_credit.json"
        if os.path.exists(winner_credit_file):
            import shutil
            shutil.copy(winner_credit_file, target_credit_file)

        _mark_used_url(winner["video_url"], used_urls)
        _mark_used_url(_candidate_fingerprint(winner), used_urls)
        if os.path.exists(img_path):
            try: os.remove(img_path)
            except Exception: pass

        # Clean up temporary video files
        for r in downloaded_results:
            for p in [r["temp_v"], r["temp_f"]]:
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
        return out_path

    # V12.5: Dedicated VIDEO recovery budget BEFORE any still photo fallback.
    # Photos must only trigger for extreme/unknown subjects with zero real video available.
    _vid_rec_s = float(os.environ.get("BROLL_VIDEO_RECOVERY_S", str(min(55, max(15, budget_seconds * 0.5)))))
    video_deadline = min(seg_hard_deadline, max(deadline, time.monotonic() + _vid_rec_s))

    def video_budget_exceeded() -> bool:
        return time.monotonic() > video_deadline

    # If all parallel downloads failed (or parallel stage ran out of budget), execute Stage 2 broad video harvest
    if not downloaded_results and not video_budget_exceeded():
        print(f"[B-roll] Segment {segment_index}: Parallel candidates unavailable. Executing Stage 2 broad video harvest...")

        # Stage 2 Broad Video Harvest across YouTube CC, Pexels, Pixabay, Wikimedia, Archive
        broad_queries = []
        for _bq_cand in [_make_clean_fallback(topic), clean_fallback] + list(alt_queries or []) + [sanitized_q]:
            saq = _sanitize_broll_query(_bq_cand) if _bq_cand else ""
            if saq and saq not in broad_queries and saq.strip().lower() not in _yt_queries_seen:
                broad_queries.append(saq)

        core_nouns_broad = [w for w in re.sub(r'[^a-zA-Z0-9\s]', '', query).split() if len(w) > 2 and w.lower() not in {"4k", "1080p", "footage", "real", "authentic", "video", "science", "nature", "biology", "discovery"}]
        anchor_word = core_nouns_broad[0] if core_nouns_broad else ""

        niche_broad_templates = {
            "nature": [
                f"{anchor_word} wildlife macro 4k" if anchor_word else "",
                "nature wildlife animal documentary 4k",
                "laboratory microscope biology 4k",
                "wild reptile animal macro 4k",
                "ocean deep sea creature 4k"
            ],
            "science": [
                f"{anchor_word} laboratory 4k" if anchor_word else "",
                "science laboratory experiment 4k",
                "microscope laboratory optical 4k",
                "physics laser equipment cleanroom 4k",
                "deep space galaxy telescope 4k"
            ],
            "engineering": [
                f"{anchor_word} machine 4k" if anchor_word else "",
                "heavy industrial machinery construction 4k",
                "engineering factory manufacturing 4k",
                "mechanical gears mechanism 4k"
            ],
            "history": [
                f"{anchor_word} ancient 4k" if anchor_word else "",
                "historical battle armor museum 4k",
                "ancient ruins archaeological excavation 4k",
                "medieval fortress siege weapons 4k"
            ],
            "business": [
                f"{anchor_word} cargo 4k" if anchor_word else "",
                "container cargo ship harbor port 4k",
                "global logistics warehouse automation 4k",
                "industrial semiconductor cleanroom 4k"
            ]
        }
        templates = niche_broad_templates.get(channel, niche_broad_templates.get("science", []))
        for t in templates:
            if t and t.strip() and t.strip() not in broad_queries:
                broad_queries.append(t.strip())

        stage2_results = []
        for bq in broad_queries[:3]:
            if video_budget_exceeded():
                break
            s2_cands = []
            _bq_k = bq.strip().lower()
            if not _YOUTUBE_DL_DISABLED and _bq_k not in _yt_queries_seen:
                _yt_queries_seen.add(_bq_k)
                try: s2_cands.extend(_youtube_candidates(bq, n=3, topic=topic, narration=narration))
                except Exception: pass
            try: s2_cands.extend(_pexels_candidates(bq, orientation, n=3))
            except Exception: pass
            try: s2_cands.extend(_pixabay_candidates(bq, n=2))
            except Exception: pass
            if len(s2_cands) < 3:
                try: s2_cands.extend(_archive_candidates(bq, n=2))
                except Exception: pass
                try: s2_cands.extend(_wikimedia_candidates(bq, n=2))
                except Exception: pass

            from pipeline import open_sources as _osrc_f
            fresh_s2 = [c for c in s2_cands if used_urls is None or (c.get("video_url") not in used_urls and not _osrc_f.is_used(c, used_urls))]
            for cand in fresh_s2[:3]:
                if video_budget_exceeded():
                    break
                t_vid = f"output/broll_s2_{segment_index}_{len(stage2_results)}.mp4"
                t_frm = f"output/broll_s2_{segment_index}_{len(stage2_results)}.jpg"
                if _download_video_robust(cand["video_url"], t_vid, segment_index, candidate_info=cand, query=query, narration=narration, topic=topic):
                    passed, rsn = _deep_inspect_video_frames(t_vid, query=query, narration=narration, topic=topic)
                    if not passed or not _passes_dedup(t_vid, cand.get("source", "stage2")):
                        print(f"[B-roll] Stage 2 candidate rejected: {rsn if not passed else 'visual duplicate'}")
                        for p in [t_vid, t_frm]:
                            if os.path.exists(p):
                                try: os.remove(p)
                                except Exception: pass
                        continue
                    if _extract_collage_to_file(t_vid, t_frm):
                        try:
                            with open(t_frm, "rb") as ff:
                                f_data = ff.read()
                            stage2_results.append({
                                "temp_v": t_vid,
                                "temp_f": t_frm,
                                "frame_data": f_data,
                                "label": cand.get("source", "stage2"),
                                "source": cand.get("source", "stage2"),
                                "id": cand.get("id", ""),
                                "video_url": cand["video_url"],
                                "title": cand.get("title", ""),
                                "page_url": cand.get("page_url", ""),
                                "uploader_name": cand.get("uploader_name") or cand.get("author") or cand.get("source", ""),
                            })
                        except Exception:
                            pass
            if len(stage2_results) >= 3:
                break

        if stage2_results:
            print(f"[B-roll] Stage 2: Ranking {len(stage2_results)} second-chance broad video candidates...")
            s2_thumbs = [r["frame_data"] for r in stage2_results]
            from pipeline.vision_match import vision_rank_broll_detailed
            s2_best_idx, s2_match, s2_scores = vision_rank_broll_detailed(
                s2_thumbs, narration, query, topic=topic,
                titles=[r.get("title", "") for r in stage2_results],
            )
            s2_best_score = (s2_scores[s2_best_idx] if (s2_scores and s2_best_idx is not None and 0 <= s2_best_idx < len(s2_scores)) else 0)
            if (s2_match is True or s2_best_score >= 60) and s2_best_idx is not None and 0 <= s2_best_idx < len(stage2_results):
                s2_winner = stage2_results[s2_best_idx]
                print(f"[B-roll] Stage 2 WINNER chosen (score={s2_best_score})! Source: {s2_winner['label']}. Using real motion video!")
                _image_to_ken_burns_video(s2_winner["temp_v"], out_path, w, h, duration, niche=channel, caption="")
                s2_extra = [r["temp_v"] for j_s, r in enumerate(stage2_results) if j_s != s2_best_idx]
                _maybe_extract_shot_b(
                    segment_index, s2_winner["temp_v"], w, h, duration, channel,
                    secondary_ready_paths=s2_extra, budget_fn=video_budget_exceeded,
                    used_urls=used_urls, query=query, narration=narration, topic=topic, alt_queries=alt_queries,
                )
                _mark_used_url(s2_winner["video_url"], used_urls)
                _mark_used_url(_candidate_fingerprint(s2_winner), used_urls)
                _save_broll_source_meta(segment_index, f"{str(s2_winner['label']).upper()} // STAGE2", s2_winner["video_url"])
                try:
                    with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
                        json.dump({"matched_query": s2_winner.get("title") or sanitized_q or query, "source": s2_winner["label"], "vscore": s2_best_score}, wf)
                except Exception:
                    pass
                if os.path.exists(img_path):
                    try: os.remove(img_path)
                    except Exception: pass
                for r in stage2_results:
                    for p in [r["temp_v"], r["temp_f"]]:
                        if os.path.exists(p):
                            try: os.remove(p)
                            except Exception: pass
                return out_path
            else:
                print(f"[B-roll] Stage 2 candidates rejected by vision gatekeeper (best_score={s2_best_score}).")
                for r in stage2_results:
                    for p in [r["temp_v"], r["temp_f"]]:
                        if os.path.exists(p):
                            try: os.remove(p)
                            except Exception: pass

    # ── V12.5 Tier V2: Broad Subject Video + Verified Reserve Rescue BEFORE static photos ──
    if not video_budget_exceeded() and os.environ.get("BROLL_PREFER_PHOTOS") != "1":
        try:
            import sys as _sys_v2
            from pipeline import precision_broll as _pr_v2
            _subj_v2 = ""
            try:
                _subj_v2 = str(json.load(open("output/topic.json")).get("subject") or "")
            except Exception:
                pass
            _broad_q_v2 = _subj_v2 or _make_clean_fallback(topic) or clean_fallback or sanitized_q or query
            _v2_alts = [q_v for q_v in [sanitized_q, clean_fallback, general_fallback, query] + list(alt_queries or []) if q_v]
            _got_v2 = _pr_v2.fetch(
                _broad_q_v2, format_type, segment_index, duration, narration,
                _v2_alts, used_urls, channel, topic, accept_min=min(_pr_v2.ACCEPT_MIN, 60), broad=False,
            )
            if _got_v2 and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                if os.path.exists(img_path):
                    try: os.remove(img_path)
                    except Exception: pass
                print(f"[B-roll] Segment {segment_index}: broad video subject search recovered real motion footage.")
                return out_path
            _got_res = _pr_v2._hold(
                _sys_v2.modules[__name__], segment_index, out_path, w, h, duration,
                channel, used_urls, query, narration, topic, fresh_reserve_only=True,
            )
            if _got_res and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                if os.path.exists(img_path):
                    try: os.remove(img_path)
                    except Exception: pass
                print(f"[B-roll] Segment {segment_index}: verified unused reserve clip secured motion footage before photo fallback.")
                return out_path
        except Exception as _v2_err:
            print(f"[B-roll] broad video/reserve rescue note: {_v2_err}")

    # Ensure stale video credit files are strictly wiped before any image fallback
    stale_credit_f = f"output/broll_{segment_index}_credit.json"
    if os.path.exists(stale_credit_f):
        try:
            os.remove(stale_credit_f)
        except Exception:
            pass

    # ── Fallback 2: Authentic Institutional Documentary Imagery (NASA, CERN, LoC, Wikipedia, Wikimedia) ──
    print(f"[B-roll] Segment {segment_index}: trying authentic institutional archival photographs…")

    # High-authority NASA image if space topic
    if NASA_BROLL_ENABLED and is_space_topic_flag:
        nasa_img_url = _nasa_image(sanitized_q or query, topic=topic, channel=channel)
        if nasa_img_url and (used_urls is None or nasa_img_url not in used_urls):
            try:
                r_n = requests.get(nasa_img_url, timeout=20, headers={"User-Agent": "yt-auto/2.0"})
                if r_n.status_code == 200 and len(r_n.content) > 10_000:
                    with open(img_path, "wb") as f:
                        f.write(r_n.content)
                    if _validate_and_normalize_image(img_path) and _passes_dedup(img_path, "NASA"):
                        if used_urls is not None:
                            used_urls.add(nasa_img_url)
                        _save_broll_source_meta(segment_index, "NASA // PUBLIC ARCHIVE", nasa_img_url)
                        try:
                            with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
                                json.dump({"matched_query": sanitized_q or query, "source": "NASA"}, wf)
                        except Exception:
                            pass
                        print(f"[B-roll] Segment {segment_index}: Official NASA HD space image secured. Applying crisp motion…")
                        _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                        if os.path.exists(stale_credit_f):
                            try: os.remove(stale_credit_f)
                            except Exception: pass
                        return out_path
            except Exception as e:
                print(f"[B-roll] NASA image fetch failed: {e}")

    # Direct official Wikipedia / Wikimedia Commons HD photograph (extreme-unknown-only fallback)
    fast_img_deadline = min(seg_hard_deadline, max(deadline, time.monotonic() + float(os.environ.get("BROLL_PHOTO_RECOVERY_S", "20"))))
    if time.monotonic() <= fast_img_deadline and _wikipedia_hd_image(sanitized_q or topic or query, img_path, used_urls=used_urls, topic=topic, narration=narration) and _passes_dedup(img_path, "Wikipedia HD"):
        _save_broll_source_meta(segment_index, "WIKIMEDIA // ARCHIVE", "")
        try:
            with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
                json.dump({"matched_query": sanitized_q or topic or query, "source": "Wikipedia"}, wf)
        except Exception:
            pass
        print(f"[B-roll] Segment {segment_index}: official Wikipedia/Wikimedia HD archival photo secured. Applying 2.5D crop motion…")
        _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
        _maybe_extract_shot_b(segment_index, img_path, w, h, duration, channel, budget_fn=budget_exceeded, used_urls=used_urls, alt_queries=alt_queries, topic=topic)
        if os.path.exists(stale_credit_f):
            try: os.remove(stale_credit_f)
            except Exception: pass
        return out_path

    # Fast multi-source batch open image search (Wikimedia Bitmaps + Openverse + iNaturalist + Pexels/Pixabay Photos + CLIP + 1 Vision batch)
    batch_win = fetch_best_open_image_batch(
        query=sanitized_q or query or topic,
        img_path=img_path,
        segment_index=segment_index,
        narration=narration,
        topic=topic,
        channel=channel,
        format_type=format_type,
        used_urls=used_urls,
        min_score=68,
    )
    if batch_win:
        _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
        _maybe_extract_shot_b(segment_index, img_path, w, h, duration, channel, budget_fn=budget_exceeded, used_urls=used_urls, alt_queries=alt_queries, topic=topic)
        if os.path.exists(stale_credit_f):
            try: os.remove(stale_credit_f)
            except Exception: pass
        return out_path

    # Additional Verified Photo Archives (single fallback if batch missed)
    img_sources = []
    queries_for_images = [q_c for q_c in [sanitized_q, clean_fallback, query] + list(alt_queries or [])[:2] if q_c]
    if topic:
        queries_for_images.append(_sanitize_broll_query(topic)[:80])

    for q_candidate in dict.fromkeys(queries_for_images):
        if not q_candidate:
            continue
        img_sources.append((_openverse_image, q_candidate, "OPENVERSE // CC ARCHIVE"))
        img_sources.append((_wikimedia_image, q_candidate, "WIKIMEDIA // ARCHIVE"))
        img_sources.append((_wikipedia_image, q_candidate, "WIKIPEDIA // ARCHIVE"))
        img_sources.append((lambda q_p, used_urls=None: _pexels_photo(q_p, orientation=orientation, used_urls=used_urls), q_candidate, "PEXELS // DOCUMENTARY PHOTO"))
        img_sources.append((_pixabay_photo, q_candidate, "PIXABAY // DOCUMENTARY PHOTO"))
        img_sources.append((_smithsonian_image, q_candidate, "SMITHSONIAN // OPEN ACCESS"))

    fb2_vision_tries = 0
    for img_fn, q, src_badge_lbl in img_sources:
        if time.monotonic() > fast_img_deadline or fb2_vision_tries >= 4:
            break
        try:
            candidate_img = img_fn(q, used_urls=used_urls) if 'used_urls' in img_fn.__code__.co_varnames else img_fn(q)
        except Exception:
            candidate_img = img_fn(q)
        if candidate_img and candidate_img not in _REJECTED_WIKI_IMAGE_URLS and (used_urls is None or candidate_img not in used_urls):
            try:
                r = requests.get(candidate_img, timeout=15, headers={"User-Agent": WIKIMEDIA_USER_AGENT})
                if r.status_code == 200 and len(r.content) > 10_000:
                    with open(img_path, "wb") as f:
                        f.write(r.content)
                    if _validate_and_normalize_image(img_path) and _passes_dedup(img_path, src_badge_lbl):
                        if narration:
                            fb2_vision_tries += 1
                            is_v, v_reason = _verify_image_file_with_vision(img_path, narration=narration, query=query, topic=topic)
                            if not is_v:
                                _REJECTED_WIKI_IMAGE_URLS.add(candidate_img)
                                print(f"[B-roll] Archival image candidate ({candidate_img[:60]}...) rejected by vision check: {v_reason}")
                                if os.path.exists(img_path):
                                    try: os.remove(img_path)
                                    except Exception: pass
                                continue
                        if used_urls is not None:
                            used_urls.add(candidate_img)
                        _save_broll_source_meta(segment_index, src_badge_lbl, candidate_img)
                        try:
                            with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
                                json.dump({"matched_query": q, "source": src_badge_lbl}, wf)
                        except Exception:
                            pass
                        print(f"[B-roll] Segment {segment_index}: authentic archival photo secured ({src_badge_lbl}: {candidate_img[:55]}...).")
                        _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                        _maybe_extract_shot_b(segment_index, img_path, w, h, duration, channel, budget_fn=budget_exceeded, used_urls=used_urls, alt_queries=alt_queries, topic=topic)
                        if os.path.exists(stale_credit_f):
                            try: os.remove(stale_credit_f)
                            except Exception: pass
                        return out_path
                    else:
                        _REJECTED_WIKI_IMAGE_URLS.add(candidate_img)
            except Exception as e:
                print(f"[B-roll] Image candidate ({candidate_img[:60]}...) failed: {e}")

    # ── Fallback 3: Single-Use Pollinations Photorealistic Scene ─────
    pollin_tracker = "output/pollinations_count.txt"
    used_pollin = 0
    if os.path.exists(pollin_tracker):
        try:
            with open(pollin_tracker, "r") as pf:
                used_pollin = int(pf.read().strip() or "0")
        except Exception:
            used_pollin = 0

    if used_pollin < 2 and os.environ.get("ALLOW_AI_IMAGES") == "1":  # V7.4: AI stills are slop
        pollin_query = f"{topic} {narration or query}".strip() if topic else (narration or query)
        banned_metaphors = [
            "conan the bacterium", "conan the barbarian", "conan", "frankenstein", "godzilla",
            "monster", "beast", "werewolf", "tiny warriors", "antidote factory", "secret weapon",
            "magic bullet", "superhero", "zombie", "alien invader", "vampire"
        ]
        sanitized_pollin = pollin_query
        for b in banned_metaphors:
            sanitized_pollin = re.sub(r'\b' + re.escape(b) + r'\b', '', sanitized_pollin, flags=re.IGNORECASE)
        if channel in ["nature", "science"]:
            sanitized_pollin = re.sub(r'\bbugs?\b', 'microorganisms', sanitized_pollin, flags=re.IGNORECASE)
        sanitized_pollin = re.sub(r'\s+', ' ', sanitized_pollin).strip()

        clean_prompt = f"National Geographic authentic high-resolution documentary macro photograph of real physical {sanitized_pollin[:80]}, natural daylight, sharp macro lens, real world photographic realism, no CGI, no 3D render, no abstract shapes, no mandala, no cartoon, no glowing fantasy blobs, no text"

        print(f"[B-roll] Segment {segment_index}: Generating Pollinations AI documentary photograph...")
        if _pollinations_image(clean_prompt, img_path, w, h):
            is_v = True
            v_reason = ""
            if narration:
                is_v, v_reason = _verify_image_file_with_vision(img_path, narration=narration, query=query, topic=topic)
            if not is_v:
                print(f"[B-roll] Synthesized Pollinations image REJECTED by vision check: {v_reason}")
                if os.path.exists(img_path):
                    try: os.remove(img_path)
                    except Exception: pass
            else:
                print(f"[B-roll] Segment {segment_index}: Documentary scene synthesized and verified. Applying Ken Burns motion…")
                with open(pollin_tracker, "w") as pf:
                    pf.write(str(used_pollin + 1))
                _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                _maybe_extract_shot_b(segment_index, img_path, w, h, duration, channel, budget_fn=budget_exceeded, used_urls=used_urls, alt_queries=alt_queries, topic=topic)
                if os.path.exists(stale_credit_f):
                    try: os.remove(stale_credit_f)
                    except Exception: pass
                return out_path
    else:
        print(f"[B-roll] Segment {segment_index}: Pollinations quota reached for this video ({used_pollin}/2).")

    # ── Fallback 4: Zero Black Screen Guarantee (Exhaust All Archival & AI Sourcing) ───
    print(f"[B-roll] Segment {segment_index}: Archival primary search missed. Exhausting institutional Wikimedia archives...")
    if topic:
        clean_topic_words = [w for w in re.sub(r'[^a-zA-Z0-9\s]', '', topic).split() if len(w) > 2][:3]
        if clean_topic_words:
            extra_wiki = _wikimedia_image(" ".join(clean_topic_words), used_urls=used_urls)
            if extra_wiki:
                try:
                    r = requests.get(extra_wiki, timeout=20, headers={"User-Agent": WIKIMEDIA_USER_AGENT})
                    if r.status_code == 200 and len(r.content) > 10_000:
                        with open(img_path, "wb") as f: f.write(r.content)
                        if _validate_and_normalize_image(img_path):
                            if narration:
                                is_v, v_reason = _verify_image_file_with_vision(img_path, narration=narration, query=query, topic=topic)
                                if not is_v:
                                    print(f"[B-roll] Additional Wikimedia photo rejected by vision check: {v_reason}")
                                    if os.path.exists(img_path):
                                        try: os.remove(img_path)
                                        except Exception: pass
                                    extra_wiki = None
                            if extra_wiki:
                                if used_urls is not None: used_urls.add(extra_wiki)
                                print(f"[B-roll] Segment {segment_index}: Secured additional authentic Wikimedia Commons photo. Applying Ken Burns…")
                                _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                                if os.path.exists(stale_credit_f):
                                    try: os.remove(stale_credit_f)
                                    except Exception: pass
                                return out_path
                except Exception as e_w:
                    print(f"[B-roll] Additional Wikimedia fetch failed: {e_w}")

    # Synthesize authentic documentary visual plate via Pollinations ONLY if within quota
    if used_pollin < 2 and os.environ.get("ALLOW_AI_IMAGES") == "1":
        clean_subj = f"{topic} {query}".strip()[:70]
        pollin_prompt = f"National Geographic authentic high-resolution documentary photograph of {clean_subj}, natural daylight, 8k, photorealistic, no text, no slides, no crosshairs, no cartoon"
        print(f"[B-roll] Segment {segment_index}: Synthesizing authentic documentary visual plate via Pollinations...")
        if _pollinations_image(pollin_prompt, img_path, w, h):
            is_v = True
            v_reason = ""
            if narration:
                is_v, v_reason = _verify_image_file_with_vision(img_path, narration=narration, query=query, topic=topic)
            if not is_v:
                print(f"[B-roll] Synthesized Pollinations image REJECTED by vision check: {v_reason}")
                if os.path.exists(img_path):
                    try: os.remove(img_path)
                    except Exception: pass
            else:
                print(f"[B-roll] Segment {segment_index}: Synthesized visual plate verified. Applying Ken Burns…")
                with open(pollin_tracker, "w") as pf:
                    pf.write(str(used_pollin + 1))
                _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                if os.path.exists(stale_credit_f):
                    try: os.remove(stale_credit_f)
                    except Exception: pass
                return out_path

    # High-Priority Fallback: Targeted Wikipedia/Wikimedia HD photo search for query or alt queries
    all_fallback_queries = [sanitized_q, clean_fallback, general_fallback]
    if alt_queries:
        all_fallback_queries.extend([_sanitize_broll_query(aq) for aq in alt_queries])
    if topic:
        _san_t = _sanitize_broll_query(topic)[:80]
        if _san_t:
            all_fallback_queries.append(_san_t)
    seen_fq = set()
    for fq in all_fallback_queries:
        if not fq or fq.lower() in seen_fq or time.monotonic() > fast_img_deadline:
            continue
        seen_fq.add(fq.lower())
        try:
            print(f"[B-roll] Segment {segment_index}: Attempting targeted Wikipedia HD photo for '{fq}'...")
            if _wikipedia_hd_image(fq, img_path, used_urls=used_urls, topic=topic, narration=narration) and _passes_dedup(img_path, "Wikipedia HD"):
                print(f"[B-roll] Segment {segment_index}: Authentic Wikipedia photo secured for '{fq}'. Applying Ken Burns...")
                _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                _maybe_extract_shot_b(segment_index, img_path, w, h, duration, channel, budget_fn=budget_exceeded, used_urls=used_urls, alt_queries=alt_queries, topic=topic)
                if os.path.exists(stale_credit_f):
                    try: os.remove(stale_credit_f)
                    except Exception: pass
                return out_path
            wm_url = _wikimedia_image(fq, used_urls=used_urls)
            if wm_url:
                r_wm = requests.get(wm_url, timeout=15, headers={"User-Agent": WIKIMEDIA_USER_AGENT})
                if r_wm.status_code == 200 and len(r_wm.content) > 10_000:
                    with open(img_path, "wb") as f_wm:
                        f_wm.write(r_wm.content)
                    if _validate_and_normalize_image(img_path):
                        is_v_wm = True
                        if narration:
                            is_v_wm, _ = _verify_image_file_with_vision(img_path, narration=narration, query=fq, topic=topic)
                        if is_v_wm:
                            if used_urls is not None:
                                used_urls.add(wm_url)
                            print(f"[B-roll] Segment {segment_index}: Authentic Wikimedia photo secured for '{fq}'. Applying Ken Burns...")
                            _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                            _maybe_extract_shot_b(segment_index, img_path, w, h, duration, channel, budget_fn=budget_exceeded, used_urls=used_urls, alt_queries=alt_queries, topic=topic)
                            if os.path.exists(stale_credit_f):
                                try: os.remove(stale_credit_f)
                                except Exception: pass
                            return out_path
                        _REJECTED_WIKI_IMAGE_URLS.add(wm_url)
                        try: os.remove(img_path)
                        except Exception: pass
        except Exception as e_fb:
            print(f"[B-roll] Segment {segment_index}: Fallback photo search error: {e_fb}")

    # Real photographic emergency guarantee (broaden concrete topic nouns to Pexels/Pixabay/Openverse Photos BEFORE any synthetic card)
    broad_photo_q = [q_p for q_p in [_make_clean_fallback(topic), clean_fallback, f"{channel} photograph"] if q_p]
    for bpq in broad_photo_q:
        for pfn, lbl_p in ((lambda q: _pexels_photo(q, orientation=orientation, used_urls=used_urls), "PEXELS // DOCUMENTARY PHOTO"), (_pixabay_photo, "PIXABAY // DOCUMENTARY PHOTO")):
            try:
                bu = pfn(bpq)
                if bu and (used_urls is None or bu not in used_urls):
                    rb = requests.get(bu, timeout=12, headers={"User-Agent": "yt-auto-fleet/2.0"})
                    if rb.status_code == 200 and len(rb.content) > 10_000:
                        with open(img_path, "wb") as fb:
                            fb.write(rb.content)
                        if _validate_and_normalize_image(img_path):
                            is_vb = True
                            if narration:
                                is_vb, _ = _verify_image_file_with_vision(img_path, narration=narration, query=bpq, topic=topic)
                            if is_vb:
                                if used_urls is not None:
                                    used_urls.add(bu)
                                _save_broll_source_meta(segment_index, lbl_p, bu)
                                _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
                                _maybe_extract_shot_b(segment_index, img_path, w, h, duration, channel, budget_fn=budget_exceeded, used_urls=used_urls, alt_queries=alt_queries, topic=topic)
                                return out_path
            except Exception:
                pass

    # V7.4 real-footage ladder instead of the placeholder card ("FIELD EVIDENCE PLATE" was pure slop)
    held = _real_footage_hold(segment_index, query, format_type, duration, narration, used_urls, channel, topic, w, h)
    if held:
        return held
    # Absolute last resort (no real clip exists anywhere in this video yet)
    print(f"[B-roll] Segment {segment_index}: no real footage anywhere; using textured card as last resort.")
    try:  # V7.5.3: flag it; run_generate re-holds from later segments' real clips once they exist
        open(f"output/broll_{segment_index}_card.flag", "w").write(query or "")
    except Exception:
        pass
    _pil_placeholder(sanitized_q or query, w, h, img_path)
    _image_to_ken_burns_video(img_path, out_path, w, h, duration, niche=channel, caption="")
    return out_path


def _real_footage_hold(segment_index, query, format_type, duration, narration, used_urls, channel, topic, w, h,
                       donor_only: bool = False):
    """1) precision engine with a broad subject query and a lower bar; 2) hold on a real clip already chosen
    for another segment, from a different time window (never the identical frames)."""
    out_path = f"output/broll_{segment_index}.mp4"
    subject = ""
    try:
        subject = str(json.load(open("output/topic.json")).get("subject") or "")
    except Exception:
        pass
    try:
        if donor_only:
            raise StopIteration
        from pipeline import precision_broll as _pr
        got = _pr.fetch(subject or query, format_type, segment_index, duration, narration,
                        [query], used_urls, channel, topic, accept_min=min(_pr.ACCEPT_MIN, 62), broad=True)
        if got and os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
            _p_st = f"output/broll_{segment_index}.jpg"
            if os.path.exists(_p_st):
                try: os.remove(_p_st)
                except OSError: pass
            print(f"[B-roll] Segment {segment_index}: broad subject retry found real footage.")
            return out_path
    except StopIteration:
        pass
    except Exception as e:
        print(f"[B-roll] broad subject retry failed: {e}")
    import glob as _g
    try:
        base = int(str(segment_index).split("_")[0])
    except ValueError:
        base = -1
    donors = []
    for f in sorted(_g.glob("output/broll_[0-9]*.mp4")):
        m = re.match(r"output/broll_(\d+)\.mp4$", f)
        if not m or int(m.group(1)) == base or os.path.getsize(f) < 10_000:
            continue
        if os.path.exists(f"output/broll_{m.group(1)}.jpg"):
            continue  # stills are not real footage
        donors.append((abs(int(m.group(1)) - base), f, int(m.group(1))))
    donors.sort()
    _borrowed = set()
    for _f in _g.glob("output/broll_*_winner.json"):
        try:
            _mq = str(json.load(open(_f)).get("matched_query", ""))
            if _mq.startswith("hold from segment "):
                _borrowed.add(int(_mq.rsplit(" ", 1)[-1]))
        except Exception:
            pass
    donors = [d for d in donors if d[2] not in _borrowed] + [d for d in donors if d[2] in _borrowed]
    for _, src, j in donors:
        try:
            d = _get_video_duration_fast(src) or 0.0
            ss = max(0.0, d - duration - 0.2) if d > duration + 1.0 else 0.0  # far end of the donor clip
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ss:.2f}", "-i", src, "-t", f"{duration + 0.5:.2f}",
                            "-vf", "hflip,scale=trunc(iw*1.15/2)*2:-2,crop=trunc(iw/1.15/2)*2:trunc(ih/1.15/2)*2" if j % 2 == 0 else "scale=trunc(iw*1.18/2)*2:-2,crop=trunc(iw/1.18/2)*2:trunc(ih/1.18/2)*2", "-an", "-c:v", "libx264", "-preset", "veryfast",
                            "-crf", "17", "-pix_fmt", "yuv420p", out_path], check=True, timeout=240)
            if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
                try:
                    import shutil as _sh
                    if os.path.exists(f"output/broll_{j}_credit.json"):
                        _sh.copy(f"output/broll_{j}_credit.json", f"output/broll_{segment_index}_credit.json")
                    with open(f"output/broll_{segment_index}_winner.json", "w") as wf:
                        json.dump({"matched_query": f"hold from segment {j}", "source": "HOLD"}, wf)
                except Exception:
                    pass
                _p_st = f"output/broll_{segment_index}.jpg"
                if os.path.exists(_p_st):
                    try: os.remove(_p_st)
                    except OSError: pass
                print(f"[B-roll] Segment {segment_index}: real-footage HOLD from segment {j} (t={ss:.1f}s).")
                return out_path
        except Exception as e:
            print(f"[B-roll] hold from segment {j} failed: {e}")
    return None
