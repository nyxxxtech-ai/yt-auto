"""V7.3 local CLIP ranker (MobileCLIP-S0, int8 ONNX: 12 MB vision + 43 MB text).

Zero-API-quota image<->text similarity on the 1/8-OCPU box. Used as a PRE-filter so Gemini vision
(the scarce, rate-limited resource) only judges the few frames/clips that are plausibly right:
  * yt_moments: pick which keyframes go onto the contact sheet (instead of uniform sampling)
  * precision_broll: re-rank stock candidates before the vision call
Never a final judge: CLIP is good at "is there a glass drop in this frame", bad at nuance.
Any failure -> callers fall back to their previous behaviour.
"""
from __future__ import annotations

import io
import os
import threading

import numpy as np

_DIR = os.environ.get("CLIP_DIR", "/opt/yt-auto-fleet/models/mobileclip_s0")
_HF = "https://huggingface.co/Xenova/mobileclip_s0/resolve/main"
# fp32 vision (45 MB): the int8 vision export is broken (publisher forces fp32 too; verified: int8
# labelled every frame "plasma"). int8 text is fine.
_FILES = {"vision": "onnx/vision_model.onnx", "text": "onnx/text_model_quantized.onnx",
          "tok": "tokenizer.json"}
_LOCK = threading.Lock()
_S = {}
_TXT_VEC: dict[str, np.ndarray] = {}


def _ensure() -> bool:
    if _S.get("ok") is not None:
        return _S["ok"]
    with _LOCK:
        if _S.get("ok") is not None:
            return _S["ok"]
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
            os.makedirs(_DIR, exist_ok=True)
            for k, rel in _FILES.items():
                dst = os.path.join(_DIR, os.path.basename(rel))
                if not os.path.exists(dst) or os.path.getsize(dst) < 1000:
                    import requests
                    with requests.get(f"{_HF}/{rel}", timeout=120, stream=True) as r:
                        r.raise_for_status()
                        with open(dst + ".part", "wb") as f:
                            for c in r.iter_content(1 << 16):
                                f.write(c)
                    os.replace(dst + ".part", dst)
            so = ort.SessionOptions()
            so.intra_op_num_threads = 2
            so.inter_op_num_threads = 1
            so.enable_cpu_mem_arena = False   # V8: the ORT arena kept ~250 MB resident until release()
            so.enable_mem_pattern = False
            _S["vis"] = ort.InferenceSession(os.path.join(_DIR, "vision_model.onnx"), so,
                                             providers=["CPUExecutionProvider"])
            _S["txt"] = ort.InferenceSession(os.path.join(_DIR, "text_model_quantized.onnx"), so,
                                             providers=["CPUExecutionProvider"])
            tok = Tokenizer.from_file(os.path.join(_DIR, "tokenizer.json"))
            tok.enable_truncation(77)
            tok.enable_padding(length=77, pad_id=0)  # pad with 0: EOT padding corrupts the pooled embedding
            _S["tok"] = tok
            _S["ok"] = True
        except Exception as e:
            print(f"[CLIP] unavailable ({e}); callers use their non-CLIP path.")
            _S["ok"] = False
    return _S["ok"]


def _img_tensor(img_bytes: bytes) -> np.ndarray:
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w, h = im.size
    s = 256 / min(w, h)
    im = im.resize((max(256, round(w * s)), max(256, round(h * s))), Image.BICUBIC)
    w, h = im.size
    l, t = (w - 256) // 2, (h - 256) // 2
    im = im.crop((l, t, l + 256, t + 256))
    a = np.asarray(im, dtype=np.float32) / 255.0      # MobileCLIP: rescale only, no mean/std
    return a.transpose(2, 0, 1)


def _norm(x: np.ndarray) -> np.ndarray:
    return x / (np.linalg.norm(x, axis=-1, keepdims=True) + 1e-9)


def embed_images(images: list[bytes], batch: int = 8) -> np.ndarray | None:
    if not images or not _ensure():
        return None
    out = []
    for i in range(0, len(images), batch):
        arr = np.stack([_img_tensor(b) for b in images[i:i + batch]])
        out.append(_S["vis"].run(None, {"pixel_values": arr})[0])
    return _norm(np.concatenate(out))


def embed_texts(texts: list[str]) -> np.ndarray | None:
    if not texts or not _ensure():
        return None
    missing = [t for t in dict.fromkeys(texts) if t not in _TXT_VEC]
    if missing:
        enc = _S["tok"].encode_batch([f"a photo of {t}" for t in missing])
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        vecs = _norm(_S["txt"].run(None, {"input_ids": ids})[0])
        if len(_TXT_VEC) > 256:
            _TXT_VEC.clear()
        for t, v in zip(missing, vecs):
            _TXT_VEC[t] = v
    return np.stack([_TXT_VEC[t] for t in texts])


def similarity(images: list[bytes], texts: list[str]) -> np.ndarray | None:
    """(n_images, n_texts) cosine similarity, or None if CLIP is unavailable."""
    try:
        iv, tv = embed_images(images), embed_texts(texts)
        if iv is None or tv is None:
            return None
        return iv @ tv.T
    except Exception as e:
        print(f"[CLIP] similarity failed: {e}")
        return None


def release() -> None:
    """Free the ONNX sessions (~250 MB) once B-roll selection is done."""
    with _LOCK:
        _S.clear()
        _TXT_VEC.clear()
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass
