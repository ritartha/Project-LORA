"""Verify an ESP32 tile folder (or an MBTiles file): missing tiles, invalid/corrupt PNGs, wrong dimensions,
out-of-range coordinates and unexpected files. Exit code 0 only when everything is sound.
Usage:  python -m map_builder.verify_tiles maps/esp32         [--fast] [--json report.json]
        python -m map_builder.verify_tiles maps/desktop/odisha.mbtiles"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .pngutil import check_png
from .tilemath import TILE_SIZE, tile_range


@dataclass
class Report:
    checked: int = 0
    issues: list[dict] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)

    def add(self, kind: str, where: str, detail: str = "") -> None:
        self.counts[kind] += 1
        self.issues.append({"kind": kind, "where": where, "detail": detail})

    @property
    def ok(self) -> bool:
        return not self.issues

    def summary(self) -> str:
        head = f"{self.checked} tiles checked: " + ("OK" if self.ok else f"{len(self.issues)} problem(s)")
        return head + ("" if self.ok else " - " + ", ".join(f"{k}={v}" for k, v in sorted(self.counts.items())))


def _check_image(rep: Report, where: str, data: bytes, full: bool) -> None:
    w, h, err = check_png(data, full)
    if err:
        rep.add("corrupt" if ("CRC" in err or "corrupt" in err or "truncated" in err or "missing IEND" in err or "image data" in err) else "invalid_png", where, err)
    elif (w, h) != (TILE_SIZE, TILE_SIZE):
        rep.add("bad_dimensions", where, f"{w}x{h}, expected {TILE_SIZE}x{TILE_SIZE}")


def verify_dir(root: Path, *, full: bool = True) -> Report:
    root = Path(root)
    rep = Report()
    meta_file = root / "metadata.json"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        zmin, zmax = int(meta["minzoom"]), int(meta["maxzoom"])
        bounds = meta.get("bounds")
        if bounds is not None:
            bounds = tuple(float(v) for v in bounds)
            if len(bounds) != 4 or not (-180 <= bounds[0] < bounds[2] <= 180 and -90 <= bounds[1] < bounds[3] <= 90):
                raise ValueError("bounds out of range")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        rep.add("metadata", str(meta_file), f"missing or invalid metadata.json ({exc})")
        return rep
    expected: set[tuple[int, int, int]] = set()
    if bounds:
        for z in range(zmin, zmax + 1):
            x0, x1, y0, y1 = tile_range(bounds, z)
            expected |= {(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)}
    found: set[tuple[int, int, int]] = set()
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.name != "metadata.json"):
        rel = path.relative_to(root).as_posix()
        m = re.fullmatch(r"(\d+)/(\d+)/(\d+)\.png", rel)
        if not m:
            rep.add("unexpected_file", rel, "does not match <zoom>/<x>/<y>.png")
            continue
        z, x, y = (int(g) for g in m.groups())
        if not (zmin <= z <= zmax):
            rep.add("bad_coordinates", rel, f"zoom {z} outside metadata range {zmin}-{zmax}")
            continue
        if not (x < (1 << z) and y < (1 << z)):
            rep.add("bad_coordinates", rel, f"x/y out of range for zoom {z} (0..{(1 << z) - 1})")
            continue
        found.add((z, x, y))
        rep.checked += 1
        _check_image(rep, rel, path.read_bytes(), full)
    for z, x, y in sorted(expected - found):
        rep.add("missing", f"{z}/{x}/{y}.png", "expected inside metadata bounds")
    return rep


def verify_mbtiles(path: Path, *, full: bool = True) -> Report:
    rep = Report()
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    meta = dict(db.execute("SELECT name, value FROM metadata").fetchall())
    try:
        zmin, zmax = int(meta["minzoom"]), int(meta["maxzoom"])
    except (KeyError, ValueError):
        rep.add("metadata", "metadata", "minzoom/maxzoom missing or invalid")
        return rep
    have: set[tuple[int, int, int]] = set()
    for z, x, row, data in db.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles ORDER BY 1,2,3"):
        n = 1 << z if 0 <= z <= 24 else 0
        y = n - 1 - row
        where = f"{z}/{x}/{y}"
        if not (zmin <= z <= zmax) or not (0 <= x < n and 0 <= y < n):
            rep.add("bad_coordinates", where, f"row/column out of range (zoom range {zmin}-{zmax})")
            continue
        have.add((z, x, y))
        rep.checked += 1
        _check_image(rep, where, bytes(data), full)
    try:
        b = tuple(float(v) for v in meta["bounds"].split(","))
        for z in range(zmin, zmax + 1):
            x0, x1, y0, y1 = tile_range(b, z)
            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    if (z, x, y) not in have:
                        rep.add("missing", f"{z}/{x}/{y}", "expected inside metadata bounds")
    except (KeyError, ValueError):
        rep.add("metadata", "bounds", "bounds missing or invalid - coverage not checked")
    db.close()
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", help="tile folder or .mbtiles file")
    ap.add_argument("--fast", action="store_true", help="header/structure checks only (skip CRC and pixel-data checks)")
    ap.add_argument("--json", help="write the full report to this file")
    ap.add_argument("--show", type=int, default=25, help="how many problems to print")
    a = ap.parse_args(argv)
    p = Path(a.path)
    try:
        rep = verify_mbtiles(p, full=not a.fast) if p.is_file() else verify_dir(p, full=not a.fast)
    except (OSError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}")
        return 2
    for i in rep.issues[:a.show]:
        print(f"  {i['kind']:<15} {i['where']}  {i['detail']}")
    if len(rep.issues) > a.show:
        print(f"  ... {len(rep.issues) - a.show} more")
    print(rep.summary())
    if a.json:
        Path(a.json).write_text(json.dumps({"checked": rep.checked, "ok": rep.ok, "counts": dict(rep.counts), "issues": rep.issues}, indent=1))
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main())
