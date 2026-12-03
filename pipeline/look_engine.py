"""
Look Engine (V6) — editorial colour, caption styling and ASS motion graphics.

Research-driven rules (see PROJECT.md §9):
* The loudest "AI video" tells are over-saturated synthetic colour, neon accents
  (electric cyan / acid lime / acid yellow) and uniform machine-smooth motion. The previous
  channel profiles used exactly those accents and every grade pushed saturation to 1.10-1.18.
* Premium documentary houses use a restrained, print-derived palette: a near-black ink, an
  off-white paper, ONE confident accent (signal red, ochre, brass, safety orange...), and a
  slightly matte, desaturated grade so real footage from different sources reads as one film.
* Visual identity must vary per video (YouTube Jul-2026 "template-based" rule), so every
  channel owns 3 palettes x 3 caption styles that rotate without immediate repeats.

Everything here is pure data + string builders: ASS is rendered by libass inside the existing
single FFmpeg pass, so the motion graphics cost ~0 extra render time on GitHub runners.
"""
from __future__ import annotations

import json
import os
import random
import re
from typing import Any

STATE_PATH = "creative_state.json"

# grade: YUV-native chain (eq + lutyuv) — no RGB round-trip, keeps the 4.7x render speedup.
#   lutyuv y: lifts blacks (+~12) and rolls off highlights (x0.93) = filmic matte.
#   eq saturation <= 1.0 kills the synthetic over-saturation tell.
_MATTE = "lutyuv=y='clip(val*0.93+12,16,235)'"

PALETTES: dict[str, list[dict[str, Any]]] = {
    "science": [
        {"id": "lab_signal", "ink": "#101215", "paper": "#F3EFE7", "accent": "#E5483B", "accent2": "#F2B544",
         "grade": f"eq=contrast=1.05:saturation=0.94:gamma=0.97:gamma_b=1.02,{_MATTE}"},
        # V10.21: UI-blue headline accents (#3D6BF2/#4C8BF5) read as generic AI colour on grey industrial footage
        # (crawler demo 'BUBBLES VS LASERS'); warm amber headline, muted cyanotype blue as secondary
        {"id": "cobalt_print", "ink": "#0E1320", "paper": "#F1F2EE", "accent": "#F4C95D", "accent2": "#5E7FA8",
         "grade": f"eq=contrast=1.06:saturation=0.92:gamma=0.96:gamma_b=1.03:gamma_r=0.99,{_MATTE}"},
        {"id": "sodium_lamp", "ink": "#14110D", "paper": "#F5EFE2", "accent": "#F29F3D", "accent2": "#7FB7BE",
         "grade": f"eq=contrast=1.05:saturation=0.95:gamma=0.97:gamma_r=1.02:gamma_b=0.99,{_MATTE}"},
    ],
    "nature": [
        {"id": "field_ochre", "ink": "#12130E", "paper": "#F4EFE1", "accent": "#E0A526", "accent2": "#8DB580",
         "grade": f"eq=contrast=1.04:saturation=0.96:gamma=0.97:gamma_r=1.01,{_MATTE}"},
        {"id": "rust_moss", "ink": "#111310", "paper": "#F1EEE4", "accent": "#D1603D", "accent2": "#A7C4A0",
         "grade": f"eq=contrast=1.05:saturation=0.94:gamma=0.97:gamma_g=1.01,{_MATTE}"},
        {"id": "deep_tide", "ink": "#0B1416", "paper": "#EEF1EC", "accent": "#F2C14E", "accent2": "#4F9DA6",
         "grade": f"eq=contrast=1.06:saturation=0.93:gamma=0.96:gamma_b=1.02,{_MATTE}"},
    ],
    "history": [
        {"id": "oxblood_bone", "ink": "#140F0D", "paper": "#EDE6D6", "accent": "#A3271C", "accent2": "#C9A227",
         "grade": f"eq=contrast=1.08:saturation=0.86:gamma=0.95:gamma_r=1.02:gamma_b=0.97,{_MATTE}"},
        {"id": "brass_ledger", "ink": "#15120C", "paper": "#F0E8D5", "accent": "#C99A2E", "accent2": "#8C3B2E",
         "grade": f"eq=contrast=1.07:saturation=0.84:gamma=0.95:gamma_r=1.02:gamma_b=0.97,{_MATTE}"},
        {"id": "field_grey", "ink": "#121314", "paper": "#ECEAE4", "accent": "#C8553D", "accent2": "#9AA39A",
         "grade": f"eq=contrast=1.08:saturation=0.80:gamma=0.95,{_MATTE}"},
    ],
    "engineering": [
        {"id": "safety_orange", "ink": "#121416", "paper": "#F2F1EC", "accent": "#FF6B1A", "accent2": "#5B8DB8",
         "grade": f"eq=contrast=1.07:saturation=0.93:gamma=0.96:gamma_b=1.01,{_MATTE}"},
        {"id": "hazard_steel", "ink": "#101214", "paper": "#EFEFEA", "accent": "#F5C518", "accent2": "#E4572E",
         "grade": f"eq=contrast=1.07:saturation=0.90:gamma=0.96:gamma_b=1.02,{_MATTE}"},
        {"id": "blueprint", "ink": "#0D1522", "paper": "#EEF2F5", "accent": "#FFB238", "accent2": "#6F93B8",
         "grade": f"eq=contrast=1.06:saturation=0.92:gamma=0.96:gamma_b=1.03,{_MATTE}"},
    ],
    "business": [
        {"id": "terminal_amber", "ink": "#0F0F10", "paper": "#F2EFE9", "accent": "#FB8B1E", "accent2": "#4FA37A",
         "grade": f"eq=contrast=1.07:saturation=0.90:gamma=0.96,{_MATTE}"},
        {"id": "salmon_ledger", "ink": "#16110F", "paper": "#FBEFE3", "accent": "#D9435B", "accent2": "#2E6F95",
         "grade": f"eq=contrast=1.05:saturation=0.92:gamma=0.97:gamma_r=1.01,{_MATTE}"},
        {"id": "mint_print", "ink": "#0E1311", "paper": "#F0F2EE", "accent": "#2FA36B", "accent2": "#E8B23A",
         "grade": f"eq=contrast=1.06:saturation=0.90:gamma=0.96,{_MATTE}"},
    ],
}

# V8.8: "documentary" = sentence case, Inter SemiBold, soft halo instead of a thick outline, phrase-length lines,
# accent ONLY on the line's key word(s). The CapCut "marker" box / "pop" bounce read as template Shorts.
CAPTION_STYLES = [c.strip() for c in os.environ.get("CAPTION_STYLES", "documentary").split(",") if c.strip()]


def hex_to_ass(hex_color: str, alpha: str = "00") -> str:
    h = hex_color.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha}{b}{g}{r}&".upper().replace("&H", "&H", 1)


def _load_state() -> dict:
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def ensure_look(script: dict, channel: str) -> dict:
    """V8: deterministic fallback look (seeded by title) so captions + grade never fall back to the legacy
    neon accents / saturation-1.18 teal grade when the creative-director pass was skipped."""
    if script.get("look"):
        return script["look"]
    import hashlib
    rng = random.Random(int(hashlib.sha1(str(script.get("title") or script.get("topic") or "").encode()).hexdigest()[:8], 16))
    pals = PALETTES.get(channel) or PALETTES["science"]
    script["look"] = {"palette": rng.choice(pals), "caption_style": rng.choice(CAPTION_STYLES)}
    return script["look"]


def pick_look(channel: str) -> dict:
    """Pick palette + caption style, never repeating the previous video's combination."""
    state = _load_state()
    ch_state = state.get(channel, {})
    recent_pal = ch_state.get("recent_palettes", [])[-1:]
    recent_cap = ch_state.get("recent_captions", [])[-1:]
    pals = PALETTES.get(channel) or PALETTES["science"]
    pal = random.choice([p for p in pals if p["id"] not in recent_pal] or pals)
    cap = random.choice([c for c in CAPTION_STYLES if c not in recent_cap] or CAPTION_STYLES)
    ch_state["recent_palettes"] = (ch_state.get("recent_palettes", []) + [pal["id"]])[-8:]
    ch_state["recent_captions"] = (ch_state.get("recent_captions", []) + [cap])[-8:]
    state[channel] = ch_state
    try:
        with open(STATE_PATH, "w") as f:
            json.dump(state, f, indent=1)
    except Exception:
        pass
    return {"palette": pal, "caption_style": cap}


def apply_look_to_profile(profile: dict, look: dict | None) -> dict:
    """Return a copy of the channel profile with palette colours swapped in."""
    if not look or not look.get("palette"):
        return profile
    p = look["palette"]
    out = dict(profile)
    out["c_base"] = hex_to_ass(p["paper"])
    out["c_active"] = hex_to_ass(p["accent"])
    out["c_power"] = hex_to_ass(p["accent"])
    out["outline_color"] = hex_to_ass(p["ink"])
    out["shadow_color"] = hex_to_ass(p["ink"], "80")
    out["badge_border"] = p["accent"]
    out["color_curves"] = p["grade"]
    return out


# ── Caption word renderers ──────────────────────────────────────────────────────

def active_word_tags(style: str, look: dict, dur_ms: int, emphasis: bool) -> str:
    """ASS override block for the currently spoken word."""
    p = look["palette"]
    ink, paper, acc = hex_to_ass(p["ink"]), hex_to_ass(p["paper"]), hex_to_ass(p["accent"])
    in_ms = min(70, max(30, int(dur_ms * 0.3)))
    if style == "marker":
        # Ink letters on a solid accent marker: thick accent border fills the counters of the
        # glyphs and reads as a highlighter block (CapCut/Vox-style) without per-glyph metrics.
        return (
            f"{{\\c{ink}\\3c{acc}\\bord15\\shad0\\blur0.6\\alpha&H00&"
            f"\\fscx96\\fscy96\\t(0,{in_ms},0.6,\\fscx{104 if emphasis else 101}\\fscy{104 if emphasis else 101})}}"
        )
    if style == "editorial":
        # Accent-coloured word, no bounce — confident, magazine-like.
        return f"{{\\c{acc}\\3c{ink}\\bord6\\shad2\\4c{hex_to_ass(p['ink'], '60')}\\alpha&H00&}}"
    # pop: restrained scale accent (≤ 108%, the old 112-118% read as cheap)
    return (
        f"{{\\c{acc}\\3c{ink}\\bord7\\alpha&H00&\\fscx94\\fscy94"
        f"\\t(0,{in_ms},0.8,\\fscx{108 if emphasis else 104}\\fscy{108 if emphasis else 104})"
        f"\\t({in_ms},{in_ms + 90},1,\\fscx100\\fscy100)}}"
    )


def doc_word_tags(look: dict, key: bool, state: str) -> str:
    """documentary style: state = 'said' | 'now' | 'next'. Upcoming words sit at ~70% opacity and fill in as they
    are spoken (quiet karaoke); key words carry the accent for the whole phrase. Soft dark halo, no hard outline."""
    p = look["palette"]
    col = hex_to_ass(p["accent"]) if key else hex_to_ass(p["paper"])
    alpha = {"said": "&H00&", "now": "&H00&", "next": "&H55&"}.get(state, "&H00&")
    return f"{{\\c{col}\\1a{alpha}\\3c&H000000&\\3a&H70&\\bord4\\blur6\\shad0\\fscx100\\fscy100}}"


def idle_word_tags(style: str, look: dict, spoken: bool) -> str:
    p = look["palette"]
    alpha = "&H30&" if spoken else "&H00&"
    return f"{{\\c{hex_to_ass(p['paper'])}\\3c{hex_to_ass(p['ink'])}\\bord{6 if style != 'marker' else 7}\\shad2\\alpha{alpha}\\fscx100\\fscy100}}"


# ── Motion graphics (ASS) ────────────────────────────────────────────────────────

def _fmt(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


_NUM_RE = re.compile(r"(?P<pre>[^\d\-]*?)(?P<num>-?\d[\d,]*(?:\.\d+)?)(?P<post>.*)")


def stat_card_events(text: str, kicker: str, t0: float, t1: float, look: dict,
                     res=(1080, 1920), y: int = 560) -> list[str]:
    """Kinetic stat callout: kicker types on, accent rule wipes in, number counts up, holds, exits.

    Number count-up = sequence of short events with eased values (libass has no text tweening).
    """
    p = look["palette"]
    ink, paper, acc = hex_to_ass(p["ink"]), hex_to_ass(p["paper"]), hex_to_ass(p["accent"])
    W = res[0]
    cx = W // 2
    text = re.sub(r"[{}\\]", "", str(text or "")).strip().upper()[:28]
    text = re.sub(r"(\d)\s*(?:DEG(?:REES?)?\s*)?([CF])\b", r"\1°\2", text)  # V9.48: "1,000 C" -> "1,000°C"
    text = re.sub(r"(\d)\s*DEG(?:REES?|S)?\b", r"\1°", text, flags=re.I)  # V10.22: "5 DEG INCLINE" -> "5° INCLINE"
    kicker = re.sub(r"[{}\\]", "", str(kicker or "")).strip().upper()[:22]
    if not text or t1 - t0 < 0.9:
        return []
    ev: list[str] = []
    exit_ms = 220
    dur_ms = int((t1 - t0) * 1000)

    # 1) Accent rule: wipes left→right via animated \clip, retracts on exit
    rule_w, rule_h = 360, 10
    rx0 = cx - rule_w // 2
    ev.append(
        f"Dialogue: 6,{_fmt(t0)},{_fmt(t1)},MG,,0,0,0,,"
        f"{{\\an7\\pos({rx0},{y - 92})\\p1\\c{acc}\\bord0\\shad0"
        f"\\clip({rx0},{y - 100},{rx0},{y - 70})\\t(0,260,0.5,\\clip({rx0},{y - 100},{rx0 + rule_w},{y - 70}))"
        f"\\t({dur_ms - exit_ms},{dur_ms},\\clip({rx0 + rule_w},{y - 100},{rx0 + rule_w},{y - 70}))}}"
        f"m 0 0 l {rule_w} 0 {rule_w} {rule_h} 0 {rule_h}{{\\p0}}"
    )
    # 2) Kicker: letter-by-letter type-on above the rule
    if kicker:
        step = min(0.035, 0.4 / max(1, len(kicker)))
        for i in range(1, len(kicker) + 1):
            s = t0 + 0.08 + (i - 1) * step
            e = (t0 + 0.08 + i * step) if i < len(kicker) else t1
            ev.append(
                f"Dialogue: 6,{_fmt(s)},{_fmt(e)},MGK,,0,0,0,,"
                f"{{\\an2\\pos({cx},{y - 108})\\c{paper}\\3c{ink}\\bord1.6\\shad0\\fsp5"
                + (f"\\t({int((e - s) * 1000) - exit_ms},{int((e - s) * 1000)},\\alpha&HFF&)" if i == len(kicker) else "")
                + f"}}{kicker[:i]}"
            )
    # 3) Main figure: count-up if numeric, else slam-in
    m = _NUM_RE.match(text)
    base = f"{{\\an8\\pos({cx},{y - 60})\\c{paper}\\3c{ink}\\bord8\\shad3\\4c{hex_to_ass(p['ink'], '50')}"
    if m and m.group("num"):
        raw = m.group("num").replace(",", "")
        try:
            target = float(raw)
        except ValueError:
            target = None
        if target is not None and abs(target) < 1e13:
            decimals = len(raw.split(".")[1]) if "." in raw else 0
            count_s = min(0.6, (t1 - t0) * 0.35)
            frames = max(12, min(24, int(round(count_s * 30))))  # V9.24: one new value per video frame (no ticking)
            for k in range(frames):
                prog = (k + 1) / frames
                eased = 1 - (1 - prog) ** 3  # easeOutCubic
                val = target * eased
                num_s = f"{val:,.{decimals}f}" if decimals else f"{int(round(val)):,}"
                s = t0 + 0.12 + k * count_s / frames
                e = t0 + 0.12 + (k + 1) * count_s / frames if k < frames - 1 else t1
                tail = (
                    f"\\t({int((e - s) * 1000) - exit_ms},{int((e - s) * 1000)},0.5,\\alpha&HFF&\\fscy40)"
                    if k == frames - 1 else ""
                )
                # V9.24 soft entry: fade + rise across the first 4 values (~130 ms) instead of a 1-frame pop
                ent = ""
                if k < 4:
                    ent = f"\\alpha&H{int(255 * (1 - (k + 1) / 4)):02X}&\\fscy{85 + 5 * (k + 1)}"
                ev.append(
                    f"Dialogue: 7,{_fmt(s)},{_fmt(e)},MG,,0,0,0,,{base}{ent}{tail}}}"
                    f"{m.group('pre')}{num_s}{{\\c{acc}}}{m.group('post')}"
                )
            return ev
    ev.append(
        f"Dialogue: 7,{_fmt(t0 + 0.1)},{_fmt(t1)},MG,,0,0,0,,{base}\\fscx130\\fscy130\\alpha&HFF&"
        f"\\t(0,180,0.5,\\fscx100\\fscy100\\alpha&H00&)"
        f"\\t({dur_ms - 100 - exit_ms},{dur_ms - 100},0.5,\\alpha&HFF&\\fscy40)}}{text}"
    )
    return ev


# ── V9.35 data glyphs: a thin, true-to-scale graphic under the count-up number. Only for units where a shape
#    MEANS something (editorial data-viz, not decoration): a percent fills a bar, "N x" compares a 1x sliver with an
#    N x bar at true scale, a time span sweeps a stopwatch ring. Everything else keeps the plain card. ──
_PCT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*(?:%|PERCENT\b)", re.I)
_MULT_RE = re.compile(r"(?<![\d.])(\d[\d,]*(?:\.\d+)?)\s*(?:X|×|TIMES)(?![A-Z])", re.I)
_TIME_RE = re.compile(r"(?<![\d.])(\d[\d,]*(?:\.\d+)?)\s*(?:SEC|SECS|SECOND|SECONDS|MIN|MINS|MINUTE|MINUTES|HOURS?|HRS?|"
                      r"DAYS?|WEEKS?|MONTHS?|YEARS?|YRS?)\b", re.I)


def data_glyph_kind(text: str):
    """('pct', v) | ('mult', v) | ('time', v) | None for a stat-card text."""
    t = str(text or "")
    for kind, rx in (("pct", _PCT_RE), ("mult", _MULT_RE), ("time", _TIME_RE)):
        m = rx.search(t)
        if m:
            try:
                v = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            if kind == "pct" and not (0 < v <= 100):
                continue
            if kind == "mult" and not (1.5 <= v <= 1e7):
                continue
            if kind == "time" and v <= 0:
                continue
            return kind, v
    return None


def _ring_path(cx: float, cy: float, r_out: float, r_in: float, frac: float, n: int = 64) -> str:
    """Closed annulus sector from 12 o'clock clockwise, as an ASS drawing (absolute coords)."""
    import math
    frac = max(0.0, min(1.0, frac))
    k = max(2, int(round(n * frac)) + 1)
    a0 = -math.pi / 2
    outer = [(cx + r_out * math.cos(a0 + 2 * math.pi * frac * i / (k - 1)),
              cy + r_out * math.sin(a0 + 2 * math.pi * frac * i / (k - 1))) for i in range(k)]
    inner = [(cx + r_in * math.cos(a0 + 2 * math.pi * frac * i / (k - 1)),
              cy + r_in * math.sin(a0 + 2 * math.pi * frac * i / (k - 1))) for i in reversed(range(k))]
    pts = outer + inner
    return "m " + f"{pts[0][0]:.1f} {pts[0][1]:.1f} l " + " ".join(f"{x:.1f} {y:.1f}" for x, y in pts[1:])


def data_glyph_events(text: str, t0: float, t1: float, look: dict, res=(1080, 1920), y: int = 560) -> list[str]:
    """Supporting graphic for stat_card_events(text, t0, t1, ..., y): same timing and easing as its count-up
    (starts t0+0.12, runs count_s, exits with the card), drawn in the free band just below the number."""
    kind = data_glyph_kind(text)
    if not kind or t1 - t0 < 1.2:
        return []
    kind, v = kind
    p = look["palette"]
    paper, acc = hex_to_ass(p["paper"]), hex_to_ass(p["accent"])
    ink_a = hex_to_ass(p["ink"], "60")
    W = res[0]
    cx = W // 2
    gy = y + 112                      # number: \an8 at y-60, 132 px -> ends ~y+80
    c0 = t0 + 0.12
    count_s = min(0.6, (t1 - t0) * 0.35)
    dur = int((t1 - c0) * 1000)
    ex = 220
    ms = int(count_s * 1000)
    ev = []
    head = f"Dialogue: 6,{_fmt(c0)},{_fmt(t1)},MG,DG,0,0,0,,{{\\an7\\pos(0,0)\\p1\\bord0\\shad0"
    fade_in = "\\alpha&HFF&\\t(0,140,\\alpha&H00&)"
    fade_out = f"\\t({dur - ex},{dur},\\alpha&HFF&)"
    # \\alpha would override the track's own \\1a; the dim scale track fades on its fill alpha only
    trk_fade = f"\\1a&HFF&\\t(0,140,\\1a&HB0&)\\t({dur - ex},{dur},\\1a&HFF&)"
    if kind in ("pct", "mult"):
        bw, bh = 560, 10
        x0 = cx - bw // 2
        if kind == "pct":
            tracks = [(gy, bw, v / 100.0)]
        else:  # true scale: the 1x reference is a sliver of the N x bar
            tracks = [(gy - 12, bw, 1.0 / v), (gy + 12, bw, 1.0)]
        for i, (ty, full, frac) in enumerate(tracks):
            fw = max(4, int(round(full * frac)))
            if kind == "pct" or i == 0:   # dim full-length track behind the fill (scale reference)
                ev.append(f"{head}\\c{paper}{trk_fade}}}"
                          f"m {x0} {ty} l {x0 + full} {ty} {x0 + full} {ty + bh} {x0} {ty + bh}{{\\p0}}")
            col = acc if (kind == "pct" or i == 1) else paper
            ev.append(f"{head}\\c{col}\\3c{ink_a}\\clip({x0},{ty - 2},{x0},{ty + bh + 2})"
                      f"\\t(0,{ms},0.45,\\clip({x0},{ty - 2},{x0 + fw},{ty + bh + 2}))"
                      f"\\t({dur - ex},{dur},\\clip({x0 + fw},{ty - 2},{x0 + fw},{ty + bh + 2}))}}"
                      f"m {x0} {ty} l {x0 + fw} {ty} {x0 + fw} {ty + bh} {x0} {ty + bh}{{\\p0}}")
        return ev
    # time: stopwatch ring sweeping with the count-up (one drawing per step, eased like the number)
    rcy, r_out, r_in = gy + 58, 56, 46
    ev.append(f"{head}\\c{paper}{trk_fade}}}{_ring_path(cx, rcy, r_out, r_in, 1.0)}{{\\p0}}")
    ev.append(f"{head}\\c{paper}{fade_in}{fade_out}}}"
              f"m {cx - 3} {rcy - r_out - 12} l {cx + 3} {rcy - r_out - 12} {cx + 3} {rcy - r_out - 2} {cx - 3} {rcy - r_out - 2}{{\\p0}}")
    frames = max(12, min(24, int(round(count_s * 30))))
    for k in range(frames):
        prog = 1 - (1 - (k + 1) / frames) ** 3
        s_ = c0 + k * count_s / frames
        e_ = c0 + (k + 1) * count_s / frames if k < frames - 1 else t1
        tail = f"\\t({int((e_ - s_) * 1000) - ex},{int((e_ - s_) * 1000)},\\alpha&HFF&)" if k == frames - 1 else ""
        ev.append(f"Dialogue: 7,{_fmt(s_)},{_fmt(e_)},MG,DG,0,0,0,,{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\c{acc}{tail}}}"
                  f"{_ring_path(cx, rcy, r_out, r_in, prog)}{{\\p0}}")
    return ev


def mg_styles(font_name: str, look: dict) -> list[str]:
    p = look["palette"]
    paper, ink = hex_to_ass(p["paper"]), hex_to_ass(p["ink"])
    return [
        f"Style: MG,{font_name},132,{paper},&H000000FF,{ink},&H80000000,-1,0,0,0,100,100,0,0,1,8,3,8,30,30,0,1",
        f"Style: MGK,{font_name},44,{paper},&H000000FF,{ink},&H00000000,-1,0,0,0,100,100,5,0,1,1.6,0,2,30,30,0,1",
    ]


# ── Camera motion ───────────────────────────────────────────────────────────────

def eased_offset(duration: float, span_px: float, phase: float = 0.0) -> str:
    """FFmpeg crop-expression term: smoothstep ease-in-out travel of `span_px` across the shot,
    plus a sub-pixel organic drift (two incommensurate sines) so moves never look robotic."""
    # V6.1: ease-OUT (motion already moving at the cut, settling at the end) instead of smoothstep,
    # which started every shot at zero velocity; sine "drift" removed — on yuv420 crop it quantised
    # into 2px jitter (critic measured stair-stepping). Span widened so moves read as deliberate.
    d = max(0.5, float(duration))
    p = f"min(1,max(0,t/{d:.3f}))"
    ease = f"(1-pow(1-{p},2))"
    span = max(float(span_px), 45.0 * d)
    return f"(({ease}-0.5)*{span:.1f})"


# ── V7 per-video edit signature ─────────────────────────────────────────────────
def edit_signature(script: dict, n_segments: int | None = None) -> dict:
    """Deterministic per video (seeded by its title/topic) so captions, assembly and SFX agree,
    but different between videos: which cuts whip, how the hook title animates, where it sits."""
    import hashlib
    key = str(script.get("title") or script.get("topic") or "") + str(len(script.get("segments", [])))
    rng = random.Random(int(hashlib.sha1(key.encode()).hexdigest()[:12], 16))
    n = n_segments if n_segments is not None else len(script.get("segments", []))
    cand = [b for b in (1, 3, 4) if b < n]          # beat 2 = reveal keeps its zoom-punch
    whips = sorted(rng.sample(cand, min(2, len(cand)))) if cand else []
    return {
        "whip_beats": whips,
        "hook_anim": rng.choice(["rise", "type", "slam"]),
        "hook_y": rng.choice([430, 470, 520]),
        "callout_style": rng.choice(["card", "annotation"]),
        "annot_side": rng.choice([1, -1]),
    }


def annotation_events(text: str, t0: float, t1: float, look: dict, res=(1080, 1920),
                      anchor=(540, 980), side: int = 1) -> list[str]:
    """V7.2 explainer-style annotation: ring draws around the subject (clip wipe), a hairline leader
    extends diagonally, the label types on at its end; everything retracts in reverse on exit."""
    p = look["palette"]
    ink, paper, acc = hex_to_ass(p["ink"]), hex_to_ass(p["paper"]), hex_to_ass(p["accent"])
    text = re.sub(r"[{}\\]", "", str(text or "")).strip().upper()[:26]
    if not text or t1 - t0 < 1.2:
        return []
    ax, ay = anchor
    r = 74
    dur = int((t1 - t0) * 1000)
    ex = 220
    ev = []
    # ring: two stacked circles (outer accent, inner cut-out) revealed by an expanding clip
    ring = (f"m {-r} 0 b {-r} {-r * 0.55:.0f} {-r * 0.55:.0f} {-r} 0 {-r} b {r * 0.55:.0f} {-r} {r} {-r * 0.55:.0f} {r} 0 "
            f"b {r} {r * 0.55:.0f} {r * 0.55:.0f} {r} 0 {r} b {-r * 0.55:.0f} {r} {-r} {r * 0.55:.0f} {-r} 0")
    ev.append(
        f"Dialogue: 6,{_fmt(t0)},{_fmt(t1)},MG,,0,0,0,,"
        f"{{\\an7\\pos({ax},{ay})\\p1\\bord5\\3c{acc}\\1a&HFF&\\shad0\\blur0.6"
        f"\\clip({ax},{ay},{ax},{ay})\\t(0,260,0.4,\\clip({ax - r - 10},{ay - r - 10},{ax + r + 10},{ay + r + 10}))"
        f"\\t({dur - ex},{dur},\\alpha&HFF&)}}{ring}{{\\p0}}"
    )
    # leader line from ring edge to label
    lx0, ly0 = ax + side * int(r * 0.72), ay - int(r * 0.72)
    lx1, ly1 = ax + side * 250, ay - 300
    lx1 = max(60, min(res[0] - 60, lx1))
    ly1 = max(260, ly1)
    x_lo, x_hi = min(lx0, lx1), max(lx0, lx1)
    grow_from = lx0
    ev.append(
        f"Dialogue: 6,{_fmt(t0 + 0.22)},{_fmt(t1)},MG,,0,0,0,,"
        f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\c{paper}"
        f"\\clip({grow_from},{ly1 - 6},{grow_from},{ly0 + 6})"
        f"\\t(0,240,0.5,\\clip({x_lo - 4},{ly1 - 6},{x_hi + 4},{ly0 + 6}))\\t({dur - 220 - ex},{dur - 220},\\alpha&HFF&)}}"
        f"m {lx0} {ly0} l {lx1} {ly1} {lx1 + 4} {ly1 + 4} {lx0 + 4} {ly0 + 4}{{\\p0}}"
    )
    # dot at the elbow + type-on label
    ev.append(
        f"Dialogue: 7,{_fmt(t0 + 0.44)},{_fmt(t1)},MG,,0,0,0,,"
        f"{{\\an5\\pos({lx1},{ly1})\\p1\\bord0\\c{acc}\\fscx0\\fscy0\\t(0,140,0.5,\\fscx100\\fscy100)"
        f"\\t({dur - 440 - ex},{dur - 440},\\alpha&HFF&)}}m -7 0 b -7 -9 7 -9 7 0 b 7 9 -7 9 -7 0{{\\p0}}"
    )
    align = 4 if side > 0 else 6
    est_w = int(len(text) * 64 * 0.52)  # condensed caps ~0.52 em
    if side > 0 and lx1 + 18 + est_w > res[0] - 40:
        align, side_lbl = 6, -1          # no room on the right: hang the label to the left of the elbow
    elif side < 0 and lx1 - 18 - est_w < 40:
        align, side_lbl = 4, 1
    else:
        side_lbl = side
    step = min(0.03, 0.35 / max(1, len(text)))
    for i in range(1, len(text) + 1):
        s = t0 + 0.5 + (i - 1) * step
        e = (t0 + 0.5 + i * step) if i < len(text) else t1
        fade = f"\\t({int((e - s) * 1000) - ex},{int((e - s) * 1000)},\\alpha&HFF&)" if i == len(text) else ""
        ev.append(
            f"Dialogue: 7,{_fmt(s)},{_fmt(e)},MGK,,0,0,0,,"
            f"{{\\an{align}\\pos({lx1 + side_lbl * 18},{ly1 - 4})\\fs64\\c{paper}\\3c{ink}\\bord3\\shad1{fade}}}{text[:i]}"
        )
    return ev
