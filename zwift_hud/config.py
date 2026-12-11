"""Configuration loader and saver for zwift-hud."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "zwift-hud" / "config.json"

DEFAULT_LAYOUT: dict[str, Any] = {
    "telemetry": {"x": 18, "y": 890, "w": 560, "h": 172, "visible": True},
    "groups": {"x": 1000, "y": 108, "w": 580, "h": 122, "visible": True},
    "nearby": {"x": 18, "y": 230, "w": 430, "h": 440, "visible": True},
    "graph": {"x": 594, "y": 890, "w": 540, "h": 172, "visible": True},
    "draft_elev": {"x": 2180, "y": 706, "w": 380, "h": 170, "visible": True},
    "chat": {"x": 2180, "y": 890, "w": 380, "h": 172, "visible": True},
    "laps": {"x": 2180, "y": 260, "w": 380, "h": 220, "visible": False},
}

DEFAULT_CONFIG: dict[str, Any] = {
    "ftp": 250,
    "weight_kg": 75.0,
    "cp": 250,
    "w_prime": 20000,
    "hud_scale": 1.0,
    "trainer_ip": "",
    "iface": "",
    "ble_port": 35199,
    "zwift_main_username": "",
    "zwift_main_password": "",
    "zwift_main_rider_id": None,
    "zwift_monitor_username": "",
    "zwift_monitor_password": "",
    "group_gap_threshold_s": 1.8,
    "event_only": False,
    "port": 1080,
    "bind_host": "0.0.0.0",
    "layout": copy.deepcopy(DEFAULT_LAYOUT),
}

SECRET_FIELDS = ("zwift_main_password", "zwift_monitor_password")

ENV_MAPPING: dict[str, tuple[str, type]] = {
    "ZHUD_FTP": ("ftp", int),
    "ZHUD_WEIGHT_KG": ("weight_kg", float),
    "ZHUD_CP": ("cp", int),
    "ZHUD_W_PRIME": ("w_prime", int),
    "ZHUD_SCALE": ("hud_scale", float),
    "ZHUD_TRAINER_IP": ("trainer_ip", str),
    "ZHUD_IFACE": ("iface", str),
    "ZHUD_BLE_PORT": ("ble_port", int),
    "ZHUD_MAIN_USERNAME": ("zwift_main_username", str),
    "ZHUD_MAIN_PASSWORD": ("zwift_main_password", str),
    "ZHUD_MAIN_RIDER_ID": ("zwift_main_rider_id", int),
    "ZHUD_MONITOR_USERNAME": ("zwift_monitor_username", str),
    "ZHUD_MONITOR_PASSWORD": ("zwift_monitor_password", str),
    "ZHUD_GROUP_GAP_THRESHOLD_S": ("group_gap_threshold_s", float),
    "ZHUD_EVENT_ONLY": ("event_only", bool),
    "ZHUD_PORT": ("port", int),
    "ZHUD_BIND_HOST": ("bind_host", str),
}


def _coerce_env(raw: str, typ: type) -> Any:
    if typ is bool:
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if typ is int:
        return int(raw.strip())
    if typ is float:
        return float(raw.strip())
    return raw


def _merge_layout(base: dict[str, Any], override: Any) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    if not isinstance(override, dict):
        return merged
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key].update(val)
        elif isinstance(val, dict):
            merged[key] = copy.deepcopy(val)
    return merged


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load config from JSON file and apply ZHUD_* environment overrides."""
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    cfg = copy.deepcopy(DEFAULT_CONFIG)

    if cfg_path.is_file():
        with cfg_path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            for key, default_val in DEFAULT_CONFIG.items():
                if key == "layout":
                    cfg["layout"] = _merge_layout(DEFAULT_LAYOUT, raw.get("layout"))
                elif key in raw:
                    cfg[key] = raw[key]

    for env_key, (cfg_key, typ) in ENV_MAPPING.items():
        if env_key in os.environ and os.environ[env_key] != "":
            try:
                cfg[cfg_key] = _coerce_env(os.environ[env_key], typ)
            except ValueError:
                pass

    return cfg


def save_config(cfg: dict[str, Any], path: str | Path | None = None) -> Path:
    """Persist config atomically with strict 0700 dir / 0600 file permissions."""
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cfg_path.parent, 0o700)
    except OSError:
        pass

    sanitized = copy.deepcopy(DEFAULT_CONFIG)
    for key in sanitized:
        if key == "layout":
            sanitized["layout"] = _merge_layout(DEFAULT_LAYOUT, cfg.get("layout"))
        elif key in cfg:
            sanitized[key] = cfg[key]

    tmp_path = cfg_path.with_suffix(".tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(sanitized, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, cfg_path)
    return cfg_path


def redact_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of config safe for API responses (passwords redacted)."""
    out = copy.deepcopy(cfg)
    main_pw = out.pop("zwift_main_password", "") or ""
    mon_pw = out.pop("zwift_monitor_password", "") or ""
    out["has_main_password"] = bool(main_pw)
    out["has_monitor_password"] = bool(mon_pw)
    return out


def apply_config_patch(cfg: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Apply a partial config update (preserving existing secrets if empty/omitted)."""
    updated = copy.deepcopy(cfg)
    for key, val in patch.items():
        if key not in DEFAULT_CONFIG:
            continue
        if key in SECRET_FIELDS:
            if isinstance(val, str) and val != "":
                updated[key] = val
            continue
        if key == "layout":
            updated["layout"] = _merge_layout(updated.get("layout", DEFAULT_LAYOUT), val)
            continue
        if key in ("ftp", "cp", "w_prime", "ble_port", "port"):
            updated[key] = int(val)
        elif key in ("weight_kg", "group_gap_threshold_s"):
            updated[key] = float(val)
        elif key == "hud_scale":
            updated[key] = max(0.6, min(2.5, float(val)))
        elif key == "event_only":
            updated[key] = bool(val)
        elif key == "zwift_main_rider_id":
            updated[key] = int(val) if val not in (None, "", 0) else None
        else:
            updated[key] = str(val) if val is not None else ""
    return updated
