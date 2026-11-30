#!/usr/bin/env python3
"""WARP guard (run by dispatch.sh only while the fleet is idle).

Keeps the YouTube Creative-Commons footage tier alive without human help:
  1. WARP daemon health: reconnect, restart warp-svc if wedged, verify the SOCKS proxy answers.
  2. YouTube canary every CANARY_EVERY_S (cheap metadata fetch of a known CC video). If YouTube shows the
     "confirm you're not a bot" wall, rotate to a brand-new WARP registration (= new exit IP), re-test,
     and clear the pipeline's backoff on success.
  3. Shares state + the per-day rotation cap with pipeline/yt_moments.py (yt_block_state.json), so the
     in-run rotation and this guard never fight or exceed the cap together.
Exit code is always 0 (the dispatcher must never stop because of this); everything is logged.
"""
import json
import os
import subprocess
import sys
import time

FLEET = os.environ.get("FLEET_DIR", "/opt/yt-auto-fleet")
STATE = os.path.join(FLEET, "yt_block_state.json")
LOG = os.path.join(FLEET, "logs", "dispatcher.log")
YTDLP = os.path.join(FLEET, "venv", "bin", "yt-dlp")
PROXY = "socks5://127.0.0.1:40000"
CANARY = os.environ.get("YT_CANARY_URL", "https://www.youtube.com/watch?v=Kt1eRy8x_Us")  # CC-BY experiment video
CANARY_EVERY_S = int(os.environ.get("CANARY_EVERY_S", "21600"))
MAX_ROT = int(os.environ.get("YT_MAX_ROTATIONS", "3"))
W = ["warp-cli", "--accept-tos"]


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(f"[{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] warp_guard: {msg}\n")
    except Exception:
        pass


def run(cmd, t=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=t)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, str(e)


def load():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE)


def proxy_ok():
    rc, out = run(["curl", "-s", "-m", "10", "-o", "/dev/null", "-w", "%{http_code}", "-x",
                   "socks5h://127.0.0.1:40000", "https://www.youtube.com/generate_204"], 20)
    return out.strip().endswith("204")


def ensure_warp():
    if proxy_ok():
        return True
    log("proxy down -> reconnect")
    run(W + ["connect"])
    time.sleep(8)
    if proxy_ok():
        return True
    log("still down -> restart warp-svc")
    run(["sudo", "-n", "systemctl", "restart", "warp-svc"], 90)
    time.sleep(10)
    run(W + ["mode", "proxy"])
    run(W + ["proxy", "port", "40000"])
    run(W + ["connect"])
    for _ in range(10):
        time.sleep(3)
        if proxy_ok():
            log("warp-svc restart recovered the proxy")
            return True
    log("WARP proxy unrecoverable this tick (pipeline falls back to Commons/Archive/stock)")
    return False


def youtube_ok():
    rc, out = run([YTDLP, "--proxy", PROXY, "--skip-download", "--no-warnings", "--print", "%(license)s", CANARY], 150)
    if "not a bot" in out or "Sign in to confirm" in out:
        return False, "bot-check"
    if rc == 0 and "Creative Commons" in out:
        return True, "ok"
    return None, out.strip().splitlines()[-1][:120] if out.strip() else "unknown"  # other error: don't rotate


def rotate(st):
    day = time.strftime("%Y-%m-%d", time.gmtime())
    rot = st.get("rotations") if isinstance(st.get("rotations"), dict) else {}
    if int(rot.get(day, 0)) >= MAX_ROT:
        log(f"rotation cap reached ({MAX_ROT}/day); leaving backoff in place")
        return False
    for args in (["disconnect"], ["registration", "delete"], ["registration", "new"], ["mode", "proxy"],
                 ["proxy", "port", "40000"], ["connect"]):
        run(W + args)
    ok = False
    for _ in range(15):
        time.sleep(3)
        if proxy_ok():
            ok = True
            break
    st["rotations"] = {day: int(rot.get(day, 0)) + 1}
    save(st)
    log(f"rotated WARP identity ({st['rotations'][day]}/{MAX_ROT} today), proxy {'up' if ok else 'DOWN'}")
    return ok


def main():
    if not ensure_warp():
        return
    st = load()
    now = time.time()
    if now - float(st.get("last_canary", 0)) < CANARY_EVERY_S and now >= float(st.get("until", 0)):
        return  # healthy recently and not in backoff: spend no YouTube requests
    ok, why = youtube_ok()
    st = load()
    st["last_canary"] = now
    if ok:
        if st.get("until"):
            log("YouTube reachable again -> clearing backoff")
        st.pop("until", None)
        save(st)
        return
    save(st)
    if ok is None:
        log(f"canary inconclusive ({why}); no rotation")
        return
    log("YouTube bot-check on current exit IP")
    if rotate(st):
        ok2, why2 = youtube_ok()
        st = load()
        if ok2:
            st.pop("until", None)
            st["last_canary"] = time.time()
            save(st)
            log("fresh identity passes YouTube canary")
        else:
            log(f"fresh identity still blocked ({why2}); pipeline keeps backoff")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"guard error: {e}")
    sys.exit(0)
