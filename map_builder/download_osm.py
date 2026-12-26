"""Download the OpenStreetMap data needed for the Odisha map.

* India extract (PBF) from Geofabrik  https://download.geofabrik.de/asia/india.html   (one big file, resumable, MD5-verified)
* Odisha administrative boundary from OSM via Nominatim (one request, GeoJSON polygon)

This never touches the public OpenStreetMap *tile* servers. Files and their provenance go to maps/source/.
Usage:  python -m map_builder.download_osm [--only pbf|boundary] [--yes] [--contact you@example.com]"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .common import SOURCE_DIR, file_digests, update_manifest

GEOFABRIK_PBF = "https://download.geofabrik.de/asia/india-latest.osm.pbf"
NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"
MIN_PBF_BYTES = 100 * 1024 * 1024
# plausible extent of Odisha (used to reject a wrong boundary): west, south, east, north
SANE_BBOX = (80.5, 17.0, 88.5, 23.5)


class DownloadError(Exception):
    pass


def user_agent(contact: str = "") -> str:
    return "ESP32-LoRa-Messenger-MapBuilder/1.0 (personal project" + (f"; contact: {contact}" if contact else "") + ")"


def parse_md5(text: str, filename: str) -> str:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].lstrip("*").endswith(filename) and len(parts[0]) == 32:
            return parts[0].lower()
    parts = text.split()
    if parts and len(parts[0]) == 32:
        return parts[0].lower()
    raise DownloadError("could not read an MD5 checksum from the .md5 file")


def download(url: str, dest: Path, *, md5: str | None = None, min_bytes: int = 0, ua: str = "", resume: bool = True,
             opener: Callable = urllib.request.urlopen, progress: Callable[[int, int | None], None] | None = None, timeout: float = 60) -> dict:
    """Resumable download to `dest` (via dest.part). Verifies size and MD5; only a verified file gets the final name."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    for attempt in (1, 2):
        offset = part.stat().st_size if (resume and part.exists()) else 0
        req = urllib.request.Request(url, headers={"User-Agent": ua or user_agent()})
        if offset:
            req.add_header("Range", f"bytes={offset}-")
        try:
            resp = opener(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 416 and offset:  # nothing left to fetch: the .part may already be complete
                resp = None
            else:
                raise DownloadError(f"{url}: HTTP {exc.code} {exc.reason}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise DownloadError(f"{url}: {exc}") from exc
        if resp is not None:
            with resp:
                status = getattr(resp, "status", 200)
                if status == 200 and offset:
                    offset = 0  # server ignored Range: start over
                total = resp.headers.get("Content-Length")
                total = int(total) + offset if total and total.isdigit() else None
                with open(part, "ab" if offset else "wb") as fh:
                    done = offset
                    while block := resp.read(1 << 20):
                        fh.write(block)
                        done += len(block)
                        if progress:
                            progress(done, total)
                    if total is not None and done != total:
                        raise DownloadError(f"download ended early ({done} of {total} bytes); run again to resume")
        info = file_digests(part)
        if md5 and info["md5"] != md5.lower():
            part.unlink()
            if attempt == 1 and offset:
                continue  # a resumed partial may have been stale: retry once from scratch
            raise DownloadError(f"checksum mismatch (expected {md5}, got {info['md5']}); the partial file was deleted")
        if info["bytes"] < min_bytes:
            raise DownloadError(f"file is only {info['bytes']} bytes (expected at least {min_bytes}); not trusting it")
        part.replace(dest)
        return info
    raise DownloadError("unreachable")


def pick_odisha(geojson: dict) -> dict:
    """Choose the Odisha state boundary from a Nominatim GeoJSON search result, or raise."""
    for feat in geojson.get("features", []):
        props, geom = feat.get("properties", {}), feat.get("geometry") or {}
        name = str(props.get("name") or props.get("display_name") or "")
        if geom.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        if not name.lower().startswith(("odisha", "orissa")):
            continue
        if props.get("osm_type") not in (None, "relation") or props.get("addresstype") not in (None, "state"):
            continue
        w, s, e, n = bbox_of(geom)
        if SANE_BBOX[0] <= w and e <= SANE_BBOX[2] and SANE_BBOX[1] <= s and n <= SANE_BBOX[3]:
            return feat
        raise DownloadError(f"boundary extent {w:.2f},{s:.2f},{e:.2f},{n:.2f} is not where Odisha should be; refusing it")
    raise DownloadError("no Odisha state polygon found in the Nominatim response")


def bbox_of(geom: dict) -> tuple[float, float, float, float]:
    xs, ys = [], []

    def walk(c):
        if c and isinstance(c[0], (int, float)):
            xs.append(c[0]); ys.append(c[1])
        else:
            for item in c:
                walk(item)
    walk(geom["coordinates"])
    return min(xs), min(ys), max(xs), max(ys)


def fetch_boundary(dest: Path, ua: str, opener: Callable = urllib.request.urlopen) -> dict:
    q = urllib.parse.urlencode({"q": "Odisha, India", "format": "geojson", "polygon_geojson": 1, "limit": 5, "featuretype": "state"})
    req = urllib.request.Request(f"{NOMINATIM_SEARCH}?{q}", headers={"User-Agent": ua})
    try:
        with opener(req, timeout=60) as resp:
            data = json.loads(resp.read())
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise DownloadError(f"boundary request failed: {exc}") from exc
    feat = pick_odisha(data)
    props = feat.get("properties", {})
    out = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": feat["geometry"], "properties": {
        "name": "Odisha", "osm_type": props.get("osm_type"), "osm_id": props.get("osm_id"),
        "source": "OpenStreetMap via Nominatim", "retrieved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}}]}
    Path(dest).write_text(json.dumps(out), encoding="utf-8")
    return {"url": NOMINATIM_SEARCH, "osm_id": props.get("osm_id"), "bbox": bbox_of(feat["geometry"]), **file_digests(dest)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dest", default=str(SOURCE_DIR))
    ap.add_argument("--only", choices=["pbf", "boundary"])
    ap.add_argument("--yes", action="store_true", help="do not ask before the large download")
    ap.add_argument("--force", action="store_true", help="download again even if the file is already verified")
    ap.add_argument("--contact", default="", help="e-mail/URL put in the User-Agent (recommended by OSM services)")
    a = ap.parse_args(argv)
    dest, ua = Path(a.dest), user_agent(a.contact)
    try:
        if a.only in (None, "boundary"):
            target = dest / "odisha_boundary.geojson"
            if target.exists() and not a.force:
                print(f"Boundary already present: {target}")
            else:
                print("Fetching the Odisha boundary from OpenStreetMap (Nominatim, one request)...")
                update_manifest(dest, target.name, fetch_boundary(target, ua))
                print(f"  saved {target}")
        if a.only in (None, "pbf"):
            target = dest / "india-latest.osm.pbf"
            md5 = parse_md5(urllib.request.urlopen(urllib.request.Request(GEOFABRIK_PBF + ".md5", headers={"User-Agent": ua}), timeout=60).read().decode(), "india-latest.osm.pbf")
            if target.exists() and not a.force and file_digests(target)["md5"] == md5:
                print(f"India extract already downloaded and verified: {target}")
            else:
                if not a.yes and input("Download the India extract from Geofabrik (roughly 1-2 GB)? [y/N] ").strip().lower() != "y":
                    print("Skipped.")
                    return 0
                last = [-1]

                def prog(done, total):
                    pct = int(done * 100 / total) if total else int(done / 1e8)
                    if pct != last[0]:
                        last[0] = pct
                        print(f"\r  {done / 1e6:,.0f} MB" + (f" of {total / 1e6:,.0f} MB ({pct}%)" if total else ""), end="", flush=True)
                info = download(GEOFABRIK_PBF, target, md5=md5, min_bytes=MIN_PBF_BYTES, ua=ua, progress=prog)
                print()
                update_manifest(dest, target.name, {"url": GEOFABRIK_PBF, **info})
                print(f"  verified MD5 {info['md5']}")
    except (DownloadError, urllib.error.URLError, OSError) as exc:
        print(f"\nERROR: {exc}")
        return 2
    print("Done. Next: python -m map_builder.extract_odisha")
    return 0


if __name__ == "__main__":
    sys.exit(main())
