#!/usr/bin/env bash
set -euo pipefail

REPO="${1:?Usage: run_slot.sh <repo_dir> <short|long>}"
FMT="${2:-short}"
RESUME_FLAG="${3:-}"
FLEET_DIR="/opt/yt-auto-fleet"
WORKDIR="${FLEET_DIR}/${REPO}"
LOG_DIR="${FLEET_DIR}/logs"
LOCK_FILE="${FLEET_DIR}/fleet.lock"
VENV_PY="${FLEET_DIR}/venv/bin/python"
GEN_TIMEOUT="${GEN_TIMEOUT:-$([ "$FMT" = "long" ] && echo 6h || echo 3h)}"
PUB_TIMEOUT="${PUB_TIMEOUT:-45m}"

if [ ! -d "$WORKDIR" ]; then
  echo "Repo dir missing: $WORKDIR" >&2
  exit 1
fi

mkdir -p "$LOG_DIR"
STAMP="$(date -u +%Y%m%d_%H%M%S)"
LOG_FILE="${LOG_DIR}/${STAMP}_${REPO}_${FMT}.log"
exec > >(tee -a "$LOG_FILE") 2>&1

echo "[$(date -u +%FT%TZ)] Queueing slot: repo=${REPO} format=${FMT}"
exec 9>"$LOCK_FILE"
flock -w 3600 9 || { echo "[$(date -u +%FT%TZ)] lock timeout after 1h, slot dropped"; exit 75; }
echo "[$(date -u +%FT%TZ)] Lock acquired: repo=${REPO} format=${FMT}"

cd "$WORKDIR"

# run_bounded <timeout> <script args...>
run_bounded() {
  local tmo="$1"; shift
  local script_cmd="$*"
  timeout --kill-after=2m "$tmo" sudo -n systemd-run --scope --uid=ubuntu --gid=ubuntu \
    -p MemoryHigh=500M -p MemoryMax=650M -p MemorySwapMax=2500M \
    -- env \
    PATH="${FLEET_DIR}/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    HOME="/home/ubuntu" \
    BROLL_GATHER_WORKERS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2 \
    PYTHONUNBUFFERED=1 DISABLE_HYPERFRAMES=1 HF_HUB_OFFLINE=1 MALLOC_ARENA_MAX=2 MALLOC_TRIM_THRESHOLD_=67108864 \
    GEMINI_STATE_FILE="${FLEET_DIR}/gemini_state.json" \
    WARP_HTTP_PROXY="${WARP_HTTP_PROXY:-http://127.0.0.1:8118}" \
    WARP_SOCKS_PROXY="${WARP_SOCKS_PROXY:-socks5h://127.0.0.1:40000}" \
    BROLL_SEGMENT_BUDGET_SECONDS="${BROLL_SEGMENT_BUDGET_SECONDS:-$([ "$FMT" = "long" ] && echo 85 || echo 110)}" \
    JUDGE_RUNTIME_GUARD_SECONDS="${JUDGE_RUNTIME_GUARD_SECONDS:-9600}" \
    PUBLISH_ENABLED="${PUBLISH_ENABLED:-true}" \
    DISABLE_YT_UPLOAD="${DISABLE_YT_UPLOAD:-0}" \
    nice -n 15 ionice -c 3 \
    /bin/bash -c "cd '${WORKDIR}' && set -a && [ -f local_env.sh ] && source local_env.sh; set +a; exec ${VENV_PY} ${script_cmd}"
}

GEN_OK=0
set +e
run_bounded "$GEN_TIMEOUT" "run_generate.py --format ${FMT} ${RESUME_FLAG}"; GEN_RC=$?
set -e
if [ $GEN_RC -eq 0 ]; then
  GEN_OK=1
else
  # Retry ONLY transient crashes. Quality-gate rejections, the 3h timeout (rc 124), deterministic Python
  # exceptions and exhausted quota fail again identically; retrying burns hours of the 1/8-OCPU box.
  if [ $GEN_RC -eq 124 ] || tail -n 200 "$LOG_FILE" | grep -qE "Quality gate FAILED|Refusing low-quality|refusing template fallback|No filmable topic after|All Gemini models exhausted|Halting publish|\[QC\] Refusing|Judge vision unavailable|^(ValueError|TypeError|IndexError|KeyError|AttributeError|ZeroDivisionError|NameError):"; then
    echo "[$(date -u +%FT%TZ)] Attempt 1 failed for ${REPO} with a non-retryable cause; not retrying."
  else
    echo "[$(date -u +%FT%TZ)] Attempt 1 failed for ${REPO}. Retrying with --resume after 45s..."
    sleep 45
    if run_bounded "$GEN_TIMEOUT" "run_generate.py --format ${FMT} --resume"; then
      GEN_OK=1
    fi
  fi
fi

if [ "$GEN_OK" -ne 1 ]; then
  echo "[$(date -u +%FT%TZ)] Generation failed for ${REPO}."
  exit 1
fi

echo "[$(date -u +%FT%TZ)] Running publish stage (PUBLISH_ENABLED=${PUBLISH_ENABLED:-true} DISABLE_YT_UPLOAD=${DISABLE_YT_UPLOAD:-0})..."
run_bounded "$PUB_TIMEOUT" "run_publish.py"

find "$LOG_DIR" -name "*.log" -mtime +7 -delete 2>/dev/null || true
echo "[$(date -u +%FT%TZ)] Slot complete: repo=${REPO} format=${FMT}"
