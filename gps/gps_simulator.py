"""Simulated GPS receiver: manual position, heading drift or waypoint route playback, signal loss, TTFF.

`true` position is physics (it keeps moving even when the receiver has no fix). The reported fix
is what a receiver would say: absent without a lock, noisy with one, refreshed every `interval_s`.
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from core.geo import bearing_deg, destination_point, haversine_m
from .gps_interface import NO_FIX, GpsFix, GpsSource

MODES = ("stationary", "route", "heading")
REPEATS = ("loop", "pingpong", "once")


@dataclass
class Route:
    name: str
    waypoints: list[tuple[float, float]]
    repeat: str = "loop"
    speed_kmh: float = 30.0

    @classmethod
    def from_dict(cls, name: str, d: dict) -> "Route":
        wps = [(float(a), float(b)) for a, b in d["waypoints"]]
        if len(wps) < 2:
            raise ValueError(f"route {name!r} needs at least 2 waypoints")
        for lat, lon in wps:
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError(f"route {name!r} has an invalid coordinate")
        repeat = d.get("repeat", "loop")
        if repeat not in REPEATS:
            raise ValueError(f"route {name!r}: repeat must be one of {REPEATS}")
        return cls(name, wps, repeat, float(d.get("speed_kmh", 30.0)))


def load_routes(path: Path) -> dict[str, Route]:
    """Read config/routes.json. Bad entries are skipped; the file's problems are raised as ValueError."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {name: Route.from_dict(name, d) for name, d in raw.items()}


class SimulatedGps(GpsSource):
    name = "Simulated"

    def __init__(self, lat: float, lon: float, *, altitude_m: float = 0.0, satellites: int = 8, hdop: float = 1.2,
                 speed_kmh: float = 0.0, mode: str = "stationary", route: Optional[Route] = None, course_deg: float = 90.0,
                 interval_s: float = 1.0, ttff_s: float = 2.0, reacquire_s: float = 1.0, noise_m: float = 1.0,
                 seed: Optional[int] = None, utc_clock: Optional[Callable[[], datetime]] = None) -> None:
        self.true_lat, self.true_lon = float(lat), float(lon)
        self.altitude_m, self.satellites, self.hdop = altitude_m, int(satellites), float(hdop)
        self.speed_kmh = float(speed_kmh)
        self.course_deg = float(course_deg)
        self.interval_s, self.ttff_s, self.reacquire_s, self.noise_m = float(interval_s), ttff_s, reacquire_s, noise_m
        self.rng = random.Random(seed)
        self.utc_clock = utc_clock or (lambda: datetime.now(timezone.utc))
        self.mode = "stationary"
        self.route: Optional[Route] = None
        self._idx, self._dir, self._done = 1, 1, False
        self._enabled = True
        self.signal_lost = False
        self._lock_s = 1e9      # seconds of continuous signal; warm start = already locked
        self._need_s = 0.0      # lock time required before the fix becomes valid
        self._acc = 0.0
        self.moving = False
        self._fix: GpsFix = NO_FIX
        if mode == "route" and route:
            self.set_route(route)
        else:
            self.set_mode(mode if mode in MODES and mode != "route" else "stationary")
        self._refresh(force=True)

    # ---- configuration ---------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, on: bool) -> None:
        on = bool(on)
        if on and not self._enabled:
            self._lock_s, self._need_s = 0.0, self.ttff_s  # cold start
        self._enabled = on
        self._refresh(force=True)

    def set_signal_lost(self, lost: bool) -> None:
        if lost and not self.signal_lost:
            self._lock_s, self._need_s = 0.0, self.reacquire_s
        self.signal_lost = bool(lost)
        self._refresh(force=True)

    def set_mode(self, mode: str, course_deg: Optional[float] = None) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown GPS mode {mode!r}")
        if mode == "route" and self.route is None:
            raise ValueError("no route selected")
        self.mode = mode
        if course_deg is not None:
            self.course_deg = float(course_deg) % 360.0

    def set_route(self, route: Route, start_at_first: bool = True) -> None:
        self.route, self.mode, self._idx, self._dir, self._done = route, "route", 1, 1, False
        if start_at_first:
            self.true_lat, self.true_lon = route.waypoints[0]
        self.speed_kmh = route.speed_kmh
        self._refresh(force=True)

    def set_position(self, lat: float, lon: float) -> None:
        """Manual position (teleport). Switches to stationary mode."""
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("coordinate out of range")
        self.true_lat, self.true_lon, self.mode = float(lat), float(lon), "stationary"
        self._refresh(force=True)

    def describe(self) -> str:
        if self.mode == "route" and self.route:
            return f"{self.name} \u00b7 route {self.route.name}"
        return f"{self.name} \u00b7 {self.mode}"

    @property
    def true_position(self) -> tuple[float, float]:
        return self.true_lat, self.true_lon

    # ---- time ------------------------------------------------------------
    @property
    def fix(self) -> GpsFix:
        return self._fix

    def update(self, dt: float) -> None:
        self._move(dt)
        if self._enabled and not self.signal_lost:
            self._lock_s += dt
        self._acc += dt
        self._refresh()

    def _has_lock(self) -> bool:
        return self._enabled and not self.signal_lost and self._lock_s >= self._need_s

    def _refresh(self, force: bool = False) -> None:
        if not self._has_lock():
            self._fix, self._acc = NO_FIX, self.interval_s  # sample immediately once lock returns
            return
        if not force and self._acc < self.interval_s and self._fix.valid:
            return
        self._acc = 0.0
        sigma = self.noise_m * self.hdop
        dn, de = self.rng.gauss(0, sigma), self.rng.gauss(0, sigma)
        lat = self.true_lat + dn / 111320.0
        lon = self.true_lon + de / (111320.0 * max(0.01, math.cos(math.radians(self.true_lat))))
        self._fix = GpsFix(True, lat, lon, self.altitude_m, self.speed_kmh if self.moving else 0.0,
                           self.course_deg if self.moving else None, self.satellites, self.hdop, self.utc_clock())

    # ---- movement ----------------------------------------------------------
    def _move(self, dt: float) -> None:
        self.moving = False
        dist = self.speed_kmh / 3.6 * dt
        if dist <= 0 or self.mode == "stationary":
            return
        if self.mode == "heading":
            self.true_lat, self.true_lon = destination_point(self.true_lat, self.true_lon, self.course_deg, dist)
            self.moving = True
        elif self.mode == "route" and self.route and not self._done:
            self._advance_route(dist)

    def _target(self) -> Optional[tuple[float, float]]:
        return None if self._done or not self.route else self.route.waypoints[self._idx]

    def _next_waypoint(self) -> None:
        n, rep = len(self.route.waypoints), self.route.repeat  # type: ignore[union-attr]
        if rep == "loop":
            self._idx = (self._idx + 1) % n
        elif rep == "pingpong":
            nxt = self._idx + self._dir
            if not 0 <= nxt < n:
                self._dir = -self._dir
                nxt = self._idx + self._dir
            self._idx = nxt
        else:
            self._idx += 1
            if self._idx >= n:
                self._done = True
                self._idx = n - 1

    def _advance_route(self, dist: float) -> None:
        for _ in range(4 * len(self.route.waypoints) + 4):  # type: ignore[union-attr]
            tgt = self._target()
            if tgt is None or dist <= 0:
                break
            d = haversine_m(self.true_lat, self.true_lon, *tgt)
            if d > 1e-6:
                self.course_deg = bearing_deg(self.true_lat, self.true_lon, *tgt)
                self.moving = True
            if d <= dist:
                self.true_lat, self.true_lon = tgt
                dist -= d
                self._next_waypoint()
            else:
                self.true_lat, self.true_lon = destination_point(self.true_lat, self.true_lon, self.course_deg, dist)
                dist = 0
