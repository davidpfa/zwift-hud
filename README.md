# zwift-hud

A free, open-source Linux & KDE Plasma Wayland HUD alternative to Sauce for Zwift, built to run natively alongside `netbrain/zwift`, `zwift-linux-ble`, and `zwift-rgb`.

## Features

- **Tier 1 (Local Sensors — Zero Zwift Accounts):** Passively reads Wahoo Direct Connect (`0x2A63` / `0x2AD2`) and `zwift-linux-ble` (`127.0.0.1:35199`, HR `0x2A37`) for zero-latency power (3s/10s/30s/1m/5m/20m), W/kg, NP, IF, TSS, kJ, W'bal (Skiba differential), laps, peak power curve, and live sparkline.
- **Tier 2 (Zwift Live Relay Monitor):** Connects a free secondary Zwift "monitor" account to Zwift's encrypted TCP/UDP relay to stream **Nearby Riders** (W/kg, watts, draft, HR, PowerUp badges, attack markers, signed time gaps, event filter), **Peloton & Group Gaps** (pack sizes, gaps, closing/opening trend, event rank & gap to leader), and **Chat & Ride-Ons**.
- **Native KDE Wayland Transparent Overlay (`overlay/zwift-hud-overlay`):** Uses `LayerShellQt` (`LayerOverlay`) + `Qt6WebEngineWidgets` with auto-scaling for monitor height, a **Monitor** switcher for multi-monitor setups, and a KDE system tray icon to toggle **Lock (Click-Through)** vs **Unlock / Drag-Resize Layout**.
- **7 Draggable & Resizable Widgets:**
  1. **Power & Telemetry:** 3s/10s/30s/1m/5m/20m power, W/kg, NP/IF/VI/TSS/EF, W'bal bar, Z1–Z6 time-in-zone bar.
  2. **Peloton & Group Gaps:** Pack sizes, time gaps, closing/opening trend, event rank & gap to leader.
  3. **Nearby Riders:** W/kg, watts, draft, HR, PowerUp badges, surge/attack markers, and an **Event Only** toggle.
  4. **Live 3-Minute Graph:** Multi-series canvas with toggles for Power, HR, Cadence, Draft, W'bal, and Elevation.
  5. **Draft & Elevation / VAM:** Live draft (avg/max), VAM, and a gradient-colored elevation profile.
  6. **Chat & Ride-Ons Feed:** Real-time nearby messages and Ride-Ons.
  7. **Peak Power & Laps:** 5s–20m Mean Maximal Power (MMP) table and manual `+ Lap` split button.
- **Browser / Second-Screen / Phone Dashboard:** Available at `http://localhost:1080/` (or `http://<your-pc-ip>:1080/` on your LAN).
- **Demo Mode (`--demo`):** Simulates a 25-rider race across 4 packs for offline testing and layout tuning.

## Installation (Arch / CachyOS / EndeavourOS)

```bash
sudo pacman -S --needed python-aiohttp python-cryptography qt6-webengine layer-shell-qt gcc pkgconf tcpdump
git clone https://github.com/davidpfa/zwift-hud.git
cd zwift-hud
./scripts/install.sh
```

`./scripts/install.sh` compiles `overlay/zwift-hud-overlay`, links `~/.local/bin/zwift-hud`, and creates a `Zwift HUD` application/desktop launcher.

## Quick Start

### 1. Test with Demo Mode
```bash
./run.sh --demo
```
- Transparent overlay launches on top of your desktop (locked/click-through by default).
- Left-click the orange **Z** tray icon (or click **Unlock Overlay Layout** in `http://127.0.0.1:1080/`) to drag, resize, toggle widgets, adjust **Scale `-`/`+`**, or **Reset Layout**.
- Click **Lock (Click-Through)** when done so clicks pass through to Zwift.
- Right-click or open the tray menu for **Lock/Unlock**, **Monitor** output switcher, **Show/Hide**, **Open Dashboard**, and **Quit**.

### 2. CLI Options
```bash
./run.sh [--demo] [--screen DP-1] [--port 1080] [--no-overlay]
```
- `--demo`: Run with simulated 25-rider telemetry.
- `--screen <output>`: Pin the overlay to a specific monitor output (e.g. `DP-1`, `DP-2`).
- `--port <port>`: Bind HTTP/WebSocket server to a custom port (default `1080`).
- `--no-overlay`: Run backend + browser dashboard only without the Wayland overlay window.

### 3. Live Mode Setup
1. **Secondary Monitor Zwift Account (for Nearby Riders & Group Gaps):**
   Create a free secondary Zwift account (no paid subscription required — it only connects as a fan-view monitor).
2. **Start Zwift + `zwift-hud`:**
   ```bash
   ./run.sh
   ```
3. **Configure in Settings:**
   Open `http://127.0.0.1:1080/`, click **Settings**, and enter:
   - Your **FTP**, **Weight (kg)**, **CP**, and **W'**
   - Optional **Trainer DirCon IP** (same IP as `ZRGB_TRAINER` in `zwift-rgb`)
   - Your **Main Zwift Email/Password** (or Rider ID) and **Monitor Zwift Email/Password**
   Credentials are stored locally in `~/.config/zwift-hud/config.json` with `0600` permissions.
4. **Optional Local Passive Capture Permissions:**
   If you want Tier 1 local DirCon/BLE packet sniffing without `sudo`, grant `CAP_NET_RAW` to `tcpdump`:
   ```bash
   sudo setcap cap_net_raw,cap_net_admin=eip "$(command -v tcpdump)"
   ```
   *(Zwift should be run in Windowed or Borderless Windowed mode so the KDE Wayland overlay sits cleanly above it.)*
