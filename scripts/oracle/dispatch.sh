#!/usr/bin/env bash
# yt-auto fleet dispatcher (Oracle breeze-bot-server, 1 GB RAM).
#
# Replaces 16 fixed cron slots. On this box one Short takes 1.5-4.5 h, so fixed slots 1.5 h
# apart queued up and `flock -w 3600` silently dropped ~half of them. The dispatcher runs every
# 20 min, does nothing if a render is in progress, otherwise renders the channel that has gone
# longest without an attempt (fair round-robin), capped per channel per UTC day.
#
# Self-maintenance each tick: disk guard, stale output purge, log rotation, status file.
set -uo pipefail
FLEET_DIR="/opt/yt-auto-fleet"
LOCK_FILE="$FLEET_DIR/fleet.lock"
STATE="$FLEET_DIR/dispatch_state.json"
STATUS="$FLEET_DIR/status.json"
LOG="$FLEET_DIR/logs/dispatcher.log"
CHANNELS=(yt-auto yt-auto-ch2 yt-auto-ch3 yt-auto-ch4 yt-auto-ch5)
DAILY_CAP="${DAILY_CAP:-3}"
MAX_RUN="${MAX_RUN:-4h}"
mkdir -p "$FLEET_DIR/logs"
log() { echo "[$(date -u +%FT%TZ)] $*" >> "$LOG"; }

# ── Self-maintenance (cheap, every tick) ─────────────────────────────────────
find "$FLEET_DIR/logs" -name "*.log" -mtime +7 -delete 2>/dev/null
[ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 2000000 ] && tail -n 2000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
free_gb=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
if [ "${free_gb:-99}" -lt 6 ]; then
  log "disk guard: ${free_gb}G free -> purging caches"
  for c in "${CHANNELS[@]}"; do
    find "$FLEET_DIR/$c/output" -type f -mmin +300 -delete 2>/dev/null
    find "$FLEET_DIR/$c" -maxdepth 1 -type d -name "cache_broll*" -exec find {} -type f -mtime +3 -delete \; 2>/dev/null
  done
  rm -rf /home/ubuntu/.cache/pip 2>/dev/null
  sudo -n journalctl --vacuum-size=100M >/dev/null 2>&1
fi

# ── Busy? (never queue, never drop: just try again next tick) ─────────────────
exec 8>"$LOCK_FILE.probe"
if ! flock -n 8; then exit 0; fi
if ! flock -n "$LOCK_FILE" true; then exit 0; fi

# ── Dead-process reaper: fleet is idle, so any leftover render process is an orphan ──
for pid in $(pgrep -u ubuntu -f "ffmpeg|run_generate.py|run_publish.py|yt-dlp" 2>/dev/null); do
  [ "$pid" = "$$" ] && continue
  # only reap processes working inside the fleet dir (never the auto-apply fleet or bots)
  case "$(readlink -f /proc/$pid/cwd 2>/dev/null)" in "$FLEET_DIR"/*) ;; *) continue;; esac
  log "reaping orphan pid=$pid $(ps -o etime=,args= -p "$pid" 2>/dev/null | cut -c1-80)"
  kill "$pid" 2>/dev/null; sleep 1; kill -9 "$pid" 2>/dev/null
done
for c in "${CHANNELS[@]}"; do find "$FLEET_DIR/$c/output" -maxdepth 1 -name "*.part" -mmin +60 -delete 2>/dev/null; done
find /tmp -maxdepth 1 -user ubuntu \( -name "*.mp3" -o -name "*.wav" -o -name "*.mp4" -o -name "tmp*" -o -name "freesound_*" \) -mmin +240 -exec rm -rf {} + 2>/dev/null

# ── Staged code deploys (applied only while the fleet is idle) ──────────────────
for stg in "$FLEET_DIR"/staging/*/; do
  [ -d "$stg" ] || continue
  c=$(basename "$stg")
  if [ -d "$FLEET_DIR/$c" ]; then
    cp -r "$stg"/. "$FLEET_DIR/$c/" && rm -rf "$FLEET_DIR/$c/pipeline/__pycache__" "$stg" && log "applied staged deploy -> $c"
  fi
done

# ── V6 verification gate: first run is a no-upload test; publishing resumes only
#    after a human/agent review creates $FLEET_DIR/.v6_verified ─────────────────
if [ ! -f "$FLEET_DIR/.v6_verified" ]; then
  [ -f "$FLEET_DIR/.v6_test_done" ] && exit 0
  log "V6 verification run (no upload) -> yt-auto"
  touch "$FLEET_DIR/.v6_test_done"
  flock -u 8
  PUBLISH_ENABLED=false DISABLE_YT_UPLOAD=1 timeout --kill-after=2m "$MAX_RUN" "$FLEET_DIR/run_slot.sh" yt-auto short
  log "V6 verification run finished rc=$?"
  exit 0
fi

# ── Pick the channel that has waited longest and is under today's cap ─────────
pick=$(python3 - "$STATE" "$DAILY_CAP" "${CHANNELS[@]}" <<'PY'
import json, sys, time, datetime
path, cap, chans = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
try: st = json.load(open(path))
except Exception: st = {}
today = datetime.datetime.utcnow().strftime("%Y-%m-%d")
best = None
for c in chans:
    s = st.get(c, {})
    runs_today = s.get("runs", {}).get(today, 0)
    if runs_today >= cap: continue
    last = s.get("last_attempt", 0)
    if best is None or last < best[1]: best = (c, last)
print(best[0] if best else "")
PY
)
if [ -z "$pick" ]; then exit 0; fi

python3 - "$STATE" "$pick" <<'PY'
import json, sys, time, datetime
path, c = sys.argv[1], sys.argv[2]
try: st = json.load(open(path))
except Exception: st = {}
today = datetime.datetime.utcnow().strftime("%Y-%m-%d")
s = st.setdefault(c, {}); s["last_attempt"] = time.time()
runs = s.setdefault("runs", {}); runs[today] = runs.get(today, 0) + 1
s["runs"] = {k: v for k, v in runs.items() if k >= (datetime.datetime.utcnow() - datetime.timedelta(days=7)).strftime("%Y-%m-%d")}
json.dump(st, open(path, "w"), indent=1)
PY

flock -u 8
log "dispatch -> $pick"
start=$(date +%s)
timeout --kill-after=2m "$MAX_RUN" "$FLEET_DIR/run_slot.sh" "$pick" short
rc=$?
dur=$(( $(date +%s) - start ))
latest=$(ls -t "$FLEET_DIR/logs/"*"_${pick}_short.log" 2>/dev/null | head -1)
vid=$(grep -m1 -oE "Video ID: [A-Za-z0-9_-]+" "$latest" 2>/dev/null | awk '{print $3}')
log "done $pick rc=$rc dur=${dur}s video=${vid:-none}"

python3 - "$STATUS" "$pick" "$rc" "$dur" "${vid:-}" <<'PY'
import json, sys, time
path, c, rc, dur, vid = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
try: st = json.load(open(path))
except Exception: st = {}
s = st.setdefault(c, {})
s.update({"last_run_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "last_rc": rc, "last_duration_s": dur})
if vid: s["last_video_id"] = vid; s["last_success_utc"] = s["last_run_utc"]
s["consecutive_failures"] = 0 if vid else s.get("consecutive_failures", 0) + 1
json.dump(st, open(path, "w"), indent=1)
PY
