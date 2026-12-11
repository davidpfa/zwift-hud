import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import aiohttp
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from zwift_hud.config import load_config
from zwift_hud.server import HudApp


class TestHudServer(unittest.IsolatedAsyncioTestCase):
    async def test_routes_config_lap_overlay_and_websocket(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = load_config(cfg_path)
            hud = HudApp(cfg=cfg, config_path=cfg_path, demo=True)
            app = hud.create_web_app()

            async with TestClient(TestServer(app)) as client:
                # HTML pages
                r_idx = await client.get("/")
                self.assertEqual(r_idx.status, 200)
                self.assertIn("Zwift HUD", await r_idx.text())

                r_ov = await client.get("/overlay")
                self.assertEqual(r_ov.status, 200)
                self.assertIn("overlay-body", await r_ov.text())

                # Wait briefly for demo tick
                await asyncio.sleep(1.2)
                r_state = await client.get("/api/state")
                self.assertEqual(r_state.status, 200)
                state = await r_state.json()
                self.assertGreaterEqual(len(state["nearby"]), 10)
                self.assertGreaterEqual(len(state["groups"]), 3)

                # Config update + secret redaction + hud_scale
                r_cfg_post = await client.post(
                    "/api/config",
                    json={"ftp": 290, "hud_scale": 1.3, "zwift_monitor_password": "secret-password"},
                )
                self.assertEqual(r_cfg_post.status, 200)
                cfg_resp = await r_cfg_post.json()
                self.assertEqual(cfg_resp["config"]["ftp"], 290)
                self.assertAlmostEqual(cfg_resp["config"]["hud_scale"], 1.3)
                self.assertTrue(cfg_resp["config"]["has_monitor_password"])
                self.assertNotIn("zwift_monitor_password", cfg_resp["config"])

                r_edit_get = await client.get("/api/overlay/edit")
                self.assertEqual(r_edit_get.status, 200)
                self.assertAlmostEqual((await r_edit_get.json())["hud_scale"], 1.3)

                # Lap API
                r_lap = await client.post("/api/lap", json={})
                self.assertEqual(r_lap.status, 200)
                lap_data = await r_lap.json()
                self.assertEqual(lap_data["lap"]["index"], 2)

                # Overlay edit toggle + WebSocket broadcast
                async with client.ws_connect("/ws") as ws:
                    first_msg = json.loads(await ws.receive_str())
                    self.assertEqual(first_msg["type"], "state")

                    r_edit = await client.post("/api/overlay/edit", json={"edit": True})
                    self.assertEqual(r_edit.status, 200)
                    self.assertTrue((await r_edit.json())["edit"])

                    mode_msg = json.loads(await ws.receive_str())
                    self.assertEqual(mode_msg["type"], "overlay_mode")
                    self.assertTrue(mode_msg["edit"])

    async def test_graceful_shutdown_closes_active_websocket(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = load_config(cfg_path)
            hud = HudApp(cfg=cfg, config_path=cfg_path, demo=True)
            app = hud.create_web_app()

            runner = web.AppRunner(app, shutdown_timeout=2.0)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]

            try:
                async with aiohttp.ClientSession() as session:
                    ws = await session.ws_connect(f"http://127.0.0.1:{port}/ws")
                    first_msg = json.loads(await ws.receive_str())
                    self.assertEqual(first_msg["type"], "state")

                    await runner.cleanup()
                    close_msg = await asyncio.wait_for(ws.receive(), timeout=2.0)
                    self.assertEqual(close_msg.type, WSMsgType.CLOSE)
                    self.assertEqual(close_msg.data, aiohttp.WSCloseCode.GOING_AWAY)
            finally:
                await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
