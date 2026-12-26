"""Export an MBTiles database to the ESP32 SD-card layout:  map/metadata.json + map/<z>/<x>/<y>.png (XYZ).

Every tile is validated before it is written (PNG integrity, 256x256, coordinate range); bad tiles are
skipped and reported, never copied. File names stay 8.3-compatible (digits + .png).
Optional --quantize converts to 8-bit palette PNGs (smaller, faster to decode on the ESP32; needs Pillow).
Usage:  python -m map_builder.export_esp32 maps/desktop/odisha.mbtiles maps/esp32"""
from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .pngutil import check_png
from .tilemath import TILE_SIZE

GENERATOR = "map_builder.export_esp32 1.0"


def _quantize(data: bytes) -> bytes:
    from PIL import Image  # optional dependency, imported only when asked for
    im = Image.open(io.BytesIO(data)).convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=True)
    return out.getvalue()


def export(mbtiles: Path, out_dir: Path, *, min_zoom: int | None = None, max_zoom: int | None = None,
           quantize: bool = False, overwrite: bool = False, log=print) -> dict:
    mbtiles, out_dir = Path(mbtiles), Path(out_dir)
    if not mbtiles.is_file():
        raise FileNotFoundError(f"{mbtiles} not found")
    if quantize:
        try:
            import PIL  # noqa: F401
        except ImportError:
            raise RuntimeError("--quantize needs Pillow: pip install pillow") from None
    db = sqlite3.connect(mbtiles.resolve().as_uri() + "?mode=ro", uri=True)
    meta = dict(db.execute("SELECT name, value FROM metadata").fetchall())
    fmt = meta.get("format", "png").lower()
    if fmt != "png":
        raise ValueError(f"only PNG MBTiles can be exported (this one is {fmt!r})")
    zmin = max(int(meta.get("minzoom", 0)), min_zoom if min_zoom is not None else 0)
    zmax = min(int(meta.get("maxzoom", 22)), max_zoom if max_zoom is not None else 22)
    stats = Counter()
    per_zoom: Counter = Counter()
    per_dir: Counter = Counter()
    problems: list[str] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    cur = db.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles WHERE zoom_level BETWEEN ? AND ? "
                     "ORDER BY zoom_level, tile_column, tile_row", (zmin, zmax))
    for z, x, row, data in cur:
        n = 1 << z
        y = n - 1 - row  # TMS -> XYZ
        label = f"{z}/{x}/{y}"
        if not (0 <= x < n and 0 <= y < n):
            stats["bad_coordinates"] += 1
            problems.append(f"{label}: coordinates outside the world at this zoom")
            continue
        data = bytes(data)
        w, h, err = check_png(data)
        if err or (w, h) != (TILE_SIZE, TILE_SIZE):
            stats["invalid"] += 1
            problems.append(f"{label}: " + (err or f"is {w}x{h}, expected {TILE_SIZE}x{TILE_SIZE}"))
            continue
        dest = out_dir / str(z) / str(x) / f"{y}.png"
        if dest.exists() and not overwrite:
            stats["skipped_existing"] += 1
        else:
            if quantize:
                data = _quantize(data)
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            stats["written"] += 1
        per_zoom[z] += 1
        per_dir[(z, x)] += 1
    db.close()
    if not per_zoom:
        raise ValueError("no valid tiles were exported")
    try:
        bounds = [float(v) for v in meta["bounds"].split(",")]
    except (KeyError, ValueError):
        bounds = None
    attribution = meta.get("attribution", "")
    info = {"name": meta.get("name", mbtiles.stem), "description": meta.get("description", ""), "attribution": attribution,
            "format": "png", "tile_size": TILE_SIZE, "scheme": "xyz", "minzoom": min(per_zoom), "maxzoom": max(per_zoom),
            "bounds": bounds, "tile_count": sum(per_zoom.values()), "tiles_per_zoom": {str(z): per_zoom[z] for z in sorted(per_zoom)},
            "quantized": bool(quantize), "path_template": "{z}/{x}/{y}.png", "source": mbtiles.name,
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"), "generator": GENERATOR,
            "license": "Map data (c) OpenStreetMap contributors, ODbL 1.0" if "openstreetmap" in attribution.lower() else "see attribution",
            "demo": meta.get("demo") == "1"}
    (out_dir / "metadata.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    stats["tiles"] = info["tile_count"]
    stats["max_files_in_one_folder"] = max(per_dir.values())
    stats["bytes"] = sum(p.stat().st_size for p in out_dir.rglob("*.png"))
    log(f"Exported {info['tile_count']} tiles (z{info['minzoom']}-{info['maxzoom']}) to {out_dir}: "
        f"{stats['written']} written, {stats['skipped_existing']} already present, {stats['invalid'] + stats['bad_coordinates']} rejected, "
        f"{stats['bytes'] / 1e6:.1f} MB")
    for p in problems[:20]:
        log(f"  rejected: {p}")
    if len(problems) > 20:
        log(f"  ... and {len(problems) - 20} more")
    result = dict(stats)
    result["problems"] = problems
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mbtiles")
    ap.add_argument("out_dir", nargs="?", default="maps/esp32")
    ap.add_argument("--min-zoom", type=int)
    ap.add_argument("--max-zoom", type=int)
    ap.add_argument("--quantize", action="store_true", help="8-bit palette PNGs (needs Pillow)")
    ap.add_argument("--overwrite", action="store_true", help="rewrite tiles that already exist")
    a = ap.parse_args(argv)
    try:
        res = export(a.mbtiles, a.out_dir, min_zoom=a.min_zoom, max_zoom=a.max_zoom, quantize=a.quantize, overwrite=a.overwrite)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}")
        return 2
    return 1 if res["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
