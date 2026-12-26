"""Geographic helpers: Web Mercator (EPSG:3857) math, XYZ/TMS tiles, distance, bearing.

Pure Python, no pygame dependency, so it is reusable by the map builder and tests.
"""
from __future__ import annotations

import math

TILE_SIZE = 256
MAX_LAT = 85.0511287798  # Web Mercator latitude limit
EARTH_RADIUS_M = 6371008.8


def world_size(zoom: int) -> int:
    """Width/height in pixels of the whole world at a zoom level."""
    return TILE_SIZE * (1 << zoom)


def latlon_to_world_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    n = world_size(zoom)
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def world_px_to_latlon(x: float, y: float, zoom: int) -> tuple[float, float]:
    n = world_size(zoom)
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def latlon_to_tile(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    """XYZ tile (x, y) containing a coordinate."""
    x, y = latlon_to_world_px(lat, lon, zoom)
    n = 1 << zoom
    return min(n - 1, max(0, int(x // TILE_SIZE))), min(n - 1, max(0, int(y // TILE_SIZE)))


def tms_to_xyz_y(y: int, zoom: int) -> int:
    """MBTiles stores TMS rows (origin bottom-left); XYZ origin is top-left."""
    return (1 << zoom) - 1 - y


xyz_to_tms_y = tms_to_xyz_y  # the flip is its own inverse


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial great-circle bearing from point 1 to point 2, 0..360 (0 = north)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


_POINTS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def compass_point(deg: float) -> str:
    return _POINTS[int(((deg % 360) + 22.5) // 45) % 8]


def format_distance(m: float) -> str:
    if m < 1000:
        return f"{m:.0f} m"
    if m < 10000:
        return f"{m / 1000:.2f} km"
    return f"{m / 1000:.1f} km"


def destination_point(lat: float, lon: float, bearing: float, dist_m: float) -> tuple[float, float]:
    """Point reached by travelling dist_m from (lat, lon) along an initial bearing (degrees)."""
    d = dist_m / EARTH_RADIUS_M
    b, p1, l1 = math.radians(bearing), math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540.0) % 360.0 - 180.0
