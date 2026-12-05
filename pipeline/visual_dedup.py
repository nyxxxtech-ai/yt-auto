"""Deterministic cross-segment visual deduplication & filmstrip inspection helpers (V11)."""
from __future__ import annotations

import io
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

DEFAULT_MIN_DIFF = float(os.environ.get("VISUAL_DEDUP_MIN_DIFF", "25.0"))
_THUMB_CACHE: dict[tuple[str, float, float], np.ndarray] = {}


def _probe_duration(path: str) -> float:
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            stderr=subprocess.DEVNULL, timeout=6,
        ).decode().strip()
        return max(0.2, float(out))
    except Exception:
        return 3.0


def extract_frame_image(path: str, ratio: float = 0.5) -> Image.Image | None:
    """Return a PIL RGB Image at `ratio` through a video file, or load image directly."""
    if not path or not os.path.exists(path) or os.path.getsize(path) < 500:
        return None
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        try:
            with Image.open(path) as im:
                return im.convert("RGB")
        except Exception:
            return None
    dur = _probe_duration(path)
    ss = max(0.1, min(max(0.1, dur - 0.25), dur * ratio))
    fd, tmp_jpg = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-threads", "2", "-ss", f"{ss:.2f}", "-i", path,
             "-vf", "scale=-2:720", "-vframes", "1", "-q:v", "3", tmp_jpg],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
        )
        if os.path.exists(tmp_jpg) and os.path.getsize(tmp_jpg) > 500:
            with Image.open(tmp_jpg) as im:
                return im.convert("RGB")
    except Exception:
        pass
    finally:
        try:
            os.remove(tmp_jpg)
        except OSError:
            pass
    return None


def thumb_array_from_image(im: Image.Image) -> np.ndarray:
    """Central 64x40 grayscale crop array matching judge duplicate geometry."""
    return np.array(im.convert("L").resize((64, 64)), dtype=float)[12:52, :]


def check_blank_image(im: Image.Image) -> tuple[bool, str]:
    """Return (is_ok, reason) checking dark/flat/blank-white screens."""
    gray = np.array(im.convert("L"))
    mean_lum = float(np.mean(gray))
    std_lum = float(np.std(gray))
    if std_lum < 12.0 or (mean_lum < 48.0 and std_lum < 14.0):
        return False, f"Dark or flat featureless screen (mean={mean_lum:.1f}, std={std_lum:.1f})"
    if mean_lum > 225.0 and std_lum < 20.0:
        return False, f"Blank white screen (mean={mean_lum:.1f})"
    return True, ""


def thumb_array(path_or_bytes: str | bytes, ratio: float = 0.5) -> np.ndarray | None:
    """Compute (or return cached) 64x40 grayscale thumb for a video, image path, or image bytes."""
    if isinstance(path_or_bytes, (bytes, bytearray)):
        try:
            with Image.open(io.BytesIO(path_or_bytes)) as im:
                return thumb_array_from_image(im)
        except Exception:
            return None
    path = str(path_or_bytes or "")
    if not path or not os.path.exists(path):
        return None
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    key = (os.path.abspath(path), mtime, round(ratio, 2))
    cached = _THUMB_CACHE.get(key)
    if cached is not None:
        return cached
    im = extract_frame_image(path, ratio=ratio)
    if im is None:
        return None
    arr = thumb_array_from_image(im)
    if len(_THUMB_CACHE) > 256:
        _THUMB_CACHE.clear()
    _THUMB_CACHE[key] = arr
    return arr


def existing_segment_thumbs(output_dir: str = "output", exclude_idx: int | None = None,
                            max_segs: int = 25) -> dict[int, np.ndarray]:
    """Collect normalized mid-frame thumbnails of all existing broll_{j}.mp4/jpg except `exclude_idx`."""
    out: dict[int, np.ndarray] = {}
    base = Path(output_dir)
    for j in range(max_segs):
        if exclude_idx is not None and j == exclude_idx:
            continue
        mp4 = base / f"broll_{j}.mp4"
        jpg = base / f"broll_{j}.jpg"
        target = str(mp4) if mp4.exists() and mp4.stat().st_size > 10_000 else (
            str(jpg) if jpg.exists() and jpg.stat().st_size > 1000 else ""
        )
        if not target:
            continue
        arr = thumb_array(target, ratio=0.5)
        if arr is not None:
            out[j] = arr
    return out


def is_visual_duplicate(cand_path_or_bytes: str | bytes, segment_index: int,
                        min_diff: float = DEFAULT_MIN_DIFF,
                        output_dir: str = "output") -> tuple[bool, int | None, float]:
    """Return (is_dup, matching_seg_idx, min_pixel_diff) against all other segments' active clips."""
    cand_arr = thumb_array(cand_path_or_bytes, ratio=0.5)
    if cand_arr is None:
        return False, None, 999.0
    peers = existing_segment_thumbs(output_dir=output_dir, exclude_idx=segment_index)
    best_idx, best_diff = None, 999.0
    for j, peer_arr in peers.items():
        diff = float(np.mean(np.abs(cand_arr - peer_arr)))
        if diff < best_diff:
            best_diff = diff
            best_idx = j
    if best_idx is not None and best_diff < min_diff:
        return True, best_idx, best_diff
    return False, best_idx, best_diff


def extract_filmstrip_bytes(video_path: str, points: tuple[float, ...] = (0.2, 0.5, 0.8),
                            max_w: int = 360) -> bytes | None:
    """Stitch up to 3 frames from a clip into one compact JPEG strip for holistic vision review."""
    imgs = []
    for pt in points:
        im = extract_frame_image(video_path, ratio=pt)
        if im is not None:
            im.thumbnail((max_w, max_w))
            imgs.append(im)
    if not imgs:
        return None
    if len(imgs) == 1:
        buf = io.BytesIO()
        imgs[0].save(buf, "JPEG", quality=85)
        return buf.getvalue()
    hgt = min(im.height for im in imgs)
    resized = [im.resize((max(1, int(im.width * hgt / im.height)), hgt)) for im in imgs]
    strip = Image.new("RGB", (sum(im.width for im in resized) + 6 * (len(resized) - 1), hgt), (0, 0, 0))
    x = 0
    for im in resized:
        strip.paste(im, (x, 0))
        x += im.width + 6
    buf = io.BytesIO()
    strip.save(buf, "JPEG", quality=85)
    return buf.getvalue()
