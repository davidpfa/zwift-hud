"""Realistic Zwift race-pack simulator for offline testing and layout tuning."""

from __future__ import annotations

import asyncio
import contextlib
import math
import random
import time
from typing import Callable

from zwift_hud.proto import EventPositions, PlayerState, encode_player_state_flags2
from zwift_hud.sources.local import LocalTelemetry

DEMO_SELF_ID = 100001

DEMO_NAMES = [
    ("You", "", 840),
    ("M. Van Der Berg", "NLD", 528),
    ("K. Takahashi", "JPN", 392),
    ("L. Moreau", "FRA", 250),
    ("S. Lindqvist", "SWE", 752),
    ("A. Rossi", "ITA", 380),
    ("C. O'Connor", "IRL", 372),
    ("D. Kowalski", "POL", 616),
    ("E. Vance", "GBR", 826),
    ("J. Santos", "ESP", 724),
    ("T. Mueller", "DEU", 276),
    ("R. Novak", "SVN", 705),
    ("B. Campbell", "AUS", 36),
    ("H. Kim", "KOR", 410),
    ("N. Silva", "PRT", 620),
    ("P. Sorensen", "DNK", 208),
    ("G. Mercier", "BEL", 56),
    ("F. Costa", "BRA", 76),
    ("O. Pedersen", "NOR", 578),
    ("W. Chen", "TWN", 158),
    ("I. Petrov", "BGR", 100),
    ("M. Tremblay", "CAN", 124),
    ("Z. Al-Mansoor", "ARE", 784),
    ("V. Conti", "CHE", 756),
    ("J. Miller", "USA", 840),
]


class DemoSource:
    """Simulates a 25-rider Zwift race across 4 packs at 1 Hz."""

    def __init__(
        self,
        *,
        on_local: Callable[[LocalTelemetry], None],
        on_states: Callable[[list[PlayerState], int], None],
        on_event_positions: Callable[[EventPositions], None] | None = None,
        on_world_event: Callable[[dict], None] | None = None,
        profile_cache,
    ) -> None:
        self.on_local = on_local
        self.on_states = on_states
        self.on_event_positions = on_event_positions
        self.on_world_event = on_world_event
        self.profile_cache = profile_cache
        self._stop = False
        self._task: asyncio.Task | None = None
        self._rng = random.Random(42)

        # Build 25 riders across solo chasers & packs for a realistic vertical timeline.
        # Index 0 ("You") sits inside Your Pack so there are riders both ahead and behind.
        self._riders: list[dict] = []
        group_offsets = (
            [(0.0, 10.2)]               # Index 0: You (Your Pack)
            + [(-520.0, 10.7)]          # Solo rider far ahead
            + [(-340.0, 10.5)]          # Solo rider ahead
            + [(-185.0, 10.6)] * 3      # 3-rider Breakaway
            + [(0.0, 10.2)] * 8         # Rest of Your Pack (9 total)
            + [(155.0, 10.35)]          # Solo chaser behind
            + [(290.0, 10.1)] * 5       # Chase 1
            + [(540.0, 9.8)] * 5        # Chase 2
        )
        for idx, ((first, last, cc), (base_offset_m, base_spd)) in enumerate(zip(DEMO_NAMES, group_offsets)):
            rid = DEMO_SELF_ID + idx
            weight_g = 64000 + (idx * 1700) % 18000
            ftp = 245 + (idx * 13) % 95
            if idx == 0:
                weight_g = 75000
                ftp = 265
            self.profile_cache.put(rid, {
                "firstName": first,
                "lastName": "",
                "countryCode": cc,
                "weight": weight_g,
                "ftp": ftp,
            })
            # Positive x offset = ahead along +X road; negative = behind
            jitter = (idx % 5) * 2.5
            self._riders.append({
                "id": rid,
                "weight_kg": weight_g / 1000.0,
                "ftp": ftp,
                "x": 1500.0 - base_offset_m - jitter,
                "base_speed": base_spd,
                "hr": 148 + (idx % 12),
                "cadence": 88 + (idx % 9),
                "surge_left": 0,
                "dist": 4200.0 - base_offset_m,
            })

    async def start(self) -> None:
        self._stop = False
        self._task = asyncio.create_task(self._loop(), name="demo-source")

    async def stop(self) -> None:
        self._stop = True
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        t = 0
        while not self._stop:
            now = time.time()
            wt = int(now * 1000) - 1414016074400
            grade_pct = 1.8 * math.sin(t / 35.0) + 0.6 * math.cos(t / 17.0)
            states: list[PlayerState] = []

            for idx, r in enumerate(self._riders):
                if idx == 0:
                    # Simulate realistic rider efforts + periodic 15s surges
                    in_surge = (t % 50) in range(32, 46)
                    target_w = 365 if in_surge else 248
                    power = max(120, int(target_w + 18 * math.sin(t / 3.0) + self._rng.randint(-12, 12)))
                    cadence = max(72, min(105, 91 + (5 if in_surge else 0) + self._rng.randint(-2, 2)))
                    hr = max(132, min(184, int(156 + (10 if in_surge else 0) + 3 * math.sin(t / 11.0))))
                    speed_mps = max(5.0, r["base_speed"] + (0.6 if in_surge else 0.0) - grade_pct * 0.25)
                    draft = 18 if not in_surge else 6
                else:
                    if r["surge_left"] <= 0 and self._rng.random() < 0.025:
                        r["surge_left"] = self._rng.randint(5, 11)
                    if r["surge_left"] > 0:
                        r["surge_left"] -= 1
                        wkg = 5.4 + self._rng.random() * 0.9
                    else:
                        wkg = 3.2 + self._rng.random() * 1.1
                    power = int(wkg * r["weight_kg"])
                    cadence = max(70, min(108, r["cadence"] + self._rng.randint(-3, 3)))
                    hr = max(128, min(188, r["hr"] + self._rng.randint(-2, 2)))
                    speed_mps = max(4.5, r["base_speed"] - grade_pct * 0.24 + (0.45 if r["surge_left"] > 0 else 0.0))
                    draft = self._rng.randint(4, 24)

                r["x"] += speed_mps
                r["dist"] += speed_mps
                speed_kmh = speed_mps * 3.6
                alt = 22.0 + 4.0 * math.sin(r["x"] / 180.0)

                ps = PlayerState(
                    athlete_id=r["id"],
                    world_time=wt,
                    distance=int(r["dist"]),
                    road_time=int(5000 + (r["x"] * 20)),
                    laps=1,
                    raw_speed=int(speed_kmh * 1_000_000),
                    raw_cadence=int((cadence / 60.0) * 1_000_000),
                    draft=draft,
                    heartrate=hr,
                    power=power,
                    raw_heading=1_570_796,  # +X (90 deg in microrad offset)
                    climbing=int(max(0.0, alt * 1.2)),
                    time=t,
                    flags1=0b111 | ((2 + (t // 15)) << 24),  # powerMeter + companion + forward + rideons
                    flags2=encode_player_state_flags2(
                        road_id=14,
                        active_powerup=(5 if (idx == 0 and (t % 30) < 12) else (1 if idx == 2 else 0xF)),
                    ),
                    x=float(r["x"] * 100.0),
                    z=float(alt * 100.0),
                    y=float((idx % 3) * 1.2 * 100.0),
                    course_id=6,
                    event_subgroup_id=7701 if idx < 19 else 0,
                ).finalize_derived()
                states.append(ps)

                if idx == 0:
                    self.on_local(
                        LocalTelemetry(
                            ts=now,
                            power=power,
                            cadence=cadence,
                            hr=hr,
                            speed_kmh=speed_kmh,
                            source="demo",
                        )
                    )

            self.on_states(states, DEMO_SELF_ID)
            if self.on_event_positions is not None:
                self.on_event_positions(
                    EventPositions(
                        position=7 if (t % 20) < 10 else 6,
                        active_athlete_count=73,
                        watching_athlete_id=DEMO_SELF_ID,
                        watching_time_gap_to_leader_ms=19500,
                    )
                )
            if self.on_world_event is not None and (t == 1 or t % 8 == 0):
                sample_msgs = [
                    {"type": "chat", "name": "M. Van Der Berg", "message": "Break pushing 5.8 w/kg up the ramp!"},
                    {"type": "rideon", "from_id": DEMO_SELF_ID + 5, "to_id": DEMO_SELF_ID, "name": "A. Rossi"},
                    {"type": "chat", "name": "E. Vance", "message": "Hold steady, Chase 1 is closing"},
                    {"type": "rideon", "from_id": DEMO_SELF_ID + 3, "to_id": DEMO_SELF_ID, "name": "L. Moreau"},
                ]
                self.on_world_event(sample_msgs[(t // 8) % len(sample_msgs)])
            t += 1
            await asyncio.sleep(1.0)
