import os
import base64
import threading
import time
import wave
import urllib.parse
import requests
from pipeline.config import (
    GEMINI_API_KEYS, GEMINI_FLASH, GEMINI_FLASH_BACKUP, GEMINI_PRO, GEMINI_TTS_MODEL, GEMINI_API_BASE
)

import re as _re


_EXHAUSTED_MODELS: set = set()


def _reply_text(js: dict) -> str:
    """Join all non-thought text parts (thinking models may put a thought part first)."""
    try:
        parts = js["candidates"][0]["content"].get("parts", [])
    except (KeyError, IndexError, TypeError):
        return ""
    return "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()

def _clean_json_output(raw: str) -> str:
    """Strip markdown fences and sanitize control chars from Gemini JSON output."""
    t = raw.strip()
    # Remove code fences anywhere in the string (handles multiline responses)
    t = _re.sub(r'^```(?:json)?\s*\n?', '', t, flags=_re.MULTILINE)
    t = _re.sub(r'\n?```\s*$', '', t, flags=_re.MULTILINE)
    t = t.strip()
    # Extract outermost JSON object or array (handles preamble/postamble text)
    obj = t.find('{'); arr = t.find('[')
    if obj >= 0 and (arr < 0 or obj < arr):
        end = t.rfind('}')
        if end >= 0:
            t = t[obj:end + 1]
    elif arr >= 0:
        end = t.rfind(']')
        if end >= 0:
            t = t[arr:end + 1]
    return t

def _robust_json_loads(text: str):
    """Parse JSON with three fallback passes (strict=False, raw_decode, control-char escape)."""
    import json as _json
    cleaned = _clean_json_output(text)
    # Pass 1: strict=False allows 0x00-0x1f control chars in string values
    try:
        return _json.loads(cleaned, strict=False)
    except _json.JSONDecodeError:
        pass
    # Pass 1b: raw_decode tolerates trailing prose / duplicated JSON objects ("Extra data: line X")
    try:
        decoder = _json.JSONDecoder(strict=False)
        for start_idx, ch in enumerate(cleaned):
            if ch in "{[":
                obj, _ = decoder.raw_decode(cleaned[start_idx:])
                return obj
    except Exception:
        pass
    # Pass 2: escape any remaining bare control chars inside string values
    fixed = []
    in_str = False
    esc = False
    for ch in cleaned:
        if esc:
            fixed.append(ch); esc = False
        elif ch == '\\':
            fixed.append(ch); esc = True
        elif ch == '"':
            in_str = not in_str; fixed.append(ch)
        elif in_str and ord(ch) < 0x20:
            fixed.append('\\u{:04x}'.format(ord(ch)))
        else:
            fixed.append(ch)
    return _json.loads(''.join(fixed))

class TTSError(Exception):
    pass


STATE_FILE = os.environ.get("GEMINI_STATE_FILE", "gemini_state.json")  # V6: fleet-wide shared cooldown state
_MODEL_OVERLOAD: dict = {}  # V9.19 model -> epoch until which it is skipped (persistent 5xx = Google-side overload)

def _get_next_daily_reset_time() -> float:
    """Calculate the epoch timestamp for the next Google Gemini daily quota reset.

    Google's daily free-tier quota resets at Midnight Pacific Time.
    Pacific Time is UTC-8 (or UTC-7 during DST). We use a conservative
    08:00 UTC (12:00 AM PST) as the daily boundary.
    """
    import datetime
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    target = now_utc.replace(hour=8, minute=0, second=0, microsecond=0)
    if now_utc >= target:
        target += datetime.timedelta(days=1)
    return target.timestamp()


class _KeyPool:
    """Smart Gemini API key pool with per-(model, key) cooldowns and persisted state."""

    def __init__(self, keys: list[str]):
        if not keys:
            raise RuntimeError(
                "No Gemini API keys configured. Set GEMINI_API_KEY or GEMINI_API_KEYS."
            )
        self._keys = keys
        self._cooldowns = [0.0] * len(keys)
        self._failures = [0] * len(keys)
        self._statuses = ["active"] * len(keys)  # "active", "daily_exhausted", "disabled"
        self._model_cooldowns: dict[tuple[str, int], float] = {}
        self._idx = 0
        self._lock = threading.RLock()
        self._load_state()

    def _load_state(self):
        import json
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r") as f:
                    state = json.load(f)
                now = time.time()
                for idx_str, info in state.items():
                    if idx_str == "_model_overload" and isinstance(info, dict):
                        for mk, cd in info.items():
                            try:
                                if float(cd) > now:
                                    _MODEL_OVERLOAD[mk] = float(cd)
                            except (TypeError, ValueError):
                                pass
                        continue
                    if idx_str == "_model_cooldowns" and isinstance(info, dict):
                        for mk, cd in info.items():
                            if "||" in mk:
                                m_name, k_str = mk.rsplit("||", 1)
                                if k_str.isdigit() and float(cd) > now:
                                    k_i = int(k_str)
                                    if 0 <= k_i < len(self._keys):
                                        self._model_cooldowns[(m_name, k_i)] = float(cd)
                        continue
                    if not str(idx_str).isdigit():
                        continue
                    idx = int(idx_str)
                    if 0 <= idx < len(self._keys):
                        status = info.get("status", "active")
                        cd_until = float(info.get("cooldown_until", 0.0))

                        # Auto-recover daily_exhausted keys on new runs so stale locks never block execution
                        if status == "daily_exhausted":
                            status = "active"
                            cd_until = 0.0

                        # V9.19: a "disabled" key whose block expired is re-tried (blocks are 24 h, never permanent)
                        if status == "disabled" and cd_until <= now:
                            status = "active"
                        self._statuses[idx] = status
                        self._failures[idx] = info.get("failures", 0) if status == "disabled" else 0

                        if cd_until > now and status == "disabled":
                            self._cooldowns[idx] = cd_until
                        else:
                            self._cooldowns[idx] = 0.0
            except Exception as e:
                print(f"Warning: Failed to load key pool state: {e}")

    def _save_state(self):
        with self._lock:
            import json
            now = time.time()
            state: dict = {}
            for idx in range(len(self._keys)):
                state[str(idx)] = {
                    "cooldown_until": self._cooldowns[idx],
                    "failures": self._failures[idx],
                    "status": self._statuses[idx]
                }
            active_mc = {
                f"{m}||{i}": cd
                for (m, i), cd in self._model_cooldowns.items()
                if cd > now
            }
            if active_mc:
                state["_model_cooldowns"] = active_mc
            active_ol = {m: cd for m, cd in _MODEL_OVERLOAD.items() if cd > now}
            if active_ol:
                state["_model_overload"] = active_ol
            try:
                import tempfile as _tf
                state_dir = os.path.dirname(os.path.abspath(STATE_FILE)) or "."
                with _tf.NamedTemporaryFile("w", dir=state_dir, prefix=".gstate_", suffix=".tmp", delete=False) as tf:
                    json.dump(state, tf, indent=2)
                    tmp_path = tf.name
                os.replace(tmp_path, STATE_FILE)
            except Exception as e:
                print(f"Warning: Failed to save key pool state: {e}")

    def get_available_key(self, model: str = "", quick: bool = False) -> str | None:
        wait_sleep = 0.0
        chosen = None
        with self._lock:
            now = time.time()
            _base = model[len("grounding:"):] if model.startswith("grounding:") else ""
            for i in range(len(self._keys)):
                candidate_idx = (self._idx + i) % len(self._keys)
                if (
                    self._statuses[candidate_idx] != "disabled"
                    and now >= self._cooldowns[candidate_idx]
                    and (not model or (
                        now >= self._model_cooldowns.get((model, candidate_idx), 0.0)
                        and (not _base or now >= self._model_cooldowns.get((_base, candidate_idx), 0.0))
                    ))
                ):
                    # V10.25: advance _idx immediately so parallel workers fan out across distinct keys
                    self._idx = (candidate_idx + 1) % len(self._keys)
                    return self._keys[candidate_idx]

            # All eligible keys are on cooldown; wait once only for transient RPM cooldowns (never daily/404s)
            best_idx = None
            best_cd = float("inf")
            for i in range(len(self._keys)):
                candidate_idx = (self._idx + i) % len(self._keys)
                if self._statuses[candidate_idx] == "disabled":
                    continue
                if model and (
                    now < self._model_cooldowns.get((model, candidate_idx), 0.0)
                    or (_base and now < self._model_cooldowns.get((_base, candidate_idx), 0.0))
                ):
                    continue
                if self._statuses[candidate_idx] == "daily_exhausted" and now < self._cooldowns[candidate_idx]:
                    continue
                if self._cooldowns[candidate_idx] < best_cd:
                    best_cd = self._cooldowns[candidate_idx]
                    best_idx = candidate_idx

            if best_idx is None:
                return None

            wait_s = max(0.0, best_cd - now)
            if quick and wait_s > 2.0:
                return None
            wait_sleep = min(wait_s, 10.0) if wait_s > 0.0 else 0.0
            self._cooldowns[best_idx] = 0.0
            self._idx = (best_idx + 1) % len(self._keys)
            chosen = self._keys[best_idx]
        if wait_sleep > 0.0:
            time.sleep(wait_sleep)
        return chosen

    def has_model_capacity(self, model: str = "") -> bool:
        """Pure non-mutating check whether at least one key is unblocked for `model` (checks base model too)."""
        with self._lock:
            now = time.time()
            _base = model[len("grounding:"):] if model.startswith("grounding:") else ""
            for i in range(len(self._keys)):
                if self._statuses[i] == "disabled":
                    continue
                if model and now < self._model_cooldowns.get((model, i), 0.0):
                    continue
                if _base and now < self._model_cooldowns.get((_base, i), 0.0):
                    continue
                if self._statuses[i] == "daily_exhausted" and now < self._cooldowns[i]:
                    continue
                return True
            return False

    def mark_model_unavailable(self, key: str, model: str, seconds: float = 3600.0):
        with self._lock:
            if key not in self._keys or not model:
                return
            idx = self._keys.index(key)
            self._model_cooldowns[(model, idx)] = time.time() + seconds
            self._idx = (idx + 1) % len(self._keys)
            self._save_state()

    def mark_failed(
        self,
        key: str,
        status_code: int = 429,
        transient: bool = True,
        model: str = "",
        per_model_daily: bool = False,
    ):
        with self._lock:
            if key not in self._keys:
                return
            idx = self._keys.index(key)

            now = time.time()
            if status_code in (400, 403):
                self._failures[idx] = max(4, self._failures[idx] + 1)
                self._statuses[idx] = "disabled"
                cooldown_duration = float(os.environ.get("GEMINI_KEY_BLOCK_S", "86400"))  # V9.19: 24 h, re-tried after
                self._cooldowns[idx] = now + cooldown_duration
            elif per_model_daily and model:
                reset_time = _get_next_daily_reset_time()
                self._model_cooldowns[(model, idx)] = reset_time
                self._statuses[idx] = "active"
                cooldown_duration = max(60.0, reset_time - now)
            elif not transient:
                self._failures[idx] += 1
                self._statuses[idx] = "daily_exhausted"
                reset_time = _get_next_daily_reset_time()
                cooldown_duration = max(60.0, reset_time - now)
                self._cooldowns[idx] = reset_time
            else:
                self._failures[idx] += 1
                self._statuses[idx] = "active"
                cooldown_duration = 15.0 if status_code == 429 else 5.0
                self._cooldowns[idx] = now + cooldown_duration

            slot = idx + 1
            label = f"per_model:{model}" if (per_model_daily and model) else self._statuses[idx]
            print(f"[KeyPool] Key slot {slot}/{len(self._keys)} marked cooldown (status {status_code}, status_label={label}, wait={cooldown_duration:.0f}s)")
            self._idx = (idx + 1) % len(self._keys)
            self._save_state()

    def mark_success(self, key: str):
        with self._lock:
            if key not in self._keys:
                return
            idx = self._keys.index(key)
            # Success should clear failures only if the key is not permanently disabled
            if self._statuses[idx] != "disabled":
                self._statuses[idx] = "active"
                if self._failures[idx] != 0:
                    self._failures[idx] = 0
                    self._save_state()

    def __len__(self) -> int:
        return len(self._keys)


# One shared pool for all GeminiClient instances that don't pin a key
_shared_pool = _KeyPool(GEMINI_API_KEYS)


def _is_daily_quota_exhausted(resp: requests.Response) -> bool:
    """Detect daily (RPD) quota exhaustion vs transient RPM/TPM limits.

    The Gemini API returns a structured quotaId in the details array:
      - 'GenerateRequestsPerDayPerProjectPerModel' → daily RPD limit
      - 'GenerateRequestsPerMinutePerProjectPerModel' → per-minute RPM limit
    We MUST check quotaId first. Only treat as daily if:
      1) quotaId explicitly contains 'PerDay', OR
      2) details mention 'free_tier_requests' or 'perday' (legacy format)
    If 'perminute' or 'persecond' appears ANYWHERE, it is NOT daily.
    """
    import json as _json
    try:
        data = resp.json()
        error_data = data.get("error", {})
        details = error_data.get("details", [])
        details_str = _json.dumps(details).lower()
        # 1. Check structured quotaId / metadata / details for daily limit first
        for detail in details:
            for violation in detail.get("violations", []):
                quota_id = violation.get("quotaId", "").lower()
                if "perday" in quota_id:
                    return True
            quota_limit = detail.get("metadata", {}).get("quota_limit", "").lower()
            if "perday" in quota_limit:
                return True

        # 2. Explicit per-minute/per-second -> NOT daily (checked BEFORE the legacy 'free_tier_requests'
        #    test: RPM violations carry that metric name too and were locking keys for ~13 h)
        if "perminute" in details_str or "persecond" in details_str:
            return False
        if "perday" in details_str:
            return True
        _msg = str(error_data.get("message", "")).lower()
        if "per day" in _msg or "daily" in _msg:  # TTS: "limit: 10 requests per day", quotaIds=[]
            return True
        if "per minute" in _msg or "retry in" in _msg:
            return False
        if "free_tier_requests" in details_str:
            return True
        # Empty quotaIds on per-model 0-quota projects ("exceeded your current quota, check your plan and billing details")
        if "exceeded your current quota" in _msg and "billing details" in _msg:
            return True

        # 3. If retryDelay is provided without perday, it is a transient rate limit
        if "retrydelay" in details_str or "please retry in" in error_data.get("message", "").lower():
            return False

    except Exception:
        pass

    # Fallback: raw text scan (only if no structured data parsed)
    try:
        text_lower = resp.text.lower()
        # If per-minute appears, not daily
        if "perminute" in text_lower or "per_minute" in text_lower:
            return False
        if "free_tier_requests" in text_lower or "perday" in text_lower:
            return True
        # Only match "daily" if explicitly said (NOT "quota exceeded" which is generic!)
        if ("daily limit" in text_lower or "queries per day" in text_lower):
            return True
    except Exception:
        pass
    return False

_is_daily_exhaustion = _is_daily_quota_exhausted

def _extract_model_name(url_template: str) -> str:
    m = _re.search(r"/models/([^:/?#]+)", url_template)
    return m.group(1) if m else ""


# V9.19 model rotation: ONE best-first quality ladder for every call site (full flash models before lite ones).
def _discover_models(base: list[str]) -> list[str]:
    """V10.12 self-healing model list (the pipeline must survive a year of Google renaming/retiring models).
    Once a day (cache shared by the fleet) list the models this key can call: NEW gemini-X(.Y)-flash[-lite] models
    join the ladder (full before lite, newest first); listed-ladder models keep their order; ladder models the API
    no longer lists are DEMOTED to the end (not removed: listings can differ per key, and 404s already block a
    dead (key, model) pair). Any failure -> the static ladder, unchanged."""
    if os.environ.get("GEMINI_DISCOVER", "1") != "1" or not base:
        return base
    import json as _j
    import re as _re
    cache = os.path.join(os.path.dirname(os.path.abspath(os.environ.get("GEMINI_STATE_FILE", "gemini_state.json"))),
                         "gemini_models.json")
    found = None
    try:
        c = _j.load(open(cache))
        if time.time() - float(c.get("t", 0)) < (86400 if c.get("models") else 3600):
            found = c.get("models") or []
    except Exception:
        pass
    if found is None:
        found = []
        try:
            import requests as _rq
            tok = ""
            for _ in range(5):
                prm = {"key": (GEMINI_API_KEYS or [""])[0], "pageSize": 1000}
                if tok:
                    prm["pageToken"] = tok
                r = _rq.get(f"{GEMINI_API_BASE}/models", params=prm, timeout=10)
                if r.status_code != 200:
                    break
                js = r.json()
                found += [str(m.get("name", "")).replace("models/", "") for m in js.get("models") or []
                          if "generateContent" in (m.get("supportedGenerationMethods") or [])]
                tok = js.get("nextPageToken") or ""
                if not tok:
                    break
        except Exception:
            found = []
        try:
            with open(cache + ".tmp", "w") as f:
                _j.dump({"t": time.time(), "models": found}, f)
            os.replace(cache + ".tmp", cache)
        except Exception:
            pass
    if not found:
        return base
    _HANGING_MODELS = {
        "gemini-3.5-flash", "gemini-3.5-flash-lite",
        "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.8-flash",
    }
    if os.environ.get("GEMINI_ALLOW_UNVERIFIED_VERSIONS") != "1":
        found = [n for n in found if n not in _HANGING_MODELS]
    pat = _re.compile(r"^gemini-(\d+(?:\.\d+)?)-flash(-lite)?(-latest|-preview|-preview-\d\d-\d{4}|-\d{3})?$")
    avail = set(found)

    def _ver(n):
        m = pat.match(n)
        return float(m.group(1)) if m else 0.0
    new = sorted([n for n in avail if pat.match(n) and n not in base], key=lambda n: (-_ver(n), n))
    alias_ok = lambda m: m in avail or m.endswith("-latest")  # aliases may not be listed
    kept = [m for m in base if alias_ok(m)]
    gone = [m for m in base if not alias_ok(m)]
    full_new, lite_new = [n for n in new if "lite" not in n], [n for n in new if "lite" in n]
    i = next((k for k, m in enumerate(kept) if "lite" in m), len(kept))
    lad = kept[:i] + full_new + kept[i:] + lite_new + gone
    if new or gone:
        print(f"[GeminiClient] model discovery: +{new or '-'}; not listed (moved last): {gone or '-'}")
    return lad


MODEL_LADDER = [m.strip() for m in os.environ.get(
    "GEMINI_MODEL_LADDER",
    "gemini-3-flash-preview,gemini-2.5-flash,gemini-3.1-flash-lite-preview,gemini-3.1-flash-lite,"
    "gemini-flash-latest,gemini-2.5-flash-lite,gemini-flash-lite-latest",
).split(",") if m.strip()]
MODEL_LADDER = _discover_models(MODEL_LADDER)
FULL_MODELS = [m for m in MODEL_LADDER if "lite" not in m]
OVERLOAD_COOLDOWN_S = float(os.environ.get("GEMINI_OVERLOAD_COOLDOWN_S", "600"))


def model_health(model: str) -> int:
    """0 = usable now, 1 = overloaded recently, 2 = no key has quota/access for it."""
    now = time.time()
    if _MODEL_OVERLOAD.get(model, 0) > now:
        return 1
    try:
        n = len(_shared_pool._keys)
        blocked = sum(1 for i in range(n) if _shared_pool._statuses[i] == "disabled"
                      or now < _shared_pool._model_cooldowns.get((model, i), 0.0))
        return 2 if n and blocked >= n else 0
    except Exception:
        return 0


def rotate_models(preferred: list[str] | None = None) -> list[str]:
    """preferred (deduped) + the ladder, healthy models first, each group kept in quality order."""
    seq = list(dict.fromkeys([m for m in (preferred or []) if m] + MODEL_LADDER))
    return sorted(seq, key=lambda m: model_health(m))  # stable: quality order within each health group


# V7.2: free-tier quota is per (project, MODEL) per day ("GenerateRequestsPerDayPerProjectPerModel"),
# so every working flash model is extra daily capacity. Ordered best-first; overridable by env.
VISION_MODELS = [m.strip() for m in os.environ.get("GEMINI_VISION_MODELS", ",".join(MODEL_LADDER)).split(",")
                 if m.strip()]


def _post_with_rotation(
    url_template: str, payload: dict, timeout: int = 120, quick: bool = False
) -> requests.Response:
    """
    POST using the shared key pool with per-(model, key) exhaustion tracking.
    """
    model_name = _extract_model_name(url_template)
    is_grounded = bool(isinstance(payload, dict) and payload.get("tools"))
    pool_model = f"grounding:{model_name}" if (is_grounded and model_name) else model_name
    if model_name and _MODEL_OVERLOAD.get(model_name, 0) > time.time():
        raise RuntimeError(f"Server overload cooling on model {model_name} (skipping, rotating to next model)")
    max_attempts = len(_shared_pool)
    server_error_count = 0
    notfound_count = 0
    net_timeout_count = 0
    has_media = isinstance(payload, dict) and any(
        isinstance(p, dict) and ("inlineData" in p or "fileData" in p)
        for c in (payload.get("contents") or []) if isinstance(c, dict)
        for p in (c.get("parts") or [])
    )
    if isinstance(timeout, tuple):
        req_timeout = timeout
    else:
        _r_cap = int(os.environ.get("GEMINI_READ_TIMEOUT_S", "90" if has_media else "45"))
        req_timeout = (12, min(int(timeout), _r_cap))
    for attempt in range(max_attempts):
        key = _shared_pool.get_available_key(pool_model, quick=quick)
        if not key:
            all_disabled = all(s == "disabled" for s in _shared_pool._statuses)
            if all_disabled:
                raise RuntimeError(
                    "Gemini: all keys permanently disabled (HTTP 403/invalid credentials). "
                    "Pipeline cannot proceed."
                )
            raise RuntimeError(f"Gemini: all keys exhausted for model {pool_model or 'unknown'}.")

        url = url_template.format(key=key)
        slot = _shared_pool._keys.index(key) + 1

        same_key_attempts = 1 if quick else 2
        for k_attempt in range(same_key_attempts):
            try:
                resp = requests.post(
                    url, json=payload, timeout=req_timeout,
                    headers={"Content-Type": "application/json"},
                )
                if resp.status_code == 200:
                    _shared_pool.mark_success(key)
                    return resp

                if resp.status_code == 429:
                    _is_per_model = False
                    try:
                        _err = resp.json().get("error", {})
                        _details = _err.get("details", [])
                        _quota_ids = [
                            v.get("quotaId", "?")
                            for d in _details
                            for v in d.get("violations", [])
                        ]
                        print(f"[GeminiClient] 429 on slot {slot}: quotaIds={_quota_ids}, msg={_err.get('message', '?')[:80]}")
                        if any("permodel" in str(q).lower() for q in _quota_ids):
                            _is_per_model = True
                    except Exception:
                        print(f"[GeminiClient] 429 on slot {slot}: raw={resp.text[:200]}")

                    is_daily = _is_daily_exhaustion(resp)
                    # Isolate 429s to pool_model (`grounding:<m>` when google_search tools attached) so grounding
                    # 0-quota never poisons base `<m>` for normal requests or triggers false pool lockouts.
                    _target_model = pool_model or model_name
                    per_model_daily = bool(is_daily and _target_model)
                    transient_fail = True if (_is_per_model and not is_daily) else (not is_daily)
                    print(f"[GeminiClient] 429 on slot {slot} for {_target_model or 'model'} (daily_exhausted={is_daily}, per_model={_is_per_model}). Rotating key...")
                    _shared_pool.mark_failed(
                        key, 429, transient=transient_fail,
                        model=_target_model, per_model_daily=per_model_daily,
                    )
                    break

                elif resp.status_code in (500, 502, 503, 504):
                    server_error_count += 1
                    err_hint = resp.text[:120].replace('\n', ' ')
                    if server_error_count >= 2:
                        print(f"[GeminiClient] Server error {resp.status_code} repeated ({err_hint}). Fast-failing over to next model...")
                        _shared_pool.mark_failed(key, resp.status_code, transient=True, model=model_name)
                        if model_name:  # Google-side overload: skip this model for a while across ALL calls
                            _MODEL_OVERLOAD[model_name] = time.time() + OVERLOAD_COOLDOWN_S
                            _shared_pool._save_state()
                        raise RuntimeError(f"Server {resp.status_code} persistent on model ({err_hint})")
                    if k_attempt < same_key_attempts - 1:
                        wait_s = (k_attempt + 1) * 2
                        print(f"[GeminiClient] {resp.status_code} server error on key slot {slot} (attempt {k_attempt+1}/{same_key_attempts}): {err_hint}. Waiting {wait_s}s...")
                        time.sleep(wait_s)
                        continue
                    else:
                        print(f"[GeminiClient] {resp.status_code} persisted on key slot {slot}. Rotating…")
                        _shared_pool.mark_failed(key, resp.status_code, transient=True, model=model_name)
                        break

                elif resp.status_code in (400, 403):
                    err_msg = ""
                    try:
                        err_msg = resp.json().get("error", {}).get("message", "")
                    except Exception:
                        err_msg = resp.text

                    # V9.19: "Request contains an invalid argument" (a bad PAYLOAD) used to match "valid" and
                    # disable healthy keys for 10 years, one by one. Only real key-level errors block a key (24 h).
                    _lm = err_msg.lower()
                    key_bad = ("api key not valid" in _lm or "api_key_invalid" in _lm or "api key expired" in _lm
                               or "has been suspended" in _lm or "leaked" in _lm or "consumer" in _lm and "suspended" in _lm)
                    model_bad = resp.status_code == 403 and model_name and any(
                        w in _lm for w in ("model", "not supported", "not available", "not have access"))
                    if key_bad or (resp.status_code == 403 and not model_bad):
                        print(f"[GeminiClient] Key-level error {resp.status_code} on key slot {slot}: {err_msg[:160]}. "
                              f"Blocking this key for 24 h…")
                        _shared_pool.mark_failed(key, resp.status_code, transient=False)
                        _shared_pool._idx = (_shared_pool._keys.index(key) + 1) % len(_shared_pool._keys)
                        break
                    if model_bad:
                        print(f"[GeminiClient] Model {model_name} not available on key slot {slot} (403): {err_msg[:120]}")
                        _shared_pool.mark_model_unavailable(key, model_name, 86400.0)
                        _shared_pool._idx = (_shared_pool._keys.index(key) + 1) % len(_shared_pool._keys)
                        break
                    print(f"[GeminiClient] HTTP {resp.status_code} request error (key kept healthy): {err_msg[:200]}")
                    # NOT a RequestException: a bad payload must fail fast, not be retried on every key
                    raise RuntimeError(f"Gemini HTTP {resp.status_code} request error: {err_msg[:200]}")
                elif resp.status_code == 404:
                    notfound_count += 1
                    print(f"[GeminiClient] Model not enabled on key slot {slot} (404). Rotating key without sleep...")
                    if model_name:  # V9.45: not enabled on this key's project - that does not change within a day
                        _shared_pool.mark_model_unavailable(key, model_name, 86400.0)
                    _shared_pool._idx = (_shared_pool._keys.index(key) + 1) % len(_shared_pool._keys)
                    # V9.45: try EVERY key (a 404 is instant). gemini-2.5-flash answers on some keys only; giving up
                    # after 3 404s skipped the keys that work while every other model was 503/429.
                    if notfound_count >= len(_shared_pool._keys):
                        raise RuntimeError(f"Model returned 404 across {notfound_count} key slots; failing over to next model")
                    break
                else:
                    resp.raise_for_status()

            except requests.exceptions.RequestException as exc:
                if isinstance(exc, requests.exceptions.Timeout):
                    net_timeout_count += 1
                    _shared_pool.mark_failed(key, 0, transient=True, model=model_name)
                    if net_timeout_count >= 2:
                        print(f"[GeminiClient] Timeout repeated on {model_name or 'model'} ({net_timeout_count} key slots). Fast-failing over to next model...")
                        if model_name:
                            _MODEL_OVERLOAD[model_name] = time.time() + OVERLOAD_COOLDOWN_S
                            _shared_pool._save_state()
                        raise RuntimeError(f"Model {model_name} read-timeout across {net_timeout_count} key slots; failing over")
                    print(f"[GeminiClient] Timeout on key slot {slot} ({model_name or 'model'}: {exc}). Rotating key without same-key retry...")
                    break
                if k_attempt < same_key_attempts - 1:
                    wait_s = 1.0 if quick else (k_attempt + 1) * 2
                    print(f"[GeminiClient] Network error on key slot {slot} (attempt {k_attempt+1}/{same_key_attempts}): {exc}. Waiting {wait_s}s...")
                    time.sleep(wait_s)
                    continue
                else:
                    print(f"[GeminiClient] Network error persisted on key slot {slot}. Rotating…")
                    _shared_pool.mark_failed(key, 0, transient=True, model=model_name)
                    break

    raise RuntimeError(f"Gemini: all keys exhausted for model {pool_model or 'unknown'}.")


class GeminiClient:
    """
    Thin wrapper around Gemini REST API.
    Pass api_key to pin a specific key (used by Judge).
    Omit api_key to use the shared rotating pool.
    """

    def __init__(self, api_key: str | None = None):
        self._pinned = api_key

    def _post(self, url_tmpl: str, payload: dict, timeout: int = 120, quick: bool = False) -> requests.Response:
        if self._pinned:
            url = url_tmpl.format(key=self._pinned)
            for attempt in range(5):
                try:
                    resp = requests.post(
                        url, json=payload, timeout=timeout,
                        headers={"Content-Type": "application/json"},
                    )
                    if resp.status_code == 429:
                        if _is_daily_quota_exhausted(resp):
                            print("[GeminiClient][pinned] Pinned key daily quota exhausted! Falling back to shared pool.")
                            break
                        wait = (attempt + 1) * 10
                        print(f"[GeminiClient][pinned] 429. Waiting {wait}s…")
                        time.sleep(wait)
                        continue
                    if resp.status_code in (500, 502, 503, 504):
                        wait = (attempt + 1) * 5
                        print(f"[GeminiClient][pinned] {resp.status_code}. Waiting {wait}s…")
                        time.sleep(wait)
                        continue
                    resp.raise_for_status()
                    return resp
                except Exception as e:
                    print(f"[GeminiClient][pinned] Attempt {attempt+1} failed: {e}")
                    if attempt == 4:
                        break
            print("[GeminiClient][pinned] Pinned key failed. Falling back to rotating pool.")
        return _post_with_rotation(url_tmpl, payload, timeout, quick)


    # ── Text generation ──────────────────────────────────────────────────────

    def generate_text(
        self,
        prompt: str,
        use_grounding: bool = False,
        temperature: float = 0.8,
        max_tokens: int = 8192,
        model: str = None
    ) -> str:
        # Prioritize empirically proven active free-tier models; grounding requires gemini-2.5-flash.
        model_name = "gemini-2.5-flash" if use_grounding else (model or GEMINI_FLASH)
        gen_config: dict = {
            "temperature": temperature,
            "maxOutputTokens": max(int(max_tokens), 1024),  # thinking models return empty below this
        }
        if not use_grounding:
            gen_config["responseMimeType"] = "application/json"
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_config,
        }
        if use_grounding:
            payload["tools"] = [{"google_search": {}}]
            # Cap grounded cascade at top 2 healthy models so exhausted grounding falls back fast without 70x 429s.
            models_to_try = [m for m in rotate_models(["gemini-2.5-flash", GEMINI_FLASH]) if m in FULL_MODELS][:2]
        else:
            models_to_try = rotate_models([model_name])  # V9.19: healthy full models before lite ones

        # Deduplicate preserving order
        models_to_try = list(dict.fromkeys(models_to_try))

        # V7.5.1: a model whose daily quota is gone on every key is skipped for the rest of this process
        # (each doomed attempt used to burn the whole key rotation before the cascade moved on).
        _live = [m for m in models_to_try if m not in _EXHAUSTED_MODELS] or models_to_try
        if use_grounding and not self._pinned:
            _live = [m for m in _live if _shared_pool.has_model_capacity(f"grounding:{m}")]

        def _call_model(url: str, m: str, base_payload: dict) -> str:
            _req_payload = {**base_payload, "generationConfig": dict(base_payload["generationConfig"])}
            if "thinkingConfig" not in _req_payload["generationConfig"]:
                _out_max = int(_req_payload["generationConfig"].get("maxOutputTokens") or 8192)
                if "gemini-3" in m:
                    # Gemini 3 uses thinkingLevel (not thinkingBudget); floor output budget so thinking never truncates JSON.
                    _req_payload["generationConfig"]["maxOutputTokens"] = max(_out_max, 12288)
                    _req_payload["generationConfig"]["thinkingConfig"] = {
                        "thinkingLevel": os.environ.get("GEMINI3_THINKING_LEVEL", "LOW")
                    }
                elif "gemini-2.5" in m:
                    _tb_cap = int(os.environ.get("GEMINI_DEFAULT_THINKING", "1536"))
                    _req_payload["generationConfig"]["thinkingConfig"] = {
                        "thinkingBudget": max(512, min(_tb_cap, _out_max // 2))
                    }
            resp = self._post(url, _req_payload)
            _js = resp.json()
            text = _reply_text(_js)
            try:
                _fin = str((_js.get("candidates") or [{}])[0].get("finishReason") or "")
            except Exception:
                _fin = ""
            if _fin == "MAX_TOKENS" or not text:
                _gc = dict(base_payload["generationConfig"])
                _gc["maxOutputTokens"] = min(65536, max(12288, int(_gc.get("maxOutputTokens") or 8192) * 2))
                _gc["thinkingConfig"] = (
                    {"thinkingLevel": "MINIMAL"} if "gemini-3" in m
                    else {"thinkingBudget": int(os.environ.get("GEMINI_RETRY_THINKING", "2048"))}
                )
                print(f"[GeminiClient] {m} reply cut off ({_fin or 'empty'}); retrying with "
                      f"{_gc['maxOutputTokens']} output tokens, thinking capped")
                try:
                    _js = self._post(url, {**base_payload, "generationConfig": _gc}).json()
                    text = _reply_text(_js) or text
                except Exception as _te:
                    print(f"[GeminiClient] cut-off retry failed: {_te}")
            if not text:
                raise RuntimeError("empty reply (thinking budget consumed output)")
            return _clean_json_output(text)

        for m in _live:
            try:
                url = f"{GEMINI_API_BASE}/models/{m}:generateContent?key={{key}}"
                return _call_model(url, m, payload)
            except Exception as e:
                _err_l = str(e).lower()
                _is_grounding_err = "grounding:" in _err_l
                _model_dead = (
                    _is_grounding_err
                    or "all keys exhausted" in _err_l
                    or "overload cooling" in _err_l
                    or "permanently disabled" in _err_l
                    or "server " in _err_l
                    or "404 across" in _err_l
                    or "read-timeout" in _err_l
                )
                # Strip tools and retry the same model ONLY when the model itself isn't dead/overloaded
                if payload.get("tools") and not _model_dead:
                    print(f"[GeminiClient] Search grounding failed on {m} ({e}). Retrying model without tools...")
                    fallback_payload = {
                        "contents": payload["contents"],
                        "generationConfig": {**payload["generationConfig"], "responseMimeType": "application/json"},
                    }
                    try:
                        return _call_model(url, m, fallback_payload)
                    except Exception as e2:
                        e = e2
                        _is_grounding_err = False
                if "all keys exhausted" in str(e) and not _is_grounding_err:
                    _EXHAUSTED_MODELS.add(m)
                print(f"[GeminiClient] Model {m} failed: {e}. Trying fallback model...")
                continue
        if payload.get("tools"):
            _no_tool = {
                "contents": payload["contents"],
                "generationConfig": {**payload["generationConfig"], "responseMimeType": "application/json"},
            }
            for m in [x for x in rotate_models([GEMINI_FLASH])
                      if x not in _EXHAUSTED_MODELS and (self._pinned or _shared_pool.has_model_capacity(x))]:
                try:
                    url = f"{GEMINI_API_BASE}/models/{m}:generateContent?key={{key}}"
                    return _call_model(url, m, _no_tool)
                except Exception:
                    continue
        raise RuntimeError("All Gemini models exhausted across all key slots.")

    def transcribe_word_timestamps(self, audio_path: str, expected_text: str = "") -> list[dict]:
        """Extract word-level start/end timestamps via Gemini 3/2.5 Flash audio (zero local RAM)."""
        if not os.path.exists(audio_path) or os.path.getsize(audio_path) < 1000:
            return []
        try:
            with open(audio_path, "rb") as af:
                b64_wav = base64.b64encode(af.read()).decode("ascii")
            hint = f"\nExpected spoken transcript:\n{expected_text}" if expected_text else ""
            prompt = (
                "Transcribe ONLY the spoken words in this audio with exact word-level start and end timestamps in seconds.\n"
                "Return ONLY a raw JSON array of objects: [{\"word\": \"...\", \"start\": 0.00, \"end\": 0.28}]."
                + hint
            )
            payload = {
                "contents": [{
                    "parts": [
                        {"inlineData": {"mimeType": "audio/wav", "data": b64_wav}},
                        {"text": prompt},
                    ]
                }],
                "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json", "maxOutputTokens": 8192},
            }
            for model in ["gemini-3.1-flash-lite-preview", "gemini-3.1-flash-lite", "gemini-flash-lite-latest", "gemini-2.5-flash", "gemini-3-flash-preview"]:
                try:
                    url = f"{GEMINI_API_BASE}/models/{model}:generateContent?key={{key}}"
                    resp = self._post(url, payload, timeout=30, quick=True)
                    raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                    parsed = _robust_json_loads(raw)
                    if isinstance(parsed, list) and parsed:
                        clean_words = []
                        for item in parsed:
                            if isinstance(item, dict) and item.get("word") is not None:
                                w_txt = str(item["word"]).strip()
                                st = float(item.get("start", 0.0))
                                en = float(item.get("end", st + 0.15))
                                if w_txt:
                                    clean_words.append({"text": w_txt, "start": max(0.0, st), "end": max(st + 0.05, en)})
                        if clean_words:
                            return clean_words
                except Exception as inner_e:
                    print(f"[GeminiClient] Audio timestamps failed on {model}: {inner_e}")
                    continue
        except Exception as exc:
            print(f"[GeminiClient] Cloud audio alignment unavailable: {exc}")
        return []

    # ── Image generation (Pollinations – no key needed) ──────────────────────

    def generate_image(self, prompt: str, width: int = 1080, height: int = 1920) -> bytes:
        encoded = urllib.parse.quote(prompt)
        for model in ["flux", "flux-realism", "turbo"]:
            try:
                url = (
                    f"https://image.pollinations.ai/prompt/{encoded}"
                    f"?width={width}&height={height}&model={model}&nologo=true"
                )
                r = requests.get(url, timeout=90)
                if r.status_code == 200 and len(r.content) > 5000:
                    return r.content
            except Exception as e:
                print(f"[GeminiClient] Pollinations {model} failed: {e}")
        raise RuntimeError("All Pollinations models failed")

    # ── TTS ──────────────────────────────────────────────────────────────────

    def generate_tts(
        self,
        text: str,
        voice: str = "Aoede",
        vocal_tone: str = None,
        voiceover_plan: str = None,
        prev_text: str = None,
        next_text: str = None,
        segment_num: int = None,
        total_segments: int = None,
        style: str = None,
        max_seconds_override: float = None,
    ) -> tuple[bytes, str]:
        """Returns (audio_bytes, mime_type). Raises TTSError on failure."""
        url = f"{GEMINI_API_BASE}/models/{GEMINI_TTS_MODEL}:generateContent?key={{key}}"
        
        tone_prompts = {
            "dramatic_whisper": (
                "PERSONA: You are a late-night documentary narrator revealing a forbidden secret. "
                "DELIVERY: Speak in a low, intimate, breathy whisper — close to the microphone, as if telling one person something dangerous. "
                "Never raise your voice. Your power comes from restraint. "
                "PACING: Slow. Deliberate. Pause 0.3 seconds before each key word. Let the silence do the work. "
                "KEY TECHNIQUE: Drop your voice even lower at shocking facts. Let the last word of each sentence trail off softly."
            ),
            "suspenseful_mystery": (
                "PERSONA: You are narrating a true-crime podcast — calm but deeply unsettling. "
                "DELIVERY: Start each sentence at a measured, almost casual pace, then tighten as tension builds. "
                "Your voice should feel like a hand slowly gripping the listener's shoulder. "
                "PACING: Vary speed strategically. Slow WAY down before reveals. Speed up slightly during action beats. "
                "KEY TECHNIQUE: Insert a half-beat pause before the most shocking word in each sentence. "
                "Sound like you already know the ending — and it's disturbing."
            ),
            "energetic_storytelling": (
                "PERSONA: You are a viral science YouTuber who is genuinely mind-blown by what they are about to share. "
                "DELIVERY: Speak with infectious excitement and warmth. Your voice should make people stop scrolling. "
                "Natural pitch variation — go up on exciting facts, steady on the explanation. "
                "PACING: Brisk and punchy. Short sentences get punchy delivery. Numbers and stats get emphasis with a slight vocal punch. "
                "KEY TECHNIQUE: End hook sentences with a slightly rising, curious tone — like you're asking 'Can you believe this?' without saying it."
            ),
            "deep_curiosity": (
                "PERSONA: You are a calm, brilliant scientist narrating a nature documentary about something vast and awe-inspiring. "
                "DELIVERY: Rich, warm, measured voice. Like Morgan Freeman narrating the cosmos. "
                "Your tone carries genuine wonder — not hype, but quiet reverence. "
                "PACING: Unhurried. Let ideas breathe. Slight pause between paragraphs, as if the idea is sinking in. "
                "KEY TECHNIQUE: Slightly lower and soften your voice on the most profound statements, as if the weight of the idea slows you down."
            ),
            "bold_authority": (
                "PERSONA: You are a confident business journalist delivering a breaking story. Sharp, direct, no-nonsense. "
                "DELIVERY: Strong, clear, authoritative. Every sentence sounds like a headline. "
                "No wavering, no softness — but not aggressive. More like a TED speaker who knows exactly what they are talking about. "
                "PACING: Crisp and punchy. Each sentence lands firmly. Brief pause between facts to let them register. "
                "KEY TECHNIQUE: Stress the most counterintuitive word in each sentence. Make the listener feel the credibility."
            ),
            "warm_storyteller": (
                "PERSONA: You are a beloved podcast host sharing a fascinating story with a close friend over coffee. "
                "DELIVERY: Warm, conversational, intimate. Like you know the listener personally. "
                "Relaxed but engaged — you care about this story and want them to care too. "
                "PACING: Natural conversational rhythm. Speed up on exciting parts, slow down to emphasize key moments. "
                "KEY TECHNIQUE: Smile slightly while speaking — this shows in the voice. Sound genuinely delighted by the facts you share."
            ),
            "dark_revelation": (
                "PERSONA: You are exposing a disturbing truth that most people do not know. Serious. Urgent. "
                "DELIVERY: Low, controlled, serious tone. Not panic — calculated gravity. "
                "Think of a whistleblower delivering evidence. Every word carries weight. "
                "PACING: Measured and deliberate. No rushed sentences. Each fact is placed carefully. "
                "KEY TECHNIQUE: A slight, controlled increase in intensity as you approach the reveal. Then drop to near-silence for the most shocking line."
            ),
            "playful_wit": (
                "PERSONA: You are a clever, slightly sardonic host of a viral facts channel. Entertaining and surprising. "
                "DELIVERY: Light, bright, with a dry wit. Hint of a smirk. Not silly — clever. "
                "Like a friend who always has a better story than you at dinner. "
                "PACING: Quick and snappy. Short sentences get quick punchy reads. Let ironic words land with a tiny beat of silence after them. "
                "KEY TECHNIQUE: On absurd or ironic facts, let a trace of amused disbelief color your voice — as if even you can't believe this is real."
            ),
        }
        # Validate vocal_tone — if unknown, use dynamic authoritative documentary style
        tone_key = vocal_tone if (vocal_tone and vocal_tone in tone_prompts) else "bold_authority"
        tone_block = tone_prompts[tone_key]
        plan_note = f"Arc note: {voiceover_plan}\n" if voiceover_plan else ""
        beat_note = f"Beat {segment_num} of {total_segments}. " if (segment_num and total_segments) else ""

        # Concise inline direction prevents Gemini 3.8 TTS from inserting theatrical pauses or reading instructions aloud
        short_style = {
            "dramatic_whisper": "low intimate gripping documentary narrator, crisp brisk cadence, minimal pauses",
            "suspenseful_mystery": "tense investigative documentary narrator, crisp forward momentum, no long pauses",
            "energetic_storytelling": "crisp high-energy viral science narrator, punchy brisk delivery",
            "deep_curiosity": "warm authoritative awe-inspiring documentary voice, steady brisk flow",
            "bold_authority": "sharp confident investigative journalist, crisp punchy headlines",
            "warm_storyteller": "warm engaging documentary host, tight conversational pace",
            "dark_revelation": "serious measured urgent investigative narrator, tight controlled cadence",
            "playful_wit": "bright sharp witty narrator, crisp snappy pacing",
        }.get(vocal_tone or "", "crisp authoritative documentary narrator, tight pacing")

        word_count = max(1, len(text.split()))
        is_long_form = bool(total_segments and total_segments >= 10)
        # Generous expressive breathing room while still catching runaway 20s+ TTS hallucinations
        if is_long_form:
            max_expected_s = max(11.0, word_count * 0.62 + 2.8)
        else:
            max_expected_s = min(12.2, max(6.4, word_count * 0.56 + 2.2))

        def _estimate_audio_secs(raw_audio: bytes, mime: str) -> float:
            if raw_audio.startswith(b"RIFF") and len(raw_audio) > 44:
                try:
                    import io as _io
                    with wave.open(_io.BytesIO(raw_audio), "rb") as wf_mem:
                        fr = wf_mem.getframerate() or 24000
                        return wf_mem.getnframes() / float(fr)
                except Exception:
                    pass
            return len(raw_audio) / 48000.0  # 24kHz 16-bit mono PCM

        def _trim_pcm_edges(raw_audio: bytes, mime: str) -> bytes:
            """Trim dead leading/trailing silence (<140 PCM16 amplitude) before pacing check."""
            try:
                import struct
                pcm = raw_audio
                is_wav = raw_audio.startswith(b"RIFF") and len(raw_audio) > 44
                sr = 24000
                if is_wav:
                    import io as _io
                    with wave.open(_io.BytesIO(raw_audio), "rb") as wf_r:
                        if wf_r.getsampwidth() != 2 or wf_r.getnchannels() != 1:
                            return raw_audio
                        sr = wf_r.getframerate() or 24000
                        pcm = wf_r.readframes(wf_r.getnframes())
                if len(pcm) < 4800 or len(pcm) % 2 != 0:
                    return raw_audio
                samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
                n_s = len(samples)
                step = max(1, sr // 100)  # 10ms hops
                first_idx, last_idx = 0, n_s
                for i in range(0, n_s, step):
                    if max(abs(x) for x in samples[i:i + step]) > 140:
                        first_idx = max(0, i - step * 3)
                        break
                for i in range(n_s - step, -1, -step):
                    if max(abs(x) for x in samples[i:i + step]) > 90:
                        last_idx = min(n_s, i + step * 10)
                        break
                if last_idx <= first_idx + sr // 4:
                    return raw_audio
                trimmed = pcm[first_idx * 2:last_idx * 2]
                if not is_wav:
                    return trimmed
                import io as _io
                out_buf = _io.BytesIO()
                with wave.open(out_buf, "wb") as wf_w:
                    wf_w.setnchannels(1)
                    wf_w.setsampwidth(2)
                    wf_w.setframerate(sr)
                    wf_w.writeframes(trimmed)
                return out_buf.getvalue()
            except Exception:
                return raw_audio

        def _build_tts_payload(tts_text: str) -> dict:
            return {
                "contents": [{"role": "user", "parts": [{"text": tts_text}]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}
                    },
                },
            }

        # V6 FIX: Gemini 3.x TTS treats the text field as a VERBATIM transcript. The previous
        # "Read naturally in a <style> voice: <text>" cue was spoken aloud (verified by transcription
        # 2026-11-30: +4.7s of spoken instructions per segment). Delivery direction now travels ONLY
        # through the Interactions API `speech_metadata.style` annotation; the transcript stays clean.
        if max_seconds_override:
            max_expected_s = float(max_seconds_override)
        style_str = (style or short_style).strip()[:160]

        def _build_interactions_payload(model_id: str, tts_text: str) -> dict:
            text_item = {"type": "text", "text": tts_text}
            if style_str:
                text_item["annotations"] = [{"type": "speech_metadata", "style": style_str}]
            return {
                "model": model_id,
                "input": [{"type": "user_input", "content": [text_item]}],
                "response_format": {"type": "audio"},
                "generation_config": {"speech_config": [{"voice": voice}]},
            }

        def _extract_interactions_audio(data: dict) -> tuple[bytes, str]:
            for step in data.get("steps") or []:
                for part in step.get("content") or []:
                    if isinstance(part, dict) and part.get("data") and "audio" in str(part.get("mime_type") or part.get("type") or ""):
                        return base64.b64decode(part["data"]), str(part.get("mime_type") or "audio/wav")
            raise TTSError("Interactions TTS response contained no audio payload")

        # Inline performance tags (<short pause>, <sigh>) only exist on the Interactions schema;
        # strip them for the legacy generateContent fallback so they are never read literally.
        plain_text = _re.sub(r"\s*<[^<>]{1,24}>\s*", " ", text).strip()
        plain_text = _re.sub(r"\s{2,}", " ", plain_text)

        tts_models = []
        for m in [GEMINI_TTS_MODEL, "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]:
            if m and m not in tts_models:
                tts_models.append(m)

        last_exc = None
        for tts_m in tts_models:
            supports_interactions = tts_m.startswith("gemini-3.8")
            routes = (["interactions", "generate"] if supports_interactions else ["generate"])
            for route in routes:
                try:
                    if route == "interactions":
                        # Fragment is never sent on the wire; it only feeds per-model key-pool tracking.
                        url = f"{GEMINI_API_BASE}/interactions?key={{key}}#/models/{tts_m}:"
                        resp = self._post(url, _build_interactions_payload(tts_m, text), quick=True)
                        audio_bytes, mime_type = _extract_interactions_audio(resp.json())
                    else:
                        url = f"{GEMINI_API_BASE}/models/{tts_m}:generateContent?key={{key}}"
                        resp = self._post(url, _build_tts_payload(plain_text), quick=True)
                        data = resp.json()
                        if "promptFeedback" in data and "blockReason" in data["promptFeedback"]:
                            raise TTSError(f"Safety block: {data['promptFeedback']['blockReason']}")
                        inline = data["candidates"][0]["content"]["parts"][0]["inlineData"]
                        audio_bytes = base64.b64decode(inline["data"])
                        mime_type = inline["mimeType"]
                    audio_bytes = _trim_pcm_edges(audio_bytes, mime_type)
                    est_dur = _estimate_audio_secs(audio_bytes, mime_type)
                    if est_dur > max_expected_s:
                        print(f"[TTS] Warning: {tts_m}/{route} returned anomalously long audio ({est_dur:.1f}s > {max_expected_s:.1f}s for {word_count}w). Trying next route...")
                        last_exc = TTSError(f"Anomalous TTS duration {est_dur:.1f}s for {word_count} words")
                        continue
                    return audio_bytes, mime_type
                except Exception as exc:
                    last_exc = exc
                    if "Safety block:" in str(exc):
                        raise exc
                    print(f"[TTS] {tts_m}/{route} failed ({str(exc)[:160]}). Trying next route...")
                    continue

        raise TTSError(f"All Gemini TTS models failed: {last_exc}") from last_exc
