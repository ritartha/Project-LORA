"""Tile arithmetic for the map builder. Deliberately independent of the messenger application."""
from __future__ import annotations

import math

TILE_SIZE = 256
MAX_LAT = 85.0511287798
# Odisha, India (state extent with a small margin), lon/lat degrees: west, south, east, north
ODISHA_BBOX = (81.35, 17.76, 87.55, 22.59)


def world_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    n = TILE_SIZE * (1 << z)
    s = math.sin(math.radians(lat))
    return (lon + 180.0) / 360.0 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def tile_of(lat: float, lon: float, z: int) -> tuple[int, int]:
    x, y = world_px(lat, lon, z)
    n = 1 << z
    return min(n - 1, max(0, int(x // TILE_SIZE))), min(n - 1, max(0, int(y // TILE_SIZE)))


def tile_range(bbox: tuple[float, float, float, float], z: int) -> tuple[int, int, int, int]:
    """(x_min, x_max, y_min, y_max) of XYZ tiles that cover bbox = (west, south, east, north)."""
    w, s, e, n = bbox
    x0, y1 = tile_of(s, w, z)
    x1, y0 = tile_of(n, e, z)
    return x0, x1, y0, y1


def tile_count(bbox, zmin: int, zmax: int) -> dict[int, int]:
    out = {}
    for z in range(zmin, zmax + 1):
        x0, x1, y0, y1 = tile_range(bbox, z)
        out[z] = (x1 - x0 + 1) * (y1 - y0 + 1)
    return out


def tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """(west, south, east, north) of an XYZ tile."""
    n = 1 << z

    def lat(yy: float) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))
    return x / n * 360.0 - 180.0, lat(y + 1), (x + 1) / n * 360.0 - 180.0, lat(y)


def tms_row(y: int, z: int) -> int:
    return (1 << z) - 1 - y
