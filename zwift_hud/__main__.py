"""CLI entrypoint for zwift-hud."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from aiohttp import web

from zwift_hud.config import load_config
from zwift_hud.server import HudApp


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="zwift-hud",
        description="Free native Linux / KDE Wayland HUD and dashboard for Zwift.",
    )
    p.add_argument("--demo", action="store_true", help="Run simulated 25-rider race pack")
    p.add_argument("--port", type=int, default=None, help="HTTP/WebSocket server port (default: 1080)")
    p.add_argument("--host", type=str, default=None, help="Bind host (default: 0.0.0.0)")
    p.add_argument("--config", type=Path, default=None, help="Path to config.json")
    p.add_argument("--no-local", action="store_true", help="Disable passive local DirCon/BLE capture")
    p.add_argument("--no-relay", action="store_true", help="Disable Zwift live relay monitor")
    p.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = load_config(args.config)
    port = args.port if args.port is not None else int(cfg.get("port", 1080))
    host = args.host if args.host is not None else str(cfg.get("bind_host", "0.0.0.0"))

    hud = HudApp(
        cfg=cfg,
        config_path=args.config,
        demo=args.demo,
        enable_local=not args.no_local,
        enable_relay=not args.no_relay,
    )
    app = hud.create_web_app()
    logging.getLogger("zwift_hud").info(
        "Starting zwift-hud (%s) on http://%s:%d (overlay: http://127.0.0.1:%d/overlay)",
        "demo" if args.demo else "live",
        host,
        port,
        port,
    )
    web.run_app(
        app,
        host=host,
        port=port,
        print=None,
        access_log=logging.getLogger("aiohttp.access") if args.verbose else None,
        shutdown_timeout=2.0,
    )


if __name__ == "__main__":
    main()
