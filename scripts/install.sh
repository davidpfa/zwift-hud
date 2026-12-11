#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MISSING_PKGS=()

if ! command -v python3 >/dev/null 2>&1; then
    MISSING_PKGS+=("python")
else
    if ! python3 -c "import aiohttp" >/dev/null 2>&1; then
        MISSING_PKGS+=("python-aiohttp")
    fi
    if ! python3 -c "import cryptography" >/dev/null 2>&1; then
        MISSING_PKGS+=("python-cryptography")
    fi
fi

if ! command -v g++ >/dev/null 2>&1; then
    MISSING_PKGS+=("gcc")
fi

if ! command -v pkg-config >/dev/null 2>&1; then
    MISSING_PKGS+=("pkgconf")
else
    if ! pkg-config --exists Qt6WebEngineWidgets Qt6Widgets Qt6WaylandClient Qt6Network >/dev/null 2>&1; then
        MISSING_PKGS+=("qt6-webengine")
    fi
fi

if ! ldconfig -p 2>/dev/null | grep -q "libLayerShellQtInterface" && [[ ! -f /usr/lib/libLayerShellQtInterface.so ]]; then
    MISSING_PKGS+=("layer-shell-qt")
fi

if ! command -v tcpdump >/dev/null 2>&1; then
    MISSING_PKGS+=("tcpdump")
fi

if [[ ${#MISSING_PKGS[@]} -gt 0 ]]; then
    echo "[zwift-hud] Missing system packages detected: ${MISSING_PKGS[*]}"
    echo "[zwift-hud] Install them on Arch/CachyOS/EndeavourOS with:"
    echo "  sudo pacman -S --needed python-aiohttp python-cryptography qt6-webengine layer-shell-qt gcc pkgconf tcpdump"
fi

if command -v g++ >/dev/null 2>&1 && command -v pkg-config >/dev/null 2>&1 && \
   pkg-config --exists Qt6WebEngineWidgets Qt6Widgets Qt6WaylandClient Qt6Network >/dev/null 2>&1; then
    echo "[zwift-hud] Building native KDE Wayland overlay..."
    "${SCRIPT_DIR}/overlay/build.sh"
else
    echo "[zwift-hud] Skipping overlay build until g++, pkgconf, qt6-webengine, and layer-shell-qt are installed."
fi

mkdir -p "${HOME}/.local/bin"
ln -sf "${SCRIPT_DIR}/run.sh" "${HOME}/.local/bin/zwift-hud"

APP_DIR="${HOME}/.local/share/applications"
mkdir -p "${APP_DIR}"
DESKTOP_FILE="${APP_DIR}/zwift-hud.desktop"
cat > "${DESKTOP_FILE}" <<EOF
[Desktop Entry]
Version=1.0
Name=Zwift HUD
GenericName=Zwift HUD
Comment=Free Linux & KDE Plasma Wayland HUD overlay for Zwift
Exec=${SCRIPT_DIR}/run.sh
Icon=utilities-system-monitor
Terminal=false
Type=Application
Categories=Fitness;Game;Cycling;
EOF

if [[ -d "${HOME}/Desktop" ]]; then
    ln -sf "${DESKTOP_FILE}" "${HOME}/Desktop/Zwift HUD.desktop"
fi

echo "[zwift-hud] Installed symlink: ${HOME}/.local/bin/zwift-hud"
echo "[zwift-hud] Installed launcher: ${DESKTOP_FILE}"
