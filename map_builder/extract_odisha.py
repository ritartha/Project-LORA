"""Cut Odisha out of the India extract: India PBF + boundary polygon -> maps/source/odisha.gpkg (GeoPackage).

Uses GDAL's ogr2ogr (comes with QGIS / OSGeo4W). One streaming pass, clipped to the boundary polygon, so the
huge India dataset is never fully converted. Needs ~8 GB free disk for temporary files.
Usage:  python -m map_builder.extract_odisha"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .common import SOURCE_DIR, file_digests, find_tool, update_manifest

REQUIRED_LAYERS = ("points", "lines", "multipolygons")
MIN_FREE_GB = 8


def build_command(ogr2ogr: Path, pbf: Path, boundary: Path, out: Path, layers: list[str] | None = None) -> list[str]:
    cmd = [str(ogr2ogr), "-f", "GPKG", str(out), str(pbf)]
    if layers:
        cmd += layers
    cmd += ["-clipsrc", str(boundary), "-gt", "65536", "-progress",
            "--config", "OGR_INTERLEAVED_READING", "YES", "--config", "OSM_MAX_TMPFILE_SIZE", "2000"]
    return cmd


def parse_layer_counts(ogrinfo_output: str) -> dict[str, int]:
    """Parse `ogrinfo -ro -so -al` text into {layer: feature_count}."""
    counts: dict[str, int] = {}
    name = None
    for line in ogrinfo_output.splitlines():
        m = re.match(r"\s*Layer name:\s*(\S+)", line)
        if m:
            name = m.group(1)
            continue
        m = re.match(r"\s*Feature Count:\s*(\d+)", line)
        if m and name:
            counts[name] = int(m.group(1))
    return counts


def check_layers(counts: dict[str, int]) -> list[str]:
    return [f"layer '{l}' is missing or empty" for l in REQUIRED_LAYERS if counts.get(l, 0) <= 0]


def check_boundary(path: Path) -> None:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    types = {f.get("geometry", {}).get("type") for f in data.get("features", [])}
    if not types or not types <= {"Polygon", "MultiPolygon"}:
        raise ValueError("boundary file does not contain a polygon")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", default=str(SOURCE_DIR))
    ap.add_argument("--layers", nargs="*", help="restrict to these OSM layers (default: all)")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    src = Path(a.src)
    pbf, boundary, out = src / "india-latest.osm.pbf", src / "odisha_boundary.geojson", src / "odisha.gpkg"
    try:
        for f in (pbf, boundary):
            if not f.is_file():
                raise FileNotFoundError(f"{f} not found - run: python -m map_builder.download_osm")
        check_boundary(boundary)
        ogr2ogr, ogrinfo = find_tool("ogr2ogr"), find_tool("ogrinfo")
        if not ogr2ogr or not ogrinfo:
            raise FileNotFoundError("GDAL (ogr2ogr/ogrinfo) not found. Install QGIS (https://qgis.org) and run this from the 'OSGeo4W Shell'.")
        formats = subprocess.run([str(ogrinfo), "--formats"], capture_output=True, text=True).stdout
        if "OSM" not in formats:
            raise RuntimeError("this GDAL build has no OSM (PBF) driver; use the QGIS/OSGeo4W installation")
        free = shutil.disk_usage(src).free / 1e9
        if free < MIN_FREE_GB:
            raise OSError(f"only {free:.1f} GB free; need about {MIN_FREE_GB} GB")
        if out.exists():
            if not a.force:
                print(f"{out} already exists (use --force to rebuild).")
                return 0
            out.unlink()
        cmd = build_command(ogr2ogr, pbf, boundary, out, a.layers)
        print("Running:", " ".join(cmd), "\n(this reads the whole India file once; expect 10-40 minutes)")
        rc = None
        try:
            rc = subprocess.call(cmd)
        finally:
            if rc != 0:  # failed or interrupted: a half-written file would look finished on the next run
                out.unlink(missing_ok=True)
        if rc != 0:
            raise RuntimeError(f"ogr2ogr failed with exit code {rc}")
        counts = parse_layer_counts(subprocess.run([str(ogrinfo), "-ro", "-so", "-al", str(out)], capture_output=True, text=True).stdout)
        problems = check_layers(counts)
        if problems:
            raise RuntimeError("extraction finished but: " + "; ".join(problems))
        print("Extracted layers:", ", ".join(f"{k}={v:,}" for k, v in counts.items()))
        update_manifest(src, out.name, {"derived_from": [pbf.name, boundary.name], "tool": "ogr2ogr", "layers": counts, **file_digests(out)})
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}")
        return 2
    print("Done. Next: python -m map_builder.generate_tiles   (run it with QGIS's Python, see docs/MAPS.md)")
    return 0


if __name__ == "__main__":
    sys.exit(main())