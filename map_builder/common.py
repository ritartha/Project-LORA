"""Shared helpers for the map-builder scripts (paths, provenance manifest, tool discovery)."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = ROOT / "maps" / "source"
DESKTOP_DIR = ROOT / "maps" / "desktop"
ESP32_DIR = ROOT / "maps" / "esp32"
LICENSE_TEXT = "Map data (c) OpenStreetMap contributors, Open Database License (ODbL) 1.0 - https://www.openstreetmap.org/copyright"
ATTRIBUTION = "\u00a9 OpenStreetMap contributors"


def file_digests(path: Path, chunk: int = 1 << 20) -> dict:
    md5, sha = hashlib.md5(), hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            md5.update(block)
            sha.update(block)
    return {"md5": md5.hexdigest(), "sha256": sha.hexdigest(), "bytes": Path(path).stat().st_size}


def update_manifest(dest_dir: Path, name: str, entry: dict) -> None:
    """Record where each source file came from (URL, date, hashes, licence) in SOURCES.json."""
    mf = Path(dest_dir) / "SOURCES.json"
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[name] = {**entry, "recorded_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "license": LICENSE_TEXT}
    Path(dest_dir).mkdir(parents=True, exist_ok=True)
    mf.write_text(json.dumps(data, indent=2), encoding="utf-8")


def find_tool(name: str) -> Path | None:
    """Locate a GDAL/QGIS command line tool on PATH or in the usual Windows install folders."""
    hit = shutil.which(name)
    if hit:
        return Path(hit)
    if os.name == "nt":
        pats = [r"C:\Program Files\QGIS*\bin", r"C:\OSGeo4W*\bin", r"C:\OSGeo4W64\bin", r"C:\Program Files\GDAL"]
        for pat in pats:
            for folder in sorted(glob.glob(pat), reverse=True):
                for ext in (".exe", ".bat", ".cmd"):
                    cand = Path(folder) / (name + ext)
                    if cand.is_file():
                        return cand
    return None
