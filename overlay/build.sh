#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${SCRIPT_DIR}/zwift-hud-overlay"

FLAGS=$(pkg-config --cflags --libs Qt6WebEngineWidgets Qt6Widgets Qt6WaylandClient Qt6Network)
# shellcheck disable=SC2086
g++ -O2 -fPIC -std=c++20 "${SCRIPT_DIR}/main.cpp" ${FLAGS} -lLayerShellQtInterface -o "${OUT}"
chmod +x "${OUT}"
echo "Built ${OUT}"
