import tempfile
import unittest
from pathlib import Path

from zwift_hud.engine.nearby import NearbyEngine, rider_initials
from zwift_hud.proto import PlayerState
from zwift_hud.sources.zwift_relay import ProfileCache


def _mk_ps(aid: int, x_m: float, power: int = 250, speed_kmh: float = 36.0, subgroup: int = 100) -> PlayerState:
    return PlayerState(
        athlete_id=aid,
        world_time=10000,
        x=x_m * 100.0,
        y=0.0,
        z=1000.0,
        power=power,
        raw_speed=int(speed_kmh * 1_000_000),
        heartrate=155,
        flags1=0b111,
        course_id=6,
        event_subgroup_id=subgroup,
    ).finalize_derived()


class TestNearbyEngine(unittest.TestCase):
    def test_signed_gaps_event_filter_and_groups(self):
        with tempfile.TemporaryDirectory() as td:
            pc = ProfileCache(cache_path=Path(td) / "profiles.json")
            for aid in (1, 2, 3, 4, 5, 6):
                pc.put(aid, {"firstName": f"R{aid}", "lastName": "", "weight": 75000, "ftp": 250, "countryCode": 840})

            eng = NearbyEngine(profile_cache=pc, group_gap_threshold_s=1.8, event_only=False)
            # First tick to establish +X forward vector for self (id=1)
            eng.ingest_states([_mk_ps(1, 995.0)], self_id=1, now=100.0)

            states = [
                _mk_ps(2, 1150.0, power=410),   # 150m ahead (~ -15s) -> Breakaway
                _mk_ps(3, 1145.0, power=300),   # 145m ahead (~ -14.5s) -> Breakaway
                _mk_ps(1, 1000.0, power=260),   # self
                _mk_ps(4, 996.0, power=255),    # 4m behind (~ +0.4s) -> Your Group
                _mk_ps(5, 880.0, power=280),    # 120m behind (~ +12s) -> Chase 1
                _mk_ps(6, 875.0, power=240, subgroup=0),  # non-event rider in Chase 1
            ]
            eng.ingest_states(states, self_id=1, now=101.0)
            nearby, groups = eng.snapshot(default_ftp=250.0, now=101.0)

            self.assertEqual([r["id"] for r in nearby], [2, 3, 1, 4, 5, 6])
            self.assertLess(nearby[0]["gap_s"], -10.0)
            self.assertTrue(nearby[0]["surging"])
            self.assertEqual(nearby[2]["is_self"], True)
            self.assertGreater(nearby[4]["gap_s"], 10.0)

            self.assertEqual(len(groups), 3)
            self.assertEqual(groups[0]["label"], "Breakaway")
            self.assertEqual(groups[0]["size"], 2)
            self.assertEqual(groups[1]["label"], "Your Group")
            self.assertTrue(groups[1]["is_self_group"])
            self.assertEqual(groups[1]["size"], 2)
            self.assertEqual(groups[2]["label"], "Chase 1")
            self.assertEqual(groups[2]["size"], 2)

            # Event-only mode hides rider 6
            eng.event_only = True
            nearby_ev, groups_ev = eng.snapshot(default_ftp=250.0, now=101.0)
            self.assertEqual([r["id"] for r in nearby_ev], [2, 3, 1, 4, 5])
            self.assertEqual(groups_ev[2]["size"], 1)
            self.assertEqual(groups_ev[2]["initials"], "R5")
            self.assertEqual(rider_initials("David Pfannenstiel [SDBC]"), "DP")
            self.assertEqual(rider_initials("M. Van Der Berg"), "MB")


if __name__ == "__main__":
    unittest.main()
