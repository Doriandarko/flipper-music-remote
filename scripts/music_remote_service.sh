#!/bin/sh
set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT="${FLIPPER_FIRMWARE_ROOT:-$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)}"
LOG_FILE="/tmp/music_remote_bridge.err"
FAP_FILE="$ROOT/build/f7-firmware-D/.extapps/music_remote.fap"
bridge_pid=""

stop_bridge() {
    if [ -n "$bridge_pid" ] && kill -0 "$bridge_pid" 2>/dev/null; then
        echo "[music-remote-service] stopping bridge" >>"$LOG_FILE"
        kill -TERM "$bridge_pid" 2>/dev/null || true
        wait "$bridge_pid" 2>/dev/null || true
    fi
    exit 0
}

trap stop_bridge INT TERM

cd "$ROOT" || exit 1

echo "[music-remote-service] starting" >>"$LOG_FILE"

while true; do
    if [ ! -f "$FAP_FILE" ]; then
        echo "[music-remote-service] building Music Remote app" >>"$LOG_FILE"
        ./fbt fap_music_remote >>"$LOG_FILE" 2>&1
    fi

    python3 scripts/music_remote_bridge.py --install >>"$LOG_FILE" 2>&1 &
    bridge_pid=$!
    wait "$bridge_pid"
    status=$?
    bridge_pid=""
    if [ "$status" -eq 0 ]; then
        echo "[music-remote-service] bridge exited normally; stopping service" >>"$LOG_FILE"
        exit 0
    fi

    echo "[music-remote-service] bridge exited with status $status; retrying" >>"$LOG_FILE"
    if [ "$status" -eq 3 ]; then
        sleep 1
    else
        sleep 5
    fi
done
