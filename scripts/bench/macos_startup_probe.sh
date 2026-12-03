#!/usr/bin/env bash
# Agentix macOS sidecar startup probe — run on the Mac itself (Apple Silicon).
#
# Measures what cannot be measured from a Linux VM:
#   * cold start of the frozen PyInstaller sidecar (first launch after reboot or
#     after purging its extraction dir) vs warm start
#   * time to the [AGENTIX_BACKEND_READY] handshake and first /health
#   * idle RSS of the process tree
#   * leaked PyInstaller _MEI* extraction directories (onefile builds)
#
# Usage:
#   scripts/bench/macos_startup_probe.sh [path/to/agentix-backend] [runs]
# Default binary: desktop/src-tauri/bin/agentix-backend-aarch64-apple-darwin
# Writes JSON lines to release/macos/startup_probe_<timestamp>.jsonl
# Uses a throwaway data directory; never touches your real Agentix data.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BIN="${1:-$ROOT/desktop/src-tauri/bin/agentix-backend-aarch64-apple-darwin}"
RUNS="${2:-5}"
OUT="$ROOT/release/macos/startup_probe_$(date +%Y%m%dT%H%M%S).jsonl"
mkdir -p "$(dirname "$OUT")"

[[ -x "$BIN" ]] || { echo "sidecar binary not found/executable: $BIN" >&2; exit 1; }
echo "binary: $BIN ($(du -h "$BIN" | cut -f1)), arch: $(file -b "$BIN" | head -c 80)"

mei_count() { find "${TMPDIR:-/tmp}" -maxdepth 1 -name '_MEI*' -type d 2>/dev/null | wc -l | tr -d ' '; }
now_ms() { python3 -c 'import time;print(int(time.time()*1000))'; }

MEI_BEFORE=$(mei_count)
for i in $(seq 1 "$RUNS"); do
  DATA="$(mktemp -d -t agentix-probe)"
  PORT=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
  TOKEN=$(python3 -c 'import secrets;print(secrets.token_hex(16))')
  LOG="$DATA/sidecar.log"
  T0=$(now_ms)
  AGENTIX_SESSION_TOKEN="$TOKEN" JWT_SECRET_KEY="$(python3 -c 'import secrets;print(secrets.token_hex(32))')" \
    "$BIN" --port "$PORT" --data-dir "$DATA" >"$LOG" 2>&1 &
  PID=$!
  READY=""; HEALTH=""
  for _ in $(seq 1 1800); do
    if [[ -z "$READY" ]] && grep -q "AGENTIX_BACKEND_READY" "$LOG" 2>/dev/null; then READY=$(( $(now_ms) - T0 )); fi
    if curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q 200; then HEALTH=$(( $(now_ms) - T0 )); break; fi
    kill -0 "$PID" 2>/dev/null || break
    sleep 0.1
  done
  sleep 2
  RSS_KB=$(ps -o rss= -p "$PID" $(pgrep -P "$PID" | sed 's/^/-p /') 2>/dev/null | awk '{s+=$1} END {print s+0}')
  # health latency sample
  LAT=$(for _ in $(seq 1 50); do curl -s -o /dev/null -w '%{time_total}\n' "http://127.0.0.1:$PORT/health"; done | sort -n | awk '{a[NR]=$1} END {printf "%.1f/%.1f", a[int(NR*0.5)]*1000, a[int(NR*0.95)]*1000}')
  kill -TERM "$PID" 2>/dev/null || true
  for _ in $(seq 1 50); do kill -0 "$PID" 2>/dev/null || break; sleep 0.1; done
  kill -KILL "$PID" 2>/dev/null || true
  LINE="{\"run\":$i,\"handshake_ms\":${READY:-null},\"first_health_ms\":${HEALTH:-null},\"idle_rss_mb\":$(( RSS_KB / 1024 )),\"health_p50_p95_ms\":\"$LAT\",\"mei_dirs\":$(mei_count)}"
  echo "$LINE" | tee -a "$OUT"
  rm -rf "$DATA"
done
echo "leaked _MEI dirs: before=$MEI_BEFORE after=$(mei_count)"
echo "results: $OUT"
echo "Run 1 after a reboot is the true cold start; later runs are warm (OS file cache)."
