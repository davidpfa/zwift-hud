import unittest

from zwift_hud.engine.metrics import MetricsEngine
from zwift_hud.proto import EventPositions, PlayerState
from zwift_hud.sources.local import LocalTelemetry


class TestMetricsEngine(unittest.TestCase):
    def test_power_wbal_np_tss_and_laps(self):
        cfg = {"ftp": 250, "weight_kg": 75.0, "cp": 250, "w_prime": 20000}
        eng = MetricsEngine(cfg)

        t = 1000.0
        # 20 seconds at 350W (+100W above CP -> depletes 2000 J of W')
        for i in range(20):
            eng.ingest_local(LocalTelemetry(ts=t + i, power=350, cadence=95, hr=165, source="test"))
            eng.tick_1hz(now=t + i)

        snap = eng.snapshot(now=t + 19)
        m = snap["metrics"]
        self.assertEqual(m["power_3s"], 350)
        self.assertEqual(m["power_10s"], 350)
        self.assertAlmostEqual(m["wkg_3s"], round(350 / 75.0, 2), places=2)
        self.assertLess(m["w_bal_j"], 18500)
        self.assertGreater(m["w_bal_j"], 17500)
        self.assertEqual(m["zone"], 6)
        self.assertGreater(m["np"], 340)
        self.assertGreater(m["tss"], 0.0)
        self.assertEqual(m["mmp"]["5"], 350)
        self.assertEqual(m["mmp"]["15"], 350)

        # Recover for 20s at 150W
        for i in range(20, 40):
            eng.ingest_local(LocalTelemetry(ts=t + i, power=150, cadence=85, hr=140, source="test"))
            eng.tick_1hz(now=t + i)
        snap2 = eng.snapshot(now=t + 39)
        self.assertGreater(snap2["metrics"]["w_bal_j"], m["w_bal_j"])

        # Trigger lap
        lap2 = eng.trigger_lap()
        self.assertEqual(lap2["index"], 2)
        eng.ingest_local(LocalTelemetry(ts=t + 40, power=260, cadence=90, hr=150, source="test"))
        eng.tick_1hz(now=t + 40)
        snap3 = eng.snapshot(now=t + 40)
        self.assertEqual(len(snap3["metrics"]["laps"]), 2)
        self.assertEqual(snap3["metrics"]["current_lap"]["avg_power"], 260)

    def test_vam_draft_vi_elevation_event_and_feed(self):
        cfg = {"ftp": 250, "weight_kg": 75.0, "cp": 250, "w_prime": 20000}
        eng = MetricsEngine(cfg)
        t = 2000.0
        for i in range(12):
            ps = PlayerState(
                athlete_id=13572,
                distance=i * 10,
                power=300,
                heartrate=160,
                raw_cadence=1_500_000,
                raw_speed=36_000_000,
                draft=20 + (i % 5),
                z=(10.0 + i * 0.5) * 100.0,  # +0.5 m/s climb -> 1800 m/h VAM
                climbing=int(i * 0.5),
                course_id=6,
                flags1=0b111 | (4 << 24),
            ).finalize_derived()
            eng.ingest_relay_self(ps, now=t + i)
            eng.tick_1hz(now=t + i)

        eng.ingest_event_positions(
            EventPositions(position=5, active_athlete_count=40, watching_time_gap_to_leader_ms=8200),
            now=t + 11,
        )
        eng.ingest_world_event({"type": "rideon", "from_id": 22, "to_id": 13572, "name": "Sam"}, self_id=13572)

        snap = eng.snapshot(now=t + 11)
        m = snap["metrics"]
        self.assertGreater(m["vam"], 1500)
        self.assertGreaterEqual(m["avg_draft"], 20.0)
        self.assertEqual(m["max_draft"], 24)
        self.assertEqual(m["vi"], 1.0)
        self.assertEqual(m["rideons"], 4)
        self.assertEqual(m["event_position"], 5)
        self.assertEqual(m["event_total_riders"], 40)
        self.assertAlmostEqual(m["gap_to_leader_s"], 8.2)
        self.assertEqual(len(m["sparkline"]["elevation"]), 12)
        self.assertTrue(snap["feed"][0]["is_to_self"])


if __name__ == "__main__":
    unittest.main()
