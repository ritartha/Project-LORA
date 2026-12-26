# Offline maps (Phase 4)

The simulator never goes online for map tiles. It reads **MBTiles** files from `maps/desktop/`; if none can be read, the Map screen says so ("No offline map") instead of substituting anything.

## What works out of the box: the DEMO grid

`maps/desktop/demo.mbtiles` (z5-10, 413 tiles) is a **lat/lon graticule, not a map** - every tile is stamped "DEMO NOT OSM DATA". It exists to prove the engine and to check alignment: Bhubaneswar (20.30 N, 85.82 E) must sit just left of the 86 E line and between the 20 and 20.5 N lines. The Map screen shows "Demo grid - not map data" while it is in use, and the log says why. Regenerate it with `python -m map_builder.demo_tiles`.

Load order (config `map.paths` in `config/node_*.json`): `maps/desktop/odisha.mbtiles` first, then the demo. As soon as you build the real map it is used automatically.

## Building the real Odisha map (Windows)

You need **QGIS 3.28 or newer** (https://qgis.org - the OSGeo4W installer; it bundles GDAL with the OSM/PBF driver and `python-qgis`). About **8 GB free disk** during extraction. Open the **OSGeo4W Shell** (Start menu) and `cd` to the project folder.

```
python -m map_builder.download_osm          # India extract from Geofabrik (1-2 GB, resumable, MD5-checked) + Odisha boundary from OSM
python -m map_builder.extract_odisha        # clip Odisha out of it -> maps/source/odisha.gpkg   (10-40 min)
python -m map_builder.generate_tiles --estimate
python-qgis -m map_builder.generate_tiles --zoom-max 9     # quick test first (a few hundred tiles)
python-qgis -m map_builder.generate_tiles                  # full z5-13  (about 22,500 tiles; minutes to hours)
python -m map_builder.verify_tiles maps/desktop/odisha.mbtiles
python main.py
```

(`python` = any Python 3.10+ for the first two steps and for verification; `python-qgis` = QGIS's own Python for rendering.)

| Script | What it does |
|---|---|
| `download_osm.py` | Geofabrik `india-latest.osm.pbf` (resume + MD5), Odisha polygon from OSM via Nominatim (one request, sanity-checked extent). Writes `maps/source/SOURCES.json` with URLs, dates, hashes and the licence. |
| `extract_odisha.py` | `ogr2ogr` single streaming pass, clipped to the boundary -> GeoPackage; checks that points/lines/multipolygons are non-empty. |
| `generate_tiles.py` | Builds a styled QGIS project (`maps/source/odisha_style.qgz`, open it to restyle; render it with `--use-project`), renders z5-13 PNG tiles with `native:tilesxyzmbtiles` (EPSG:3857, 256 px), fixes the MBTiles metadata (attribution, bounds, zoom range) and verifies the result. |
| `export_esp32.py` | MBTiles -> `map/metadata.json` + `map/<z>/<x>/<y>.png` (XYZ). Validates every tile; `--quantize` makes 8-bit palette PNGs (needs `pip install pillow`). |
| `verify_tiles.py` | Works on a tile folder or an `.mbtiles`: missing tiles, invalid/corrupt PNGs (CRC + pixel data), wrong dimensions, out-of-range coordinates, unexpected files, bad metadata. Non-zero exit on any problem. |
| `demo_tiles.py` | The demo grid. |

The map builder does not import the messenger application and can be used on its own.

### Contents of the style
Highways (motorway to residential, with casings), railways, rivers/streams/canals, coastline, water bodies, wetland/beach, land use (residential, farmland, forest, parks), buildings (z13), administrative boundaries, and place names for cities, towns, villages and hamlets (English name when OSM has `name:en`). Land inside the Odisha boundary is filled.

### Limitations (please read)
* **I could not run QGIS, GDAL or the downloads in my environment.** These three scripts are written carefully and their logic (resume/checksums, boundary choice, command construction, output parsing, style table, scale maths, metadata fix-up, the verify -> export chain) is unit-tested, but the first real run is the first real run. The `--zoom-max 9` test exists so you can find problems in minutes.
* The sea is not filled: OSM only has a coastline *line*, so the Bay of Bengal is the grey "no data" background with a blue coastline. Neighbouring states are absent (data is clipped to Odisha).
* The style approximates the standard OSM look; it is not pixel-identical.
* Odia-script names may not render if your fonts lack them; English names are preferred where mapped.

### Licence and attribution
Map data (c) OpenStreetMap contributors, ODbL 1.0. The attribution is stored in the MBTiles/`metadata.json` and shown on the Map screen. Geofabrik extracts are free to download once; do not script repeated downloads. The Nominatim request is a single query with an identifying User-Agent (use `--contact`). No public tile server is ever used.

## ESP32 package

```
python -m map_builder.export_esp32 maps/desktop/odisha.mbtiles maps/esp32
python -m map_builder.verify_tiles maps/esp32
```
Copy the contents of `maps/esp32` to a FAT32 microSD card as `/map/...`.

* Layout: `map/metadata.json`, `map/<zoom>/<x>/<y>.png`, XYZ numbering. Names are plain digits + `.png`, so they also fit 8.3 if long file names are disabled in the firmware.
* The exporter prints the largest number of files in one folder (z13 stays at ~120 per `x` folder - far below FAT limits).
* A decoded 256x256 tile is 128 KB in RGB565: the WROVER's PSRAM is required; decode one tile at a time into a small cache. `--quantize` PNGs decode faster and are smaller.
* The firmware must show "(c) OpenStreetMap contributors" (it is in `metadata.json`).

## How the desktop engine works
`mapengine/mbtiles.py` reads MBTiles read-only and converts TMS rows to XYZ. `mapengine/tile_provider.py` loads tiles on a **background thread** (newest request first, stale requests dropped when you pan), decodes at most two tiles per frame on the UI thread, keeps a bounded LRU cache and never evicts visible tiles. Missing tiles are drawn as "no tile", pending ones as "loading...", unreadable ones are counted and logged. Zoom limits come from the MBTiles metadata.
