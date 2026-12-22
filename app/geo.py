from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two WGS-84 coordinates in kilometers."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def initial_bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Initial compass bearing in degrees [0, 360) from point 1 to point 2."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lng2 - lng1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def bearing_diff_deg(b1: float, b2: float) -> float:
    """Smallest angular difference between two bearings in degrees [0, 180]."""
    diff = abs(b1 - b2) % 360.0
    return 360.0 - diff if diff > 180.0 else diff


def estimate_batch_detour_km(
    existing_pickup: Tuple[float, float],
    existing_dropoff: Tuple[float, float],
    new_pickup: Tuple[float, float],
    new_dropoff: Tuple[float, float],
) -> float:
    """Extra km incurred when chaining a second order onto an active order route."""
    direct = haversine_km(*existing_pickup, *existing_dropoff)
    option_a = (
        haversine_km(*existing_pickup, *new_pickup)
        + haversine_km(*new_pickup, *existing_dropoff)
        + haversine_km(*existing_dropoff, *new_dropoff)
    )
    option_b = (
        haversine_km(*existing_pickup, *new_pickup)
        + haversine_km(*new_pickup, *new_dropoff)
        + haversine_km(*new_dropoff, *existing_dropoff)
    )
    best_batched = min(option_a, option_b)
    return max(0.0, best_batched - direct)


@dataclass
class RiderLocationState:
    rider_id: str
    lat: float
    lng: float
    updated_at: float
    heading_deg: Optional[float] = None
    speed_kmh: Optional[float] = None
    cell: Tuple[int, int] = field(default=(0, 0))
    dirty: bool = True


class SpatialLocationStore:
    """High-throughput in-memory grid spatial index for rider locations.

    Provides O(1) writes per ping, O(k) radius queries over neighboring grid cells
    (with exact Haversine post-filtering), exponential moving average speed estimation,
    automatic offline detection after `offline_seconds`, and dirty-tracking for
    batched asynchronous persistence to the database.
    """

    def __init__(self, cell_size_deg: float = 0.01, offline_seconds: float = 60.0) -> None:
        # ~1.11 km per 0.01 deg latitude
        self.cell_size_deg = cell_size_deg
        self.offline_seconds = offline_seconds
        self._lock = threading.RLock()
        self._riders: Dict[str, RiderLocationState] = {}
        self._grid: Dict[Tuple[int, int], Set[str]] = {}
        self._total_pings: int = 0

    def _cell_for(self, lat: float, lng: float) -> Tuple[int, int]:
        return (int(math.floor(lat / self.cell_size_deg)), int(math.floor(lng / self.cell_size_deg)))

    def update(
        self,
        rider_id: str,
        lat: float,
        lng: float,
        ts: Optional[float] = None,
        speed_kmh: Optional[float] = None,
        heading_deg: Optional[float] = None,
    ) -> RiderLocationState:
        now = ts if ts is not None else time.time()
        new_cell = self._cell_for(lat, lng)

        with self._lock:
            self._total_pings += 1
            prev = self._riders.get(rider_id)
            computed_speed = speed_kmh
            computed_heading = heading_deg

            if prev is not None:
                dt = now - prev.updated_at
                if dt > 0.5:
                    dist_km = haversine_km(prev.lat, prev.lng, lat, lng)
                    if dist_km > 0.005:
                        inst_speed = (dist_km / dt) * 3600.0
                        if inst_speed <= 120.0:  # discard GPS teleports
                            if computed_speed is None:
                                if prev.speed_kmh is not None:
                                    computed_speed = 0.4 * inst_speed + 0.6 * prev.speed_kmh
                                else:
                                    computed_speed = inst_speed
                            if computed_heading is None:
                                computed_heading = initial_bearing_deg(prev.lat, prev.lng, lat, lng)
                    else:
                        if computed_speed is None:
                            computed_speed = prev.speed_kmh
                        if computed_heading is None:
                            computed_heading = prev.heading_deg
                else:
                    if computed_speed is None:
                        computed_speed = prev.speed_kmh
                    if computed_heading is None:
                        computed_heading = prev.heading_deg

                if prev.cell != new_cell:
                    old_bucket = self._grid.get(prev.cell)
                    if old_bucket is not None:
                        old_bucket.discard(rider_id)
                        if not old_bucket:
                            self._grid.pop(prev.cell, None)

            state = RiderLocationState(
                rider_id=rider_id,
                lat=lat,
                lng=lng,
                updated_at=now,
                heading_deg=computed_heading,
                speed_kmh=computed_speed,
                cell=new_cell,
                dirty=True,
            )
            self._riders[rider_id] = state
            self._grid.setdefault(new_cell, set()).add(rider_id)
            return state

    def get(self, rider_id: str, include_offline: bool = True, now: Optional[float] = None) -> Optional[RiderLocationState]:
        current = now if now is not None else time.time()
        with self._lock:
            state = self._riders.get(rider_id)
            if state is None:
                return None
            if not include_offline and (current - state.updated_at) > self.offline_seconds:
                return None
            return state

    def is_online(self, rider_id: str, now: Optional[float] = None) -> bool:
        return self.get(rider_id, include_offline=False, now=now) is not None

    def remove(self, rider_id: str) -> None:
        with self._lock:
            state = self._riders.pop(rider_id, None)
            if state is not None:
                bucket = self._grid.get(state.cell)
                if bucket is not None:
                    bucket.discard(rider_id)
                    if not bucket:
                        self._grid.pop(state.cell, None)

    def find_nearby(
        self,
        lat: float,
        lng: float,
        radius_km: float,
        now: Optional[float] = None,
        exclude_rider_ids: Optional[Set[str]] = None,
    ) -> List[Tuple[RiderLocationState, float]]:
        """Return online riders within `radius_km`, sorted ascending by distance (km)."""
        current = now if now is not None else time.time()
        lat_delta = radius_km / 110.574
        cos_lat = max(0.01, math.cos(math.radians(lat)))
        lng_delta = radius_km / (111.320 * cos_lat)

        min_cx = int(math.floor((lat - lat_delta) / self.cell_size_deg))
        max_cx = int(math.floor((lat + lat_delta) / self.cell_size_deg))
        min_cy = int(math.floor((lng - lng_delta) / self.cell_size_deg))
        max_cy = int(math.floor((lng + lng_delta) / self.cell_size_deg))

        results: List[Tuple[RiderLocationState, float]] = []
        excluded = exclude_rider_ids or set()

        with self._lock:
            for cx in range(min_cx, max_cx + 1):
                for cy in range(min_cy, max_cy + 1):
                    bucket = self._grid.get((cx, cy))
                    if not bucket:
                        continue
                    for rider_id in bucket:
                        if rider_id in excluded:
                            continue
                        state = self._riders.get(rider_id)
                        if state is None:
                            continue
                        if (current - state.updated_at) > self.offline_seconds:
                            continue
                        dist = haversine_km(lat, lng, state.lat, state.lng)
                        if dist <= radius_km:
                            results.append((state, dist))

        results.sort(key=lambda pair: pair[1])
        return results

    def drain_dirty(self) -> List[RiderLocationState]:
        """Collect updated rider states for batched asynchronous DB persistence."""
        with self._lock:
            dirty_states: List[RiderLocationState] = []
            for state in self._riders.values():
                if state.dirty:
                    dirty_states.append(
                        RiderLocationState(
                            rider_id=state.rider_id,
                            lat=state.lat,
                            lng=state.lng,
                            updated_at=state.updated_at,
                            heading_deg=state.heading_deg,
                            speed_kmh=state.speed_kmh,
                            cell=state.cell,
                            dirty=False,
                        )
                    )
                    state.dirty = False
            return dirty_states

    def find_newly_offline(self, now: Optional[float] = None) -> List[str]:
        """Return rider IDs whose last ping exceeded `offline_seconds`."""
        current = now if now is not None else time.time()
        with self._lock:
            return [
                rid
                for rid, state in self._riders.items()
                if (current - state.updated_at) > self.offline_seconds
            ]

    def stats(self, now: Optional[float] = None) -> dict[str, int]:
        current = now if now is not None else time.time()
        with self._lock:
            online = sum(1 for s in self._riders.values() if (current - s.updated_at) <= self.offline_seconds)
            return {
                "tracked_riders": len(self._riders),
                "online_riders": online,
                "offline_riders": len(self._riders) - online,
                "active_grid_cells": len(self._grid),
                "total_pings": self._total_pings,
            }

    def clear(self) -> None:
        with self._lock:
            self._riders.clear()
            self._grid.clear()
            self._total_pings = 0
