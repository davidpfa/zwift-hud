"""Real-time cycling metrics engine: power averages, NP, IF, TSS, W'bal, laps, MMP."""

from __future__ import annotations

import collections
import math
import time
from dataclasses import dataclass, field
from typing import Any

from zwift_hud.proto import WORLD_NAMES, EventPositions, PlayerState
from zwift_hud.sources.local import LocalTelemetry

ZONE_BOUNDS = [0.60, 0.76, 0.90, 1.05, 1.19, math.inf]
MMP_DURATIONS = (5, 15, 60, 300, 1200)


def power_zone(watts: float, ftp: float) -> int:
    if ftp <= 0:
        return 1
    frac = watts / ftp
    for idx, hi in enumerate(ZONE_BOUNDS, start=1):
        if frac < hi:
            return idx
    return 6


@dataclass
class LapRecord:
    index: int
    start_ts: float
    duration_s: int = 0
    power_sum: float = 0.0
    hr_sum: float = 0.0
    hr_count: int = 0
    cadence_sum: float = 0.0
    cadence_count: int = 0
    np_pow4_sum: float = 0.0
    np_count: int = 0
    kj: float = 0.0
    rolling_30: collections.deque = field(default_factory=lambda: collections.deque(maxlen=30))

    def add_sample(self, watts: float, hr: int, cadence: int) -> None:
        self.duration_s += 1
        self.power_sum += watts
        self.kj += watts / 1000.0
        self.rolling_30.append(watts)
        if len(self.rolling_30) >= 1:
            avg30 = sum(self.rolling_30) / len(self.rolling_30)
            self.np_pow4_sum += avg30 ** 4
            self.np_count += 1
        if hr > 0:
            self.hr_sum += hr
            self.hr_count += 1
        if cadence > 0:
            self.cadence_sum += cadence
            self.cadence_count += 1

    def to_dict(self, weight_kg: float) -> dict[str, Any]:
        avg_w = self.power_sum / self.duration_s if self.duration_s > 0 else 0.0
        np_w = (self.np_pow4_sum / self.np_count) ** 0.25 if self.np_count > 0 else avg_w
        avg_hr = self.hr_sum / self.hr_count if self.hr_count > 0 else 0.0
        avg_cad = self.cadence_sum / self.cadence_count if self.cadence_count > 0 else 0.0
        return {
            "index": self.index,
            "duration_s": self.duration_s,
            "avg_power": round(avg_w),
            "np": round(np_w),
            "wkg": round(avg_w / weight_kg, 2) if weight_kg > 0 else 0.0,
            "avg_hr": round(avg_hr),
            "avg_cadence": round(avg_cad),
            "kj": round(self.kj, 1),
        }


class MetricsEngine:
    """Fuses Tier 1 local sensor data + Tier 2 Zwift relay state into live ride metrics."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.ftp = float(cfg.get("ftp", 250) or 250)
        self.weight_kg = float(cfg.get("weight_kg", 75.0) or 75.0)
        self.cp = float(cfg.get("cp", self.ftp) or self.ftp)
        self.w_prime = float(cfg.get("w_prime", 20000) or 20000)
        self.w_bal = self.w_prime

        # Raw latest sensor & relay snapshots
        self._local_power: int | None = None
        self._local_power_ts: float = 0.0
        self._local_cadence: int | None = None
        self._local_cadence_ts: float = 0.0
        self._local_hr: int | None = None
        self._local_hr_ts: float = 0.0
        self._local_speed_kmh: float | None = None
        self._local_speed_ts: float = 0.0

        self._relay_state: PlayerState | None = None
        self._relay_ts: float = 0.0
        self._prev_alt: float | None = None
        self._prev_dist: float | None = None
        self._grade_pct: float = 0.0

        # 1 Hz history buffers
        self._power_hist: collections.deque[float] = collections.deque(maxlen=3600)
        self._hr_hist: collections.deque[int] = collections.deque(maxlen=3600)
        self._cad_hist: collections.deque[int] = collections.deque(maxlen=3600)
        self._spark_power: collections.deque[int] = collections.deque(maxlen=180)
        self._spark_hr: collections.deque[int] = collections.deque(maxlen=180)
        self._spark_cad: collections.deque[int] = collections.deque(maxlen=180)
        self._spark_draft: collections.deque[int] = collections.deque(maxlen=180)
        self._spark_wbal: collections.deque[float] = collections.deque(maxlen=180)
        self._spark_elev: collections.deque[dict[str, float]] = collections.deque(maxlen=180)
        self._alt_hist: collections.deque[tuple[float, float]] = collections.deque(maxlen=45)

        # Cumulative ride totals
        self.ride_seconds: int = 0
        self.total_kj: float = 0.0
        self.total_power_sum: float = 0.0
        self.total_hr_sum: float = 0.0
        self.total_hr_count: int = 0
        self.draft_sum: float = 0.0
        self.draft_count: int = 0
        self.max_draft: int = 0
        self._rolling_30: collections.deque[float] = collections.deque(maxlen=30)
        self._np_pow4_sum: float = 0.0
        self._np_count: int = 0
        self._zone_seconds: list[int] = [0, 0, 0, 0, 0, 0]
        self._mmp_best: dict[int, float] = {d: 0.0 for d in MMP_DURATIONS}

        # Event ranking & social feed
        self._event_position: int = 0
        self._event_total_riders: int = 0
        self._gap_to_leader_s: float = 0.0
        self._event_ts: float = 0.0
        self._feed: collections.deque[dict[str, Any]] = collections.deque(maxlen=40)

        # Laps
        self._laps: list[LapRecord] = [LapRecord(index=1, start_ts=time.time())]
        self._last_tick_ts: float = 0.0

    def update_config(self, cfg: dict[str, Any]) -> None:
        self.ftp = float(cfg.get("ftp", self.ftp) or 250)
        self.weight_kg = float(cfg.get("weight_kg", self.weight_kg) or 75.0)
        self.cp = float(cfg.get("cp", self.ftp) or self.ftp)
        new_wp = float(cfg.get("w_prime", self.w_prime) or 20000)
        if new_wp != self.w_prime and self.w_prime > 0:
            ratio = self.w_bal / self.w_prime
            self.w_prime = new_wp
            self.w_bal = max(0.0, min(self.w_prime, ratio * self.w_prime))

    def ingest_local(self, sample: LocalTelemetry) -> None:
        now = sample.ts or time.time()
        if sample.power is not None:
            self._local_power = max(0, int(sample.power))
            self._local_power_ts = now
        if sample.cadence is not None:
            self._local_cadence = max(0, int(sample.cadence))
            self._local_cadence_ts = now
        if sample.hr is not None:
            self._local_hr = max(0, int(sample.hr))
            self._local_hr_ts = now
        if sample.speed_kmh is not None:
            self._local_speed_kmh = max(0.0, float(sample.speed_kmh))
            self._local_speed_ts = now

    def ingest_relay_self(self, state: PlayerState, now: float | None = None) -> None:
        ts = now if now is not None else time.time()
        alt_m = state.z / 100.0
        if self._prev_alt is not None and self._prev_dist is not None:
            dd = state.distance - self._prev_dist
            if dd >= 2.0:
                da = alt_m - self._prev_alt
                raw_grade = max(-25.0, min(25.0, (da / dd) * 100.0))
                self._grade_pct = 0.7 * self._grade_pct + 0.3 * raw_grade
                self._prev_alt = alt_m
                self._prev_dist = float(state.distance)
        else:
            self._prev_alt = alt_m
            self._prev_dist = float(state.distance)

        self._relay_state = state
        self._relay_ts = ts

    def ingest_event_positions(self, ep: EventPositions, now: float | None = None) -> None:
        self._event_position = int(ep.position)
        self._event_total_riders = int(ep.active_athlete_count)
        self._gap_to_leader_s = round(ep.watching_time_gap_to_leader_ms / 1000.0, 1)
        self._event_ts = now if now is not None else time.time()

    def ingest_world_event(self, ev: dict[str, Any], self_id: int | None = None) -> None:
        item = dict(ev)
        item.setdefault("ts", round(time.time(), 1))
        if item.get("type") == "rideon" and self_id is not None:
            item["is_to_self"] = int(item.get("to_id") or 0) == int(self_id)
        else:
            item["is_to_self"] = False
        self._feed.append(item)

    def _current_fused(self, now: float) -> tuple[int, int, int, float, int, float, int]:
        """Return (power, hr, cadence, speed_kmh, draft, altitude_m, distance_m)."""
        relay = self._relay_state if (now - self._relay_ts) <= 8.0 else None

        power = (
            self._local_power
            if (self._local_power is not None and (now - self._local_power_ts) <= 3.5)
            else (relay.power if relay else 0)
        )
        hr = (
            self._local_hr
            if (self._local_hr is not None and (now - self._local_hr_ts) <= 5.0)
            else (relay.heartrate if relay else 0)
        )
        cadence = (
            self._local_cadence
            if (self._local_cadence is not None and (now - self._local_cadence_ts) <= 3.5)
            else (relay.cadence if relay else 0)
        )
        speed_kmh = (
            relay.speed_kmh
            if relay
            else (
                self._local_speed_kmh
                if (self._local_speed_kmh is not None and (now - self._local_speed_ts) <= 4.0)
                else 0.0
            )
        )
        draft = relay.draft if relay else 0
        altitude_m = (relay.z / 100.0) if relay else 0.0
        distance_m = relay.distance if relay else 0
        return int(power), int(hr), int(cadence), float(speed_kmh), int(draft), float(altitude_m), int(distance_m)

    def tick_1hz(self, now: float | None = None) -> None:
        """Advance metrics by 1 second (call once per second)."""
        ts = now if now is not None else time.time()
        dt = 1.0 if self._last_tick_ts <= 0 else max(0.2, min(5.0, ts - self._last_tick_ts))
        self._last_tick_ts = ts

        power, hr, cadence, speed_kmh, draft, alt_m, dist_m = self._current_fused(ts)
        has_active_data = (
            (ts - self._local_power_ts <= 5.0)
            or (ts - self._local_hr_ts <= 5.0)
            or (ts - self._relay_ts <= 8.0)
        )

        wbal_pct_now = (self.w_bal / self.w_prime) * 100.0 if self.w_prime > 0 else 100.0
        self._spark_power.append(power)
        self._spark_hr.append(hr)
        self._spark_cad.append(cadence)
        self._spark_draft.append(draft)
        self._spark_wbal.append(round(wbal_pct_now, 1))
        if ts - self._relay_ts <= 8.0:
            self._spark_elev.append({
                "d": round(dist_m / 1000.0, 3),
                "a": round(alt_m, 1),
                "g": round(self._grade_pct, 1),
            })
            self._alt_hist.append((ts, alt_m))
            while len(self._alt_hist) > 2 and (ts - self._alt_hist[0][0]) > 30.0:
                self._alt_hist.popleft()

        if not has_active_data:
            return

        self.ride_seconds += 1
        self._power_hist.append(float(power))
        self._hr_hist.append(hr)
        self._cad_hist.append(cadence)
        self.total_power_sum += power
        self.total_kj += (power * dt) / 1000.0

        if ts - self._relay_ts <= 8.0:
            self.draft_sum += draft
            self.draft_count += 1
            if draft > self.max_draft:
                self.max_draft = draft

        if hr > 0:
            self.total_hr_sum += hr
            self.total_hr_count += 1

        self._rolling_30.append(float(power))
        avg30 = sum(self._rolling_30) / len(self._rolling_30)
        self._np_pow4_sum += avg30 ** 4
        self._np_count += 1

        z = power_zone(power, self.ftp)
        self._zone_seconds[z - 1] += 1

        # Skiba differential W'bal model
        if power > self.cp:
            self.w_bal = max(0.0, self.w_bal - (power - self.cp) * dt)
        else:
            d_cp = max(0.0, self.cp - power)
            tau = 546.0 * math.exp(-0.01 * d_cp) + 316.0
            self.w_bal = min(
                self.w_prime,
                self.w_prime - (self.w_prime - self.w_bal) * math.exp(-dt / max(1.0, tau)),
            )

        # Update peak power curve (MMP)
        hist_len = len(self._power_hist)
        for dur in MMP_DURATIONS:
            if hist_len >= dur:
                avg_d = sum(list(self._power_hist)[-dur:]) / dur
                if avg_d > self._mmp_best[dur]:
                    self._mmp_best[dur] = avg_d

        self._laps[-1].add_sample(float(power), hr, cadence)

    def trigger_lap(self) -> dict[str, Any]:
        new_idx = len(self._laps) + 1
        lap = LapRecord(index=new_idx, start_ts=time.time())
        self._laps.append(lap)
        return lap.to_dict(self.weight_kg)

    def _window_avg(self, n: int) -> float:
        if not self._power_hist:
            return 0.0
        items = list(self._power_hist)[-n:]
        return sum(items) / len(items)

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        ts = now if now is not None else time.time()
        power, hr, cadence, speed_kmh, draft, altitude_m, distance_m = self._current_fused(ts)

        p3 = self._window_avg(3) if self._power_hist else float(power)
        p10 = self._window_avg(10) if self._power_hist else float(power)
        p30 = self._window_avg(30) if self._power_hist else float(power)
        p60 = self._window_avg(60) if self._power_hist else float(power)
        p300 = self._window_avg(300) if self._power_hist else float(power)
        p1200 = self._window_avg(1200) if self._power_hist else float(power)

        avg_power = (self.total_power_sum / self.ride_seconds) if self.ride_seconds > 0 else 0.0
        np_w = (self._np_pow4_sum / self._np_count) ** 0.25 if self._np_count > 0 else avg_power
        if_val = (np_w / self.ftp) if self.ftp > 0 else 0.0
        vi_val = (np_w / avg_power) if avg_power > 0 else 1.0
        tss = ((self.ride_seconds * np_w * if_val) / (self.ftp * 3600.0)) * 100.0 if self.ftp > 0 else 0.0
        avg_hr = (self.total_hr_sum / self.total_hr_count) if self.total_hr_count > 0 else 0.0
        ef = (np_w / avg_hr) if avg_hr > 0 else 0.0

        vam = 0
        if len(self._alt_hist) >= 2:
            dt_alt = self._alt_hist[-1][0] - self._alt_hist[0][0]
            if dt_alt >= 5.0:
                vam = max(0, round(((self._alt_hist[-1][1] - self._alt_hist[0][1]) / dt_alt) * 3600.0))

        avg_draft = (self.draft_sum / self.draft_count) if self.draft_count > 0 else 0.0
        zone_tot = sum(self._zone_seconds)
        zone_pcts = [round((z / zone_tot) * 100.0, 1) if zone_tot > 0 else 0.0 for z in self._zone_seconds]

        w_bal_pct = (self.w_bal / self.w_prime) * 100.0 if self.w_prime > 0 else 100.0
        relay = self._relay_state if (ts - self._relay_ts) <= 8.0 else None
        event_fresh = (ts - self._event_ts) <= 20.0

        return {
            "rider": {
                "id": relay.athlete_id if relay else None,
                "world": WORLD_NAMES.get(relay.course_id, f"World {relay.course_id}") if relay else None,
                "course_id": relay.course_id if relay else None,
                "event_subgroup_id": relay.event_subgroup_id if relay else 0,
                "ftp": round(self.ftp),
                "weight_kg": round(self.weight_kg, 1),
                "cp": round(self.cp),
                "w_prime": round(self.w_prime),
            },
            "metrics": {
                "power": power,
                "power_3s": round(p3),
                "power_10s": round(p10),
                "power_30s": round(p30),
                "power_1m": round(p60),
                "power_5m": round(p300),
                "power_20m": round(p1200),
                "avg_power": round(avg_power),
                "wkg": round(power / self.weight_kg, 2) if self.weight_kg > 0 else 0.0,
                "wkg_3s": round(p3 / self.weight_kg, 2) if self.weight_kg > 0 else 0.0,
                "zone": power_zone(p3, self.ftp),
                "np": round(np_w),
                "if": round(if_val, 2),
                "vi": round(vi_val, 2),
                "tss": round(tss, 1),
                "kj": round(self.total_kj, 1),
                "kcal": round(self.total_kj),
                "ef": round(ef, 2),
                "w_bal_j": round(self.w_bal),
                "w_bal_pct": round(w_bal_pct, 1),
                "hr": hr,
                "avg_hr": round(avg_hr),
                "cadence": cadence,
                "speed_kmh": round(speed_kmh, 1),
                "grade_pct": round(self._grade_pct, 1),
                "altitude_m": round(altitude_m, 1),
                "climbing_m": relay.climbing if relay else 0,
                "vam": vam,
                "distance_km": round(distance_m / 1000.0, 2),
                "draft": draft,
                "avg_draft": round(avg_draft, 1),
                "max_draft": self.max_draft,
                "rideons": relay.rideons if relay else 0,
                "active_powerup": relay.active_powerup if relay else None,
                "event_position": self._event_position if event_fresh else 0,
                "event_total_riders": self._event_total_riders if event_fresh else 0,
                "gap_to_leader_s": self._gap_to_leader_s if event_fresh else 0.0,
                "ride_seconds": self.ride_seconds,
                "zone_seconds": list(self._zone_seconds),
                "zone_pcts": zone_pcts,
                "mmp": {str(k): round(v) for k, v in self._mmp_best.items()},
                "sparkline": {
                    "power": list(self._spark_power),
                    "hr": list(self._spark_hr),
                    "cadence": list(self._spark_cad),
                    "draft": list(self._spark_draft),
                    "w_bal_pct": list(self._spark_wbal),
                    "elevation": list(self._spark_elev),
                },
                "current_lap": self._laps[-1].to_dict(self.weight_kg),
                "laps": [lap.to_dict(self.weight_kg) for lap in self._laps[-6:]],
            },
            "feed": list(self._feed)[-15:],
        }
