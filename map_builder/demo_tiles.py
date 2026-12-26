"""Create a DEMO MBTiles: a labelled lat/lon graticule over Odisha. It is NOT map data.

Purpose: lets the simulator's tile engine, panning/zooming and marker alignment be tested without
the real OpenStreetMap build. Every tile says "DEMO NOT OSM DATA". Standard library only.
Usage:  python -m map_builder.demo_tiles [--out maps/desktop/demo.mbtiles] [--zmax 10]"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from .pngutil import encode_rgb
from .tilemath import ODISHA_BBOX, TILE_SIZE, tile_bounds, tile_range, tms_row, world_px

# 3x5 pixel font: digits, a few symbols and the letters needed for the watermark
_G = {
    "0": "111101101101111", "1": "010110010010111", "2": "111001111100111", "3": "111001111001111", "4": "101101111001001",
    "5": "111100111001111", "6": "111100111101111", "7": "111001001001001", "8": "111101111101111", "9": "111101111001111",
    ".": "000000000000010", "-": "000000111000000", "/": "001001010100100", " ": "000000000000000",
    "D": "110101101101110", "E": "111100110100111", "M": "101111111101101", "O": "111101101101111",
    "N": "110101101101101", "T": "111010010010010", "S": "111100111001111", "A": "010101111101101",
}
BG, GRID_MINOR, GRID_MAJOR, TEXT, BORDER = (236, 240, 232), (196, 206, 192), (150, 168, 146), (60, 70, 58), (208, 214, 204)


class Canvas:
    def __init__(self) -> None:
        self.w = self.h = TILE_SIZE
        self.buf = bytearray(BG * (self.w * self.h))

    def px(self, x: int, y: int, c: tuple) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.buf[i:i + 3] = bytes(c)

    def hline(self, y: int, c: tuple, x0: int = 0, x1: int = TILE_SIZE - 1) -> None:
        for x in range(x0, x1 + 1):
            self.px(x, y, c)

    def vline(self, x: int, c: tuple, y0: int = 0, y1: int = TILE_SIZE - 1) -> None:
        for y in range(y0, y1 + 1):
            self.px(x, y, c)

    def text(self, x: int, y: int, s: str, c: tuple = TEXT, scale: int = 2) -> None:
        for ch in s:
            bits = _G.get(ch.upper(), _G[" "])
            for r in range(5):
                for k in range(3):
                    if bits[r * 3 + k] == "1":
                        for dy in range(scale):
                            for dx in range(scale):
                                self.px(x + k * scale + dx, y + r * scale + dy, c)
            x += 4 * scale


def _spacing(z: int) -> float:
    return 2.0 if z <= 6 else 1.0 if z <= 8 else 0.5 if z == 9 else 0.25 if z == 10 else 0.1


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if abs(v - round(v)) > 1e-9 else f"{v:.0f}"


def render_tile(z: int, x: int, y: int) -> bytes:
    cv = Canvas()
    cv.hline(0, BORDER), cv.vline(0, BORDER)
    w, s, e, n = tile_bounds(z, x, y)
    step = _spacing(z)
    from math import ceil, floor
    k = ceil(w / step - 1e-9)
    while k * step <= e + 1e-9:                       # meridians (longitude lines)
        lon = k * step
        px = int(round(world_px(0, lon, z)[0] - x * TILE_SIZE))
        major = abs(lon - round(lon)) < 1e-9
        cv.vline(px, GRID_MAJOR if major else GRID_MINOR)
        cv.text(px + 3, TILE_SIZE - 14, _fmt(lon), TEXT, 1 if z < 9 else 2)
        k += 1
    k = ceil(s / step - 1e-9)
    while k * step <= n + 1e-9:                       # parallels (latitude lines)
        lat = k * step
        py = int(round(world_px(lat, 0, z)[1] - y * TILE_SIZE))
        major = abs(lat - round(lat)) < 1e-9
        cv.hline(py, GRID_MAJOR if major else GRID_MINOR)
        cv.text(3, py - 12 if py > 14 else py + 3, _fmt(lat), TEXT, 1 if z < 9 else 2)
        k += 1
    cv.text(4, 4, f"{z}/{x}/{y}", TEXT, 1)
    cv.text(TILE_SIZE - 4 - 17 * 4, 4, "DEMO NOT OSM DATA", (170, 60, 50), 1)
    return encode_rgb(TILE_SIZE, TILE_SIZE, bytes(cv.buf))


def build(out: Path, zmin: int = 5, zmax: int = 10, bbox=ODISHA_BBOX) -> int:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    db = sqlite3.connect(out)
    db.executescript("CREATE TABLE metadata (name TEXT, value TEXT);"
                     "CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);"
                     "CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);")
    w, s, e, n = bbox
    meta = {"name": "DEMO graticule (not OSM data)", "type": "baselayer", "version": "1", "format": "png",
            "description": "Lat/lon grid for testing the tile engine. Not a map.", "bounds": f"{w},{s},{e},{n}",
            "center": f"{(w + e) / 2},{(s + n) / 2},{zmin}", "minzoom": str(zmin), "maxzoom": str(zmax),
            "attribution": "Demo grid - not map data", "demo": "1"}
    db.executemany("INSERT INTO metadata VALUES (?, ?)", meta.items())
    count = 0
    for z in range(zmin, zmax + 1):
        x0, x1, y0, y1 = tile_range(bbox, z)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                db.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)", (z, x, tms_row(y, z), render_tile(z, x, y)))
                count += 1
    db.commit()
    db.close()
    return count


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="maps/desktop/demo.mbtiles")
    ap.add_argument("--zmin", type=int, default=5)
    ap.add_argument("--zmax", type=int, default=10)
    a = ap.parse_args(argv)
    n = build(Path(a.out), a.zmin, a.zmax)
    print(f"Wrote {n} demo tiles to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
