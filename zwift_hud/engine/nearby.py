"""Nearby rider tracker, signed gap calculation, and peloton/group clustering."""

from __future__ import annotations

import collections
import math
import re
import time
from dataclasses import dataclass
from typing import Any

from zwift_hud.engine.metrics import power_zone
from zwift_hud.proto import PlayerState

COUNTRY_CODES: dict[int, str] = {
    36: "AUS",
    56: "BEL",
    76: "BRA",
    100: "BGR",
    124: "CAN",
    158: "TWN",
    208: "DNK",
    250: "FRA",
    276: "DEU",
    372: "IRL",
    380: "ITA",
    392: "JPN",
    410: "KOR",
    528: "NLD",
    578: "NOR",
    616: "POL",
    620: "PRT",
    705: "SVN",
    724: "ESP",
    752: "SWE",
    756: "CHE",
    784: "ARE",
    826: "GBR",
    840: "USA",
}


def format_country(code: int | str) -> str:
    if isinstance(code, str):
        return code[:3].upper()
    return COUNTRY_CODES.get(int(code), "")


_BRACKET_TAG_RE = re.compile(r"\s*[\[\(\<].*?[\]\)\>]")
_WORD_RE = re.compile(r"[A-Za-z0-9]+")


def rider_initials(name: str) -> str:
    """Return 2-character initials for a rider name, ignoring club tags like [SDBC]."""
    cleaned = _BRACKET_TAG_RE.sub(" ", name or "")
    tokens = [t for t in _WORD_RE.findall(cleaned) if any(ch.isalpha() for ch in t)]
    if len(tokens) >= 2:
        return (tokens[0][0] + tokens[-1][0]).upper()
    if len(tokens) == 1:
        return tokens[0][:2].upper()
    return "?"


@dataclass
class TrackedRider:
    state: PlayerState
    seen_ts: float


class NearbyEngine:
    """Computes nearby riders sorted front-to-back and peloton group gaps."""

    def __init__(
        self,
        *,
        profile_cache,
        group_gap_threshold_s: float = 1.8,
        event_only: bool = False,
        stale_seconds: float = 12.0,
    ) -> None:
        self.profile_cache = profile_cache
        self.group_gap_threshold_s = float(group_gap_threshold_s)
        self.event_only = bool(event_only)
        self.stale_seconds = float(stale_seconds)

        self._riders: dict[int, TrackedRider] = {}
        self._self_id: int | None = None
        self._prev_self_pos: tuple[float, float] | None = None
        self._forward_vec: tuple[float, float] = (1.0, 0.0)
        # History of (ts, gap_s) per group key for closing/opening rate
        self._group_gap_hist: dict[str, collections.deque[tuple[float, float]]] = {}

    def update_config(self, cfg: dict[str, Any]) -> None:
        self.group_gap_threshold_s = float(cfg.get("group_gap_threshold_s", self.group_gap_threshold_s))
        self.event_only = bool(cfg.get("event_only", self.event_only))

    def ingest_states(self, states: list[PlayerState], self_id: int | None, now: float | None = None) -> None:
        ts = now if now is not None else time.time()
        if self_id is not None:
            self._self_id = int(self_id)

        for st in states:
            if st.just_watching and st.athlete_id != self._self_id:
                continue
            existing = self._riders.get(st.athlete_id)
            if existing is None or st.world_time >= existing.state.world_time:
                self._riders[st.athlete_id] = TrackedRider(state=st, seen_ts=ts)

            if self._self_id is not None and st.athlete_id == self._self_id:
                self._update_forward_vector(st)

        self._prune(ts)

    def _update_forward_vector(self, st: PlayerState) -> None:
        if self._prev_self_pos is not None:
            dx_m = (st.x - self._prev_self_pos[0]) / 100.0
            dy_m = (st.y - self._prev_self_pos[1]) / 100.0
            mag_m = math.hypot(dx_m, dy_m)
            if mag_m >= 0.4:
                self._forward_vec = (dx_m / mag_m, dy_m / mag_m)
                self._prev_self_pos = (st.x, st.y)
                return
        else:
            self._prev_self_pos = (st.x, st.y)

        # Fallback from Zwift heading if stationary
        if st.speed_kmh < 0.5 and st.raw_heading:
            rad = math.radians(st.heading_deg)
            self._forward_vec = (math.cos(rad), math.sin(rad))

    def _prune(self, now: float) -> None:
        cutoff = now - self.stale_seconds
        stale_ids = [aid for aid, tr in self._riders.items() if tr.seen_ts < cutoff]
        for aid in stale_ids:
            del self._riders[aid]

    def _signed_gap(self, rider: PlayerState, self_st: PlayerState) -> tuple[float, float]:
        """Return (gap_m, gap_s): negative means rider is AHEAD of self, positive means BEHIND."""
        if rider.athlete_id == self_st.athlete_id:
            return 0.0, 0.0

        dx_m = (rider.x - self_st.x) / 100.0
        dy_m = (rider.y - self_st.y) / 100.0
        ux, uy = self._forward_vec
        ahead_m = dx_m * ux + dy_m * uy
        lateral_m = abs(-dx_m * uy + dy_m * ux)

        # Reject far-off riders on unrelated branches (> 250m lateral unless huge pack)
        dist_2d_m = math.hypot(dx_m, dy_m)
        if dist_2d_m > 2500.0 or (lateral_m > 250.0 and abs(ahead_m) < lateral_m * 0.5):
            # Keep road_completion ordering fallback if on same road & direction
            if rider.road_id == self_st.road_id and rider.reverse == self_st.reverse and rider.road_id > 0:
                sign = -1.0 if rider.road_completion > self_st.road_completion else 1.0
                ahead_m = -sign * dist_2d_m
            else:
                ahead_m = dx_m * ux + dy_m * uy

        gap_m = -ahead_m
        avg_kmh = (self_st.speed_kmh + rider.speed_kmh) * 0.5
        if self_st.speed_kmh < 1.0 and rider.speed_kmh < 1.0:
            # Stationary in event start pen: use 10 m/s nominal pace so pen riders stay grouped
            pack_speed_mps = 10.0
        else:
            pack_speed_mps = max(2.5, avg_kmh / 3.6 if avg_kmh > 1.0 else 10.0)
        gap_s = gap_m / pack_speed_mps
        return gap_m, gap_s

    def _build_rider_entry(self, st: PlayerState, self_st: PlayerState, default_ftp: float) -> dict[str, Any]:
        prof = self.profile_cache.get(st.athlete_id) if self.profile_cache else None
        if prof:
            first = (prof.get("firstName") or "").strip()
            last = (prof.get("lastName") or "").strip()
            name = f"{first} {last}".strip() or f"Rider {st.athlete_id}"
            weight_kg = (float(prof.get("weight") or 75000)) / 1000.0
            if weight_kg <= 20.0:
                weight_kg = 75.0
            ftp = float(prof.get("ftp") or default_ftp or 250)
            country = format_country(prof.get("countryCode", 0))
        else:
            name = "You" if st.athlete_id == self_st.athlete_id else f"Rider {st.athlete_id}"
            weight_kg = 75.0
            ftp = float(default_ftp or 250)
            country = ""

        gap_m, gap_s = self._signed_gap(st, self_st)
        wkg = st.power / weight_kg if weight_kg > 0 else 0.0
        return {
            "id": st.athlete_id,
            "name": name,
            "country": country,
            "is_self": st.athlete_id == self_st.athlete_id,
            "watts": int(st.power),
            "wkg": round(wkg, 2),
            "hr": int(st.heartrate),
            "cadence": int(st.cadence),
            "speed_kmh": round(st.speed_kmh, 1),
            "draft": int(st.draft),
            "gap_m": round(gap_m, 1),
            "gap_s": round(gap_s, 1),
            "zone": power_zone(st.power, ftp),
            "surging": wkg >= 5.0,
            "event_subgroup_id": int(st.event_subgroup_id),
            "active_powerup": st.active_powerup,
        }

    def snapshot(
        self,
        *,
        default_ftp: float = 250.0,
        window_each_side: int = 8,
        now: float | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return (nearby_window, groups_list)."""
        ts = now if now is not None else time.time()
        self._prune(ts)

        if self._self_id is None or self._self_id not in self._riders:
            return [], []

        self_st = self._riders[self._self_id].state
        self_event = int(self_st.event_subgroup_id)

        entries: list[dict[str, Any]] = []
        for tr in self._riders.values():
            st = tr.state
            if self_st.course_id > 0 and st.course_id > 0 and st.course_id != self_st.course_id:
                continue
            if self.event_only and self_event > 0 and st.event_subgroup_id != self_event:
                continue
            entries.append(self._build_rider_entry(st, self_st, default_ftp))

        entries.sort(key=lambda r: (r["gap_s"], r["gap_m"], 0 if r["is_self"] else 1))
        if not entries:
            return [], []

        groups = self._cluster_groups(entries, ts)

        self_idx = next((i for i, r in enumerate(entries) if r["is_self"]), 0)
        lo = max(0, self_idx - window_each_side)
        hi = min(len(entries), self_idx + window_each_side + 1)
        return entries[lo:hi], groups

    def _cluster_groups(self, sorted_entries: list[dict[str, Any]], ts: float) -> list[dict[str, Any]]:
        clusters: list[list[dict[str, Any]]] = [[sorted_entries[0]]]
        for r in sorted_entries[1:]:
            if (r["gap_s"] - clusters[-1][-1]["gap_s"]) > self.group_gap_threshold_s:
                clusters.append([r])
            else:
                clusters[-1].append(r)

        self_cluster_idx = next(
            (idx for idx, cl in enumerate(clusters) if any(r["is_self"] for r in cl)),
            0,
        )

        out: list[dict[str, Any]] = []
        for idx, cl in enumerate(clusters):
            is_self_group = idx == self_cluster_idx
            rel_idx = idx - self_cluster_idx
            if is_self_group:
                label = "Your Group"
                gap_s = 0.0
                gap_m = 0.0
                key = "self"
            elif rel_idx < 0:
                ahead_rank = -rel_idx
                label = "Breakaway" if idx == 0 else f"Ahead {ahead_rank}"
                # Closest (tail) rider of an ahead group defines the gap to bridge
                gap_s = cl[-1]["gap_s"]
                gap_m = cl[-1]["gap_m"]
                key = f"ahead_{ahead_rank}"
            else:
                label = f"Chase {rel_idx}"
                # Closest (lead) rider of a chase group defines the gap behind
                gap_s = cl[0]["gap_s"]
                gap_m = cl[0]["gap_m"]
                key = f"chase_{rel_idx}"

            gap_delta_s = self._update_gap_delta(key, ts, abs(gap_s)) if not is_self_group else 0.0
            n = len(cl)
            avg_watts = sum(r["watts"] for r in cl) / n
            avg_wkg = sum(r["wkg"] for r in cl) / n
            avg_spd = sum(r["speed_kmh"] for r in cl) / n

            out.append({
                "label": label,
                "is_self_group": is_self_group,
                "position_rel": rel_idx,
                "size": n,
                "gap_s": round(gap_s, 1),
                "gap_m": round(gap_m, 1),
                "gap_delta_s": round(gap_delta_s, 1),
                "avg_watts": round(avg_watts),
                "avg_wkg": round(avg_wkg, 2),
                "avg_speed_kmh": round(avg_spd, 1),
                "leader_name": cl[0]["name"],
                "initials": rider_initials(cl[0]["name"]),
            })

        return out

    def _update_gap_delta(self, key: str, ts: float, abs_gap_s: float) -> float:
        """Return change in absolute gap over ~8s (negative = closing, positive = opening)."""
        hist = self._group_gap_hist.setdefault(key, collections.deque(maxlen=20))
        hist.append((ts, abs_gap_s))
        cutoff = ts - 12.0
        while len(hist) > 2 and hist[0][0] < cutoff:
            hist.popleft()
        if len(hist) < 2:
            return 0.0
        return abs_gap_s - hist[0][1]
