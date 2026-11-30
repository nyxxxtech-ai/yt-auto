"""
Media licensing policy (V6) — keeps the channels alive long-term.

A burned-in "Credit: @creator" badge does NOT make downloading another creator's YouTube
footage lawful, and YouTube's reused-content review explicitly ignores permission/fair-use
claims. One Content ID strike cluster or a reused-content review takes down monetization for
the whole channel. So by default:

* YouTube B-roll is searched ONLY through YouTube's Creative Commons filter
  (sp=EgIwAQ%3D%3D — verified 2026-11-30 to return "Creative Commons Attribution license
  (reuse allowed)" uploads). CC-BY requires attribution, which the existing credit/description
  pipeline already provides.
* Reddit-hosted clips (unknown provenance, usually re-uploads) are disabled.
* Licensed stock (Pexels, Pixabay, Coverr) and public-domain / CC institutional archives
  (NASA, DVIDS, Wikimedia Commons, Internet Archive) are tried before YouTube.

Overrides (env):
  YOUTUBE_LICENSE_MODE = cc (default) | any | off
  ALLOW_REDDIT_BROLL   = 0 (default) | 1
"""
from __future__ import annotations

import os
import urllib.parse

YOUTUBE_CC_FILTER = "EgIwAQ%3D%3D"


def youtube_mode() -> str:
    mode = (os.environ.get("YOUTUBE_LICENSE_MODE") or "cc").strip().lower()
    return mode if mode in ("cc", "any", "off") else "cc"


def youtube_enabled() -> bool:
    return youtube_mode() != "off"


def reddit_enabled() -> bool:
    return os.environ.get("ALLOW_REDDIT_BROLL", "0") == "1"


def youtube_search_target(query: str, n: int) -> tuple[str, dict]:
    """Return (yt-dlp target, extra ydl opts) honouring the licensing mode."""
    if youtube_mode() == "cc":
        url = (
            "https://www.youtube.com/results?search_query="
            + urllib.parse.quote_plus(query)
            + f"&sp={YOUTUBE_CC_FILTER}"
        )
        return url, {"playlistend": int(n)}
    return f"ytsearch{int(n)}:{query}", {}


def reorder_sources(sources: list[str]) -> list[str]:
    """Licensed/public-domain sources first, YouTube (CC) last, Reddit removed unless allowed."""
    out = [s for s in sources if s != "reddit" or reddit_enabled()]
    if not youtube_enabled():
        out = [s for s in out if s != "youtube"]
    if "youtube" in out:
        out = [s for s in out if s != "youtube"] + ["youtube"]
    return out
