"""aiohttp HTTP + WebSocket server and runtime coordinator for zwift-hud."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from aiohttp import WSCloseCode, WSMsgType, web

from zwift_hud.config import apply_config_patch, load_config, redact_config, save_config
from zwift_hud.engine.metrics import MetricsEngine
from zwift_hud.engine.nearby import NearbyEngine
from zwift_hud.proto import EventPositions, PlayerState
from zwift_hud.sources.demo import DemoSource
from zwift_hud.sources.local import LocalSensorSource, LocalTelemetry
from zwift_hud.sources.zwift_relay import ProfileCache, ZwiftRelayMonitor

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
HUD_KEY = web.AppKey("hud", "HudApp")


class HudApp:
    """Coordinates telemetry sources, analytics engines, and HTTP/WS clients."""

    def __init__(
        self,
        *,
        cfg: dict[str, Any],
        config_path: Path | None = None,
        demo: bool = False,
        enable_local: bool = True,
        enable_relay: bool = True,
        web_dir: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.demo_mode = demo
        self.enable_local = enable_local
        self.enable_relay = enable_relay
        self.web_dir = web_dir or WEB_DIR

        self.profile_cache = ProfileCache()
        self.metrics = MetricsEngine(cfg)
        self.nearby = NearbyEngine(
            profile_cache=self.profile_cache,
            group_gap_threshold_s=float(cfg.get("group_gap_threshold_s", 1.8)),
            event_only=bool(cfg.get("event_only", False)),
        )

        self.local_source: LocalSensorSource | None = None
        self.relay_monitor: ZwiftRelayMonitor | None = None
        self.demo_source: DemoSource | None = None

        self.overlay_edit: bool = False
        self._ws_clients: set[web.WebSocketResponse] = set()
        self._tick_task: asyncio.Task | None = None
        self._stop = False

    def _on_local_telemetry(self, sample: LocalTelemetry) -> None:
        self.metrics.ingest_local(sample)

    def _on_player_states(self, states: list[PlayerState], self_id: int | None) -> None:
        now = time.time()
        self.nearby.ingest_states(states, self_id, now=now)
        if self_id is not None:
            for st in states:
                if st.athlete_id == self_id:
                    self.metrics.ingest_relay_self(st, now=now)

    def _on_event_positions(self, ep: EventPositions) -> None:
        self.metrics.ingest_event_positions(ep)

    def _on_world_event(self, ev: dict[str, Any]) -> None:
        self_id = self.relay_monitor.main_rider_id if self.relay_monitor else self.metrics._relay_state.athlete_id if self.metrics._relay_state else None
        self.metrics.ingest_world_event(ev, self_id=self_id)

    def build_state_payload(self) -> dict[str, Any]:
        now = time.time()
        base = self.metrics.snapshot(now=now)
        nearby_list, groups_list = self.nearby.snapshot(
            default_ftp=float(self.cfg.get("ftp", 250)),
            now=now,
        )
        sources_status = {
            "mode": "demo" if self.demo_mode else "live",
            "local": self.local_source.status if self.local_source else {"ble_daemon": "disabled", "dircon": "disabled"},
            "relay": (
                {"state": "demo", "detail": "Simulated 25-rider pack", "world": "Watopia"}
                if self.demo_mode
                else (self.relay_monitor.status if self.relay_monitor else {"state": "disabled"})
            ),
        }
        return {
            "type": "state",
            "ts": round(now, 3),
            "overlay_edit": self.overlay_edit,
            "hud_scale": float(self.cfg.get("hud_scale", 1.0)),
            "layout": self.cfg.get("layout", {}),
            "event_only": self.nearby.event_only,
            "sources": sources_status,
            **base,
            "nearby": nearby_list,
            "groups": groups_list,
        }

    async def start_sources(self) -> None:
        self._stop = False
        if self.demo_mode:
            self.demo_source = DemoSource(
                on_local=self._on_local_telemetry,
                on_states=self._on_player_states,
                on_event_positions=self._on_event_positions,
                on_world_event=self._on_world_event,
                profile_cache=self.profile_cache,
            )
            await self.demo_source.start()
        else:
            if self.enable_local:
                self.local_source = LocalSensorSource(
                    trainer_ip=str(self.cfg.get("trainer_ip", "")),
                    iface=str(self.cfg.get("iface", "")),
                    ble_port=int(self.cfg.get("ble_port", 35199)),
                    on_telemetry=self._on_local_telemetry,
                )
                await self.local_source.start()
            if self.enable_relay:
                self.relay_monitor = ZwiftRelayMonitor(
                    monitor_username=str(self.cfg.get("zwift_monitor_username", "")),
                    monitor_password=str(self.cfg.get("zwift_monitor_password", "")),
                    main_username=str(self.cfg.get("zwift_main_username", "")),
                    main_password=str(self.cfg.get("zwift_main_password", "")),
                    main_rider_id=self.cfg.get("zwift_main_rider_id"),
                    on_player_states=self._on_player_states,
                    on_event_positions=self._on_event_positions,
                    on_world_event=self._on_world_event,
                    profile_cache=self.profile_cache,
                )
                await self.relay_monitor.start()

        self._tick_task = asyncio.create_task(self._tick_and_broadcast_loop(), name="hud-tick")

    async def close_websockets(self) -> None:
        clients = list(self._ws_clients)
        self._ws_clients.clear()
        if not clients:
            return
        await asyncio.gather(
            *(
                asyncio.wait_for(
                    ws.close(code=WSCloseCode.GOING_AWAY, message=b"Server shutdown"),
                    timeout=1.0,
                )
                for ws in clients
            ),
            return_exceptions=True,
        )

    async def stop_sources(self) -> None:
        self._stop = True
        if self._tick_task:
            self._tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._tick_task
            self._tick_task = None
        if self.demo_source:
            await self.demo_source.stop()
            self.demo_source = None
        if self.local_source:
            await self.local_source.stop()
            self.local_source = None
        if self.relay_monitor:
            await self.relay_monitor.stop()
            self.relay_monitor = None
        await self.close_websockets()

    async def _restart_live_sources_if_needed(self, old_cfg: dict[str, Any], new_cfg: dict[str, Any]) -> None:
        if self.demo_mode:
            return
        local_keys = ("trainer_ip", "iface", "ble_port")
        relay_keys = (
            "zwift_monitor_username",
            "zwift_monitor_password",
            "zwift_main_username",
            "zwift_main_password",
            "zwift_main_rider_id",
        )
        if self.enable_local and any(old_cfg.get(k) != new_cfg.get(k) for k in local_keys):
            if self.local_source:
                await self.local_source.stop()
            self.local_source = LocalSensorSource(
                trainer_ip=str(new_cfg.get("trainer_ip", "")),
                iface=str(new_cfg.get("iface", "")),
                ble_port=int(new_cfg.get("ble_port", 35199)),
                on_telemetry=self._on_local_telemetry,
            )
            await self.local_source.start()

        if self.enable_relay and any(old_cfg.get(k) != new_cfg.get(k) for k in relay_keys):
            if self.relay_monitor:
                await self.relay_monitor.stop()
            self.relay_monitor = ZwiftRelayMonitor(
                monitor_username=str(new_cfg.get("zwift_monitor_username", "")),
                monitor_password=str(new_cfg.get("zwift_monitor_password", "")),
                main_username=str(new_cfg.get("zwift_main_username", "")),
                main_password=str(new_cfg.get("zwift_main_password", "")),
                main_rider_id=new_cfg.get("zwift_main_rider_id"),
                on_player_states=self._on_player_states,
                on_event_positions=self._on_event_positions,
                on_world_event=self._on_world_event,
                profile_cache=self.profile_cache,
            )
            await self.relay_monitor.start()

    async def _tick_and_broadcast_loop(self) -> None:
        tick_count = 0
        while not self._stop:
            if tick_count % 2 == 0:
                self.metrics.tick_1hz()
            await self.broadcast_json(self.build_state_payload())
            tick_count += 1
            await asyncio.sleep(0.5)

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        if not self._ws_clients:
            return
        raw = json.dumps(payload)
        dead: list[web.WebSocketResponse] = []
        for ws in list(self._ws_clients):
            try:
                await ws.send_str(raw)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._ws_clients.discard(ws)

    def create_web_app(self) -> web.Application:
        app = web.Application()
        app[HUD_KEY] = self

        app.router.add_get("/", self._handle_index)
        app.router.add_get("/overlay", self._handle_overlay)
        app.router.add_get("/ws", self._handle_ws)
        app.router.add_get("/api/state", self._handle_get_state)
        app.router.add_get("/api/config", self._handle_get_config)
        app.router.add_post("/api/config", self._handle_post_config)
        app.router.add_post("/api/lap", self._handle_post_lap)
        app.router.add_get("/api/overlay/edit", self._handle_get_overlay_edit)
        app.router.add_post("/api/overlay/edit", self._handle_post_overlay_edit)
        if self.web_dir.is_dir():
            app.router.add_static("/static", self.web_dir, show_index=False)

        async def _on_startup(_app: web.Application) -> None:
            await self.start_sources()

        async def _on_shutdown(_app: web.Application) -> None:
            self._stop = True
            await self.close_websockets()

        async def _on_cleanup(_app: web.Application) -> None:
            await self.stop_sources()

        app.on_startup.append(_on_startup)
        app.on_shutdown.append(_on_shutdown)
        app.on_cleanup.append(_on_cleanup)
        return app

    async def _handle_index(self, _request: web.Request) -> web.Response:
        path = self.web_dir / "index.html"
        if not path.is_file():
            return web.Response(text="web/index.html missing", status=404)
        return web.FileResponse(path)

    async def _handle_overlay(self, _request: web.Request) -> web.Response:
        path = self.web_dir / "overlay.html"
        if not path.is_file():
            return web.Response(text="web/overlay.html missing", status=404)
        return web.FileResponse(path)

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0)
        await ws.prepare(request)
        self._ws_clients.add(ws)
        try:
            await ws.send_str(json.dumps(self.build_state_payload()))
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except Exception:
                        continue
                    if isinstance(data, dict) and data.get("action") == "lap":
                        self.metrics.trigger_lap()
                        await self.broadcast_json(self.build_state_payload())
                elif msg.type == WSMsgType.ERROR:
                    break
        except asyncio.CancelledError:
            if not self._stop:
                raise
        finally:
            self._ws_clients.discard(ws)
        return ws

    async def _handle_get_state(self, _request: web.Request) -> web.Response:
        return web.json_response(self.build_state_payload())

    async def _handle_get_config(self, _request: web.Request) -> web.Response:
        return web.json_response(redact_config(self.cfg))

    async def _handle_post_config(self, request: web.Request) -> web.Response:
        patch = await request.json()
        if not isinstance(patch, dict):
            return web.json_response({"error": "JSON object required"}, status=400)
        old_cfg = self.cfg
        self.cfg = apply_config_patch(old_cfg, patch)
        save_config(self.cfg, self.config_path)
        self.metrics.update_config(self.cfg)
        self.nearby.update_config(self.cfg)
        await self._restart_live_sources_if_needed(old_cfg, self.cfg)
        await self.broadcast_json(self.build_state_payload())
        return web.json_response({"ok": True, "config": redact_config(self.cfg)})

    async def _handle_post_lap(self, _request: web.Request) -> web.Response:
        lap = self.metrics.trigger_lap()
        await self.broadcast_json(self.build_state_payload())
        return web.json_response({"ok": True, "lap": lap})

    async def _handle_get_overlay_edit(self, _request: web.Request) -> web.Response:
        return web.json_response({
            "edit": self.overlay_edit,
            "hud_scale": float(self.cfg.get("hud_scale", 1.0)),
        })

    async def _handle_post_overlay_edit(self, request: web.Request) -> web.Response:
        body: dict[str, Any] = {}
        if request.can_read_body:
            with contextlib.suppress(Exception):
                body = await request.json()
        if isinstance(body, dict) and "edit" in body:
            self.overlay_edit = bool(body["edit"])
        else:
            self.overlay_edit = not self.overlay_edit
        await self.broadcast_json({"type": "overlay_mode", "edit": self.overlay_edit})
        await self.broadcast_json(self.build_state_payload())
        return web.json_response({"ok": True, "edit": self.overlay_edit})
