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
MAX_RUN="${MAX_RUN:-450m}"   # backstop only: > GEN 3h + retry 3h + publish 45m, so it never kills an upload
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
    find "$FLEET_DIR/$c/cache_music" -name "ov_*" -mtime +2 -delete 2>/dev/null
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

# ── Keep yt-dlp current (YouTube breaks old versions every few weeks; idle-only, every 3 days) ──
YTDLP_MARK="$FLEET_DIR/.ytdlp_updated"
if [ ! -f "$YTDLP_MARK" ] || [ -n "$(find "$YTDLP_MARK" -mmin +4320 2>/dev/null)" ]; then
  before=$("$FLEET_DIR/venv/bin/yt-dlp" --version 2>/dev/null)
  # --no-deps: never let a yt-dlp bump drag requests/urllib3 under the Google upload libraries
  timeout 300 nice -n 19 "$FLEET_DIR/venv/bin/pip" install -q -U --pre --no-deps yt-dlp yt-dlp-ejs >/dev/null 2>&1
  touch "$YTDLP_MARK"   # even on failure: never hammer PyPI every 20-min tick
  if ! "$FLEET_DIR/venv/bin/yt-dlp" --version >/dev/null 2>&1 && [ -n "$before" ]; then
    timeout 300 "$FLEET_DIR/venv/bin/pip" install -q --no-deps "yt-dlp==$before" >/dev/null 2>&1   # broken build -> roll back
  fi
  log "yt-dlp ${before:-?} -> $("$FLEET_DIR/venv/bin/yt-dlp" --version 2>/dev/null)"
fi
# WARP guard: daemon health + 6-hourly YouTube canary + automatic identity rotation on bot-check
# (shares yt_block_state.json and the daily rotation cap with pipeline/yt_moments.py)
timeout 600 python3 "$FLEET_DIR/warp_guard.py" >/dev/null 2>&1 || true
# V9.42 zswap: swapped pages stay LZ4-compressed in RAM instead of round-tripping the network block volume
# (measured during a run: swap-in up to 4.5 MB/s at 43% iowait). Runtime setting -> re-applied after a reboot.
if [ "$(cat /sys/module/zswap/parameters/enabled 2>/dev/null)" != "Y" ]; then
  sudo -n modprobe lz4 2>/dev/null
  echo lz4 | sudo -n tee /sys/module/zswap/parameters/compressor >/dev/null 2>&1
  echo 25 | sudo -n tee /sys/module/zswap/parameters/max_pool_percent >/dev/null 2>&1
  echo Y | sudo -n tee /sys/module/zswap/parameters/enabled >/dev/null 2>&1 && log "zswap enabled (lz4, 25%)"
fi
# big per-run caches (source videos for moment cuts) are never needed after a run
for c in "${CHANNELS[@]}"; do rm -rf "$FLEET_DIR/$c/output/yt_src" 2>/dev/null; done

# ── Staged code deploys (applied only while the fleet is idle) ──────────────────
for stg in "$FLEET_DIR"/staging/*/; do
  [ -d "$stg" ] || continue
  c=$(basename "$stg")
  [ -f "$stg/.ready" ] || continue   # deployer touches .ready LAST: never apply a half-copied deploy
  if [ -d "$FLEET_DIR/$c" ]; then
    rm -f "$stg/.ready"
    if cp -r "$stg"/. "$FLEET_DIR/$c/" && rm -rf "$FLEET_DIR/$c/pipeline/__pycache__" "$stg"; then
      log "applied staged deploy -> $c"
      # ANY code change must pass a fresh no-upload verification run + review before publishing again
      rm -f "$FLEET_DIR/.v6_verified" "$FLEET_DIR/.v6_test_done"
      # V9.29: new code -> every channel is re-verified. V9.42: keep the round-robin pointer ("last") so a deploy
      # does not restart the round at ch1 forever (5 deploys in a day = ch2-ch5 never tested)
      rm -f "$FLEET_DIR"/.v6_tests/*.ok "$FLEET_DIR/.v6_tests/all_done"
      rm -f "$FLEET_DIR/$c/output/.judge_pending"   # V9.39: a video made by old code is never judged as new
    else
      touch "$stg/.ready"   # copy failed (disk?) -> retry next tick instead of leaving a half deploy
      log "staged deploy -> $c FAILED; will retry"
    fi
  fi
done

# ── V6 verification gate: first run is a no-upload test; publishing resumes only
#    after a human/agent review creates $FLEET_DIR/.v6_verified ─────────────────
gemini_exhausted() {  # V9.19: "exhausted" = primary spent on every key AND no full backup model answers a probe
python3 - "$FLEET_DIR/gemini_state.json" <<'PY2' 2>/dev/null || return 1
import json, sys, time
s = json.load(open(sys.argv[1])); n = time.time()
cd = s.get("_model_cooldowns", {})
cool = [k for k, v in cd.items() if k.startswith("gemini-3-flash-preview||") and v > n]
n_keys = sum(1 for k in s if k.isdigit()) or 8
sys.exit(0 if len(cool) >= n_keys else 1)
PY2
# primary is spent: probe the full-model ladder (stops at the first model that answers; marks overloads)
( cd "$FLEET_DIR/yt-auto" && set -a && . ./local_env.sh >/dev/null 2>&1; set +a
  GEMINI_STATE_FILE="$FLEET_DIR/gemini_state.json" timeout 120 "$FLEET_DIR/venv/bin/python" - <<'PY3' 2>/dev/null
import sys
from pipeline import gemini as g
for m in [x for x in g.rotate_models() if x in g.FULL_MODELS and x != "gemini-3-flash-preview"]:
    try:
        r = g._post_with_rotation(f"{g.GEMINI_API_BASE}/models/{m}:generateContent?key={{key}}",
                                  {"contents": [{"parts": [{"text": "Reply OK"}]}],
                                   "generationConfig": {"maxOutputTokens": 16}}, timeout=30, quick=True)
        if r.status_code == 200:
            print(f"backup model {m} is answering")
            sys.exit(1)          # NOT exhausted: the pipeline's rotation will use it
    except SystemExit:
        raise
    except Exception:
        continue
sys.exit(0)
PY3
) | grep --line-buffered "backup model" | while read -r l; do log "$l"; done
return "${PIPESTATUS[0]}"
}

if [ ! -f "$FLEET_DIR/.v6_verified" ]; then
  # a verification run on fallback models is not a valid quality test (and drains the fallback quota too)
  if gemini_exhausted; then
    if [ -f "$FLEET_DIR/.allow_fallback_once" ]; then  # one-shot human override: test on fallback models
      rm -f "$FLEET_DIR/.allow_fallback_once"; log "primary pool exhausted: one-shot fallback-model verification"
    else
      log "verification deferred: gemini primary pool exhausted"; exit 0
    fi
  fi
  # V9.29 autonomous verification: rotate no-upload test runs over ALL 5 channels until each has one video the
  # pipeline itself passed (judge + QC). A code deploy clears .v6_tests/ so every channel is re-tested on new code.
  # Passing videos are archived to demos/ untouched. Publishing still needs the human-created .v6_verified.
  mkdir -p "$FLEET_DIR/.v6_tests" "$FLEET_DIR/demos"
  CHS="yt-auto yt-auto-ch2 yt-auto-ch3 yt-auto-ch4 yt-auto-ch5"
  # V9.39: a finished video whose review could not run (quota/overload) is judged again as is - minutes, not a
  # fresh 1.5 h generation. Same judge, same video; anything but a clean pass fails closed.
  for c in $CHS; do
    [ -f "$FLEET_DIR/$c/output/.judge_pending" ] && [ ! -f "$FLEET_DIR/.v6_tests/$c.ok" ] || continue
    [ -f "$FLEET_DIR/$c/judge_only.py" ] || continue
    log "judge-only review of the kept $c video"
    flock -u 8
    ( cd "$FLEET_DIR/$c" && set -a && { [ -f local_env.sh ] && source local_env.sh; true; } && set +a && \
      GEMINI_STATE_FILE="$FLEET_DIR/gemini_state.json" PUBLISH_ENABLED=false timeout 1800 nice -n 15 \
      "$FLEET_DIR/venv/bin/python" judge_only.py ) >> "$FLEET_DIR/logs/judge_only_$(date -u +%Y%m%d_%H%M)_$c.log" 2>&1
    rc=$?
    log "judge-only review finished rc=$rc ($c)"
    if [ $rc -eq 0 ] && [ -f "$FLEET_DIR/$c/output/final_short.mp4" ]; then
      ts=$(date -u +%Y%m%d_%H%M)
      cp "$FLEET_DIR/$c/output/final_short.mp4" "$FLEET_DIR/demos/${c}_${ts}.mp4" 2>/dev/null
      cp "$FLEET_DIR/$c/output/judge_report.json" "$FLEET_DIR/demos/${c}_${ts}.judge.json" 2>/dev/null
      cp "$FLEET_DIR/$c/output/script.json" "$FLEET_DIR/demos/${c}_${ts}.script.json" 2>/dev/null
      touch "$FLEET_DIR/.v6_tests/$c.ok"
      log "verification PASSED for $c (judge-only) -> demos/${c}_${ts}.mp4"
    fi
    exit 0
  done
  last=$(cat "$FLEET_DIR/.v6_tests/last" 2>/dev/null || echo "")
  pick=""; seen_last=0
  for c in $CHS $CHS; do  # round-robin starting after the last tested channel, skipping passed ones
    if [ -z "$last" ] || [ $seen_last = 1 ]; then
      [ -f "$FLEET_DIR/.v6_tests/$c.ok" ] || { pick=$c; break; }
    fi
    [ "$c" = "$last" ] && seen_last=1
  done
  if [ -z "$pick" ]; then
    [ -f "$FLEET_DIR/.v6_tests/all_done" ] || { log "verification: all 5 channels passed; awaiting human .v6_verified"; touch "$FLEET_DIR/.v6_tests/all_done"; }
    exit 0
  fi
  echo "$pick" > "$FLEET_DIR/.v6_tests/last"
  log "V6 verification run (no upload) -> $pick"
  flock -u 8
  PUBLISH_ENABLED=false DISABLE_YT_UPLOAD=1 timeout --kill-after=2m "$MAX_RUN" "$FLEET_DIR/run_slot.sh" "$pick" short
  rc=$?
  log "V6 verification run finished rc=$rc ($pick)"
  if [ $rc -eq 0 ] && [ -f "$FLEET_DIR/$pick/output/final_short.mp4" ]; then
    ts=$(date -u +%Y%m%d_%H%M)
    cp "$FLEET_DIR/$pick/output/final_short.mp4" "$FLEET_DIR/demos/${pick}_${ts}.mp4" 2>/dev/null
    cp "$FLEET_DIR/$pick/output/judge_report.json" "$FLEET_DIR/demos/${pick}_${ts}.judge.json" 2>/dev/null
    cp "$FLEET_DIR/$pick/output/script.json" "$FLEET_DIR/demos/${pick}_${ts}.script.json" 2>/dev/null
    touch "$FLEET_DIR/.v6_tests/$pick.ok"
    log "verification PASSED for $pick -> demos/${pick}_${ts}.mp4"
    ls -1t "$FLEET_DIR"/demos/*.mp4 2>/dev/null | tail -n +16 | while read -r old; do rm -f "$old" "${old%.mp4}".*.json; done
  fi
  exit 0
fi

# ── Defer while no full Gemini model can serve (primary spent on every key AND every full backup model down) ──
if gemini_exhausted; then log "gemini pool exhausted (primary + full backups); deferring"; exit 0; fi

# ── Never render while the co-hosted auto-apply job holds its lock (RAM is shared) ──
if [ -e /opt/auto-apply-fleet/apply.lock ] && ! flock -n /opt/auto-apply-fleet/apply.lock true 2>/dev/null; then exit 0; fi

# ── Weekly long video (moved here from cron so it obeys the gate + quota defer) ──
declare -A LONG_MAP=([1]=yt-auto [2]=yt-auto-ch2 [3]=yt-auto-ch5 [4]=yt-auto-ch3 [5]=yt-auto-ch4)
long_c="${LONG_MAP[$(date -u +%u)]:-}"; long_mark="$FLEET_DIR/.long_done_$(date -u +%F)"
_od=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(" ".join(k for k,v in d.items() if str(v).startswith(("dead","missing"))))' "$FLEET_DIR/oauth_health.json" 2>/dev/null)
[[ -n "$long_c" && " $_od " == *" $long_c "* ]] && long_c=""  # V9.35: no 7 h long render for a channel that cannot upload
if [ -n "$long_c" ] && [ "$(date -u +%H)" -ge 9 ] && [ ! -f "$long_mark" ]; then
  touch "$long_mark"; find "$FLEET_DIR" -maxdepth 1 -name ".long_done_*" -mtime +10 -delete 2>/dev/null
  flock -u 8; log "dispatch long -> $long_c"
  timeout --kill-after=2m 7h "$FLEET_DIR/run_slot.sh" "$long_c" long
  log "done long $long_c rc=$?"; exit 0
fi

# ── V9.35 YouTube login health: Testing-mode refresh tokens die after 7 days, and a dead token used to cost a
#    1-4 h render that could never upload (run_publish only warns). Probe every 6 h (token refresh, no API quota);
#    channels whose token is dead are skipped until re-authorised. ──
OAUTH="$FLEET_DIR/oauth_health.json"
if [ -f "$FLEET_DIR/oauth_probe.py" ] && { [ ! -f "$OAUTH" ] || [ -n "$(find "$OAUTH" -mmin +360 2>/dev/null)" ]; }; then
  timeout 120 python3 "$FLEET_DIR/oauth_probe.py" "$OAUTH" >/dev/null 2>&1 || true
fi
dead=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(" ".join(k for k,v in d.items() if not k.startswith("_") and str(v).startswith(("dead","missing"))))' "$OAUTH" 2>/dev/null)
PICK_CHANNELS=()
for c in "${CHANNELS[@]}"; do [[ " $dead " == *" $c "* ]] || PICK_CHANNELS+=("$c"); done
if [ -n "$dead" ]; then
  dmark="$FLEET_DIR/.oauth_dead_logged_$(date -u +%F_%H)"
  [ -f "$dmark" ] || { log "OAUTH DEAD: $dead - re-authorise (consent screen must be In production); skipping"; touch "$dmark"; find "$FLEET_DIR" -maxdepth 1 -name ".oauth_dead_logged_*" -mmin +180 -delete 2>/dev/null; }
fi

# ── Pick the channel that has waited longest and is under today's cap ─────────
pick=$(python3 - "$STATE" "$DAILY_CAP" "${PICK_CHANNELS[@]}" <<'PY'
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
