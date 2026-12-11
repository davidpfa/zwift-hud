#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OVERLAY_BIN="${SCRIPT_DIR}/overlay/zwift-hud-overlay"

PORT="${ZHUD_PORT:-1080}"
NO_OVERLAY=0
SCREEN=""
PASS_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --no-overlay)
            NO_OVERLAY=1
            shift
            ;;
        --screen)
            SCREEN="${2:?missing screen}"
            shift 2
            ;;
        --port)
            PORT="${2:?missing port}"
            PASS_ARGS+=("$1" "$2")
            shift 2
            ;;
        *)
            PASS_ARGS+=("$1")
            shift
            ;;
    esac
done

if [[ "$NO_OVERLAY" -eq 0 ]] && [[ ! -x "$OVERLAY_BIN" ]]; then
    echo "[zwift-hud] Building KDE Wayland overlay..."
    "${SCRIPT_DIR}/overlay/build.sh"
fi

BACKEND_PID=""
OVERLAY_PID=""

cleanup() {
    if [[ -n "$OVERLAY_PID" ]] && kill -0 "$OVERLAY_PID" 2>/dev/null; then
        kill "$OVERLAY_PID" 2>/dev/null || true
        wait "$OVERLAY_PID" 2>/dev/null || true
    fi
    if [[ -n "$BACKEND_PID" ]] && kill -0 "$BACKEND_PID" 2>/dev/null; then
        kill "$BACKEND_PID" 2>/dev/null || true
        wait "$BACKEND_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

PYTHONPATH="${SCRIPT_DIR}" python3 -m zwift_hud --port "$PORT" "${PASS_ARGS[@]}" &
BACKEND_PID=$!

echo "[zwift-hud] Waiting for backend on http://127.0.0.1:${PORT} ..."
for _ in $(seq 1 40); do
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/api/state', timeout=1)" >/dev/null 2>&1; then
        break
    fi
    sleep 0.25
done

echo "[zwift-hud] Dashboard: http://127.0.0.1:${PORT}/"

if [[ "$NO_OVERLAY" -eq 0 ]]; then
    OVERLAY_ARGS=(--url "http://127.0.0.1:${PORT}/overlay")
    if [[ -n "$SCREEN" ]]; then
        OVERLAY_ARGS+=(--screen "$SCREEN")
    fi
    "$OVERLAY_BIN" "${OVERLAY_ARGS[@]}" &
    OVERLAY_PID=$!
    wait "$OVERLAY_PID" || true
else
    wait "$BACKEND_PID" || true
fi
