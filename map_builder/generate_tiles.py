"""Render OpenStreetMap-style raster tiles for Odisha with QGIS -> MBTiles (z5-13, PNG, 256 px, EPSG:3857).

Input : maps/source/odisha.gpkg + odisha_boundary.geojson   (from download_osm / extract_odisha)
Output: maps/desktop/odisha.mbtiles  (+ maps/source/odisha_style.qgz, a QGIS project you can open and restyle)

MUST be run with QGIS's own Python (OSGeo4W Shell:  python-qgis -m map_builder.generate_tiles ...).
Start small to check the pipeline:   --zoom-max 9      (a few hundred tiles, about a minute)
See what a full run involves:        --estimate
Nothing here downloads tiles from any server: every tile is drawn locally from your OSM data.

Style: an approximation of the standard OSM look (colours/classes), written for readability, not a pixel-exact copy.
Known limitation: OSM stores the sea only as a coastline *line*, so the Bay of Bengal is drawn as the 'no data'
background with the coastline in blue; land inside the Odisha boundary is filled."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from .common import ATTRIBUTION, DESKTOP_DIR, SOURCE_DIR, update_manifest
from .tilemath import ODISHA_BBOX, tile_count

BACKGROUND = "#ebe9e4"   # "no data" (outside Odisha, sea)
LAND = "#f2efe9"
WATER = "#aad3df"
Z_MIN, Z_MAX = 5, 13


def scale_for_zoom(z: float, dpi: int = 96) -> float:
    """Map scale denominator of a standard 256 px web-map tile at zoom z."""
    return 559082264.0287178 / (2 ** z) * (96.0 / dpi)


def scale_limits(z_from: int, z_to: int | None) -> tuple[float, float]:
    """(minimum_scale, maximum_scale) for a QGIS rule visible at zooms z_from <= z < z_to (z_to None = to the end).
    QGIS: a rule is active when maximum_scale <= scale <= minimum_scale (0 = unbounded)."""
    lo = scale_for_zoom(z_from) * 1.2
    hi = scale_for_zoom(z_to) * 1.2 if z_to is not None else 0.0
    return lo, hi


# ---- style table (pure data; converted to QGIS rules in build_project) ------------------------------------
POLYGON_RULES = [  # drawn bottom -> top.  (name, filter, fill, outline, min_zoom)
    ("residential", "\"landuse\" IN ('residential','commercial','retail','industrial','garages')", "#e0dfdf", None, 8),
    ("farmland", "\"landuse\" IN ('farmland','farmyard','meadow','orchard','vineyard','allotments','grass','plant_nursery')", "#eef0d5", None, 9),
    ("forest", "\"landuse\" = 'forest' OR \"natural\" IN ('wood','scrub','heath')", "#add19e", None, 8),
    ("park", "\"leisure\" IN ('park','garden','nature_reserve','golf_course','pitch','playground')", "#c8facc", None, 10),
    ("wetland", "\"natural\" = 'wetland'", "#b9d9c9", None, 9),
    ("sand", "\"natural\" IN ('beach','sand')", "#f5e9c6", None, 9),
    ("water", "\"natural\" IN ('water','bay','strait') OR \"landuse\" IN ('reservoir','basin')", WATER, "#8fbccc", 5),
    ("building", "\"building\" IS NOT NULL", "#d9d0c9", "#bcaea5", 13),
]
BOUNDARY_RULE = ("admin_boundary", "\"boundary\" = 'administrative' AND \"admin_level\" IN ('2','4')", "#8d618b", 5)

# (name, filter, colour, casing colour or None, [(from_zoom, width_mm), ...], min_zoom, dashed)
LINE_RULES = [
    ("waterway_major", "\"waterway\" IN ('river','canal')", WATER, None, [(8, 0.35), (11, 0.6), (13, 0.9)], 8, False),
    ("waterway_minor", "\"waterway\" IN ('stream','drain')", WATER, None, [(12, 0.3)], 12, False),
    ("coastline", "\"other_tags\" LIKE '%\"natural\"=>\"coastline\"%'", "#6aa8c0", None, [(5, 0.5), (9, 0.8)], 5, False),
    ("railway", "\"railway\" = 'rail'", "#777777", None, [(8, 0.25), (12, 0.45)], 8, True),
    ("road_other", "\"highway\" IN ('residential','unclassified','living_street','road')", "#ffffff", "#bbbbbb", [(12, 0.5), (13, 0.8)], 12, False),
    ("road_tertiary", "\"highway\" IN ('tertiary','tertiary_link')", "#ffffff", "#bbbbbb", [(10, 0.4), (12, 0.8), (13, 1.1)], 10, False),
    ("road_secondary", "\"highway\" IN ('secondary','secondary_link')", "#f7fabf", "#c8c26a", [(8, 0.4), (11, 0.8), (13, 1.2)], 8, False),
    ("road_primary", "\"highway\" IN ('primary','primary_link')", "#fcd6a4", "#d99a4e", [(7, 0.4), (10, 0.8), (13, 1.3)], 7, False),
    ("road_trunk", "\"highway\" IN ('trunk','trunk_link')", "#f9b29c", "#d97057", [(5, 0.4), (9, 0.9), (13, 1.4)], 5, False),
    ("road_motorway", "\"highway\" IN ('motorway','motorway_link')", "#e892a2", "#c4506a", [(5, 0.4), (9, 0.9), (13, 1.4)], 5, False),
]
PLACE_NAME = "coalesce(regexp_substr(\"other_tags\", '\"name:en\"=>\"([^\"]*)\"'), \"name\")"  # English name when mapped
LABEL_RULES = [  # (name, filter, min_zoom, font_pt)
    ("city", "\"place\" = 'city'", 5, 12),
    ("town", "\"place\" = 'town'", 8, 10),
    ("village", "\"place\" IN ('village','suburb')", 11, 8),
    ("hamlet", "\"place\" IN ('hamlet','locality')", 13, 7),
]


def width_bands(widths: list[tuple[int, float]]) -> list[tuple[int, int | None, float]]:
    """[(from_zoom, mm), ...] -> [(from_zoom, to_zoom_exclusive or None, mm), ...]"""
    return [(z, widths[i + 1][0] if i + 1 < len(widths) else None, w) for i, (z, w) in enumerate(widths)]


def estimate(bbox, zmin: int, zmax: int) -> str:
    counts = tile_count(bbox, zmin, zmax)
    total = sum(counts.values())
    lines = [f"  z{z:<2} {n:>7,} tiles" for z, n in counts.items()]
    lines.append(f"  total {total:>6,} tiles for bbox {bbox}")
    lines.append(f"  rough guess: {total * 6 / 1000:.0f}-{total * 25 / 1000:.0f} MB on disk; rendering minutes to a few hours depending on your PC")
    return "\n".join(lines)


def fix_metadata(mbtiles: Path, bbox, zmin: int, zmax: int, name: str = "Odisha (OpenStreetMap, offline)") -> None:
    """Make the MBTiles metadata complete and correct (QGIS leaves attribution out)."""
    w, s, e, n = bbox
    meta = {"name": name, "type": "baselayer", "version": "1", "format": "png", "bounds": f"{w},{s},{e},{n}",
            "center": f"{(w + e) / 2},{(s + n) / 2},{zmin}", "minzoom": str(zmin), "maxzoom": str(zmax), "attribution": ATTRIBUTION,
            "description": "Locally rendered from OpenStreetMap data (Geofabrik India extract). ODbL 1.0."}
    db = sqlite3.connect(mbtiles)
    db.execute("CREATE TABLE IF NOT EXISTS metadata (name TEXT, value TEXT)")
    for k, v in meta.items():
        db.execute("DELETE FROM metadata WHERE name=?", (k,))
        db.execute("INSERT INTO metadata VALUES (?, ?)", (k, v))
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles (zoom_level, tile_column, tile_row)")
    db.commit()
    db.close()


# ---- QGIS part (only imported when actually rendering) -------------------------------------------------------
def _init_qgis():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from qgis.core import QgsApplication
    if os.environ.get("QGIS_PREFIX_PATH"):
        QgsApplication.setPrefixPath(os.environ["QGIS_PREFIX_PATH"], True)
    app = QgsApplication([], False)
    app.initQgis()
    plugins = os.path.join(QgsApplication.prefixPath(), "python", "plugins")
    if os.path.isdir(plugins) and plugins not in sys.path:
        sys.path.append(plugins)
    from processing.core.Processing import Processing
    Processing.initialize()
    from qgis.analysis import QgsNativeAlgorithms
    QgsApplication.processingRegistry().addProvider(QgsNativeAlgorithms())
    return app


def build_project(gpkg: Path, boundary: Path, out_qgz: Path):
    from qgis.core import (QgsCoordinateReferenceSystem, QgsFillSymbol, QgsLineSymbol, QgsNullSymbolRenderer, QgsPalLayerSettings,
                           QgsProject, QgsRuleBasedLabeling, QgsRuleBasedRenderer, QgsSimpleLineSymbolLayer, QgsSingleSymbolRenderer,
                           QgsTextBufferSettings, QgsTextFormat, QgsVectorLayer)
    from qgis.PyQt.QtGui import QColor, QFont

    project = QgsProject.instance()
    project.clear()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    project.setBackgroundColor(QColor(BACKGROUND))

    def layer(src: str, name: str) -> "QgsVectorLayer":
        lyr = QgsVectorLayer(src, name, "ogr")
        if not lyr.isValid():
            raise RuntimeError(f"cannot open layer {src}")
        return lyr

    land = layer(str(boundary), "land")
    land.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple({"color": LAND, "outline_style": "no"})))
    polys, lines, points = (layer(f"{gpkg}|layername={n}", n) for n in ("multipolygons", "lines", "points"))

    def rule(root, symbol, flt, label, z_from, z_to=None):
        r = QgsRuleBasedRenderer.Rule(symbol, 0, 0, flt, label)
        r.setMinimumScale(scale_limits(z_from, z_to)[0])
        r.setMaximumScale(scale_limits(z_from, z_to)[1])
        root.appendChild(r)

    root = QgsRuleBasedRenderer.Rule(None)
    for name, flt, fill, outline, zmin in POLYGON_RULES:
        props = {"color": fill, "outline_color": outline or fill, "outline_width": "0.15" if outline else "0", "outline_style": "solid" if outline else "no"}
        rule(root, QgsFillSymbol.createSimple(props), flt, name, zmin)
    nm, flt, colour, zmin = BOUNDARY_RULE
    rule(root, QgsFillSymbol.createSimple({"color": "0,0,0,0", "outline_color": colour, "outline_width": "0.5", "outline_style": "dash"}), flt, nm, zmin)
    polys.setRenderer(QgsRuleBasedRenderer(root))

    lroot = QgsRuleBasedRenderer.Rule(None)
    for name, flt, colour, casing, widths, zmin, dashed in LINE_RULES:
        for z_from, z_to, w in width_bands(widths):
            sym = QgsLineSymbol.createSimple({"line_color": casing or colour, "line_width": str(w + (0.25 if casing else 0)), "capstyle": "round", "joinstyle": "round"})
            if casing:
                sym.appendSymbolLayer(QgsSimpleLineSymbolLayer(QColor(colour), w))
            elif dashed:
                sym = QgsLineSymbol.createSimple({"line_color": colour, "line_width": str(w), "line_style": "dash"})
            rule(lroot, sym, flt, f"{name}@{z_from}", z_from, z_to)
    lines.setRenderer(QgsRuleBasedRenderer(lroot))

    points.setRenderer(QgsNullSymbolRenderer())  # no marker symbols, labels only
    lab_root = QgsRuleBasedLabeling.Rule(QgsPalLayerSettings())
    for name, flt, zmin, pt in LABEL_RULES:
        s = QgsPalLayerSettings()
        s.fieldName, s.isExpression = PLACE_NAME, True
        fmt = QgsTextFormat()
        fmt.setFont(QFont("Arial"))
        fmt.setSize(pt)
        fmt.setColor(QColor("#333333"))
        buf = QgsTextBufferSettings()
        buf.setEnabled(True)
        buf.setSize(1.0)
        buf.setColor(QColor("#ffffff"))
        fmt.setBuffer(buf)
        s.setFormat(fmt)
        r = QgsRuleBasedLabeling.Rule(s)
        r.setFilterExpression(flt)
        r.setMinimumScale(scale_limits(zmin, None)[0])
        lab_root.appendChild(r)
    points.setLabeling(QgsRuleBasedLabeling(lab_root))
    points.setLabelsEnabled(True)

    for lyr in (land, polys, lines, points):  # addMapLayer puts each new layer on top, so this is the drawing order
        project.addMapLayer(lyr)
    project.write(str(out_qgz))
    return project


def render(project, bbox, zmin: int, zmax: int, out: Path) -> None:
    import processing
    from qgis.core import QgsProcessingContext, QgsProcessingFeedback
    from qgis.PyQt.QtGui import QColor
    w, s, e, n = bbox
    ctx, fb = QgsProcessingContext(), QgsProcessingFeedback()
    ctx.setProject(project)
    fb.progressChanged.connect(lambda p: print(f"\r  rendering... {p:5.1f}%", end="", flush=True))
    if Path(out).exists():
        Path(out).unlink()
    processing.run("native:tilesxyzmbtiles", {
        "EXTENT": f"{w},{e},{s},{n} [EPSG:4326]", "ZOOM_MIN": zmin, "ZOOM_MAX": zmax, "DPI": 96, "BACKGROUND_COLOR": QColor(BACKGROUND),
        "ANTIALIAS": True, "TILE_FORMAT": 0, "QUALITY": 75, "METATILESIZE": 4, "OUTPUT_FILE": str(out)}, context=ctx, feedback=fb)
    print()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", default=str(SOURCE_DIR))
    ap.add_argument("--out", default=str(DESKTOP_DIR / "odisha.mbtiles"))
    ap.add_argument("--zoom-min", type=int, default=Z_MIN)
    ap.add_argument("--zoom-max", type=int, default=Z_MAX)
    ap.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"), default=list(ODISHA_BBOX))
    ap.add_argument("--estimate", action="store_true", help="only print tile counts and a rough size/time guess")
    ap.add_argument("--project-only", action="store_true", help="write the styled QGIS project and stop")
    ap.add_argument("--use-project", help="render from this (hand-edited) .qgz instead of building the default style")
    a = ap.parse_args(argv)
    if not (5 <= a.zoom_min <= a.zoom_max <= 13):
        print("ERROR: zoom range must satisfy 5 <= min <= max <= 13")
        return 2
    print(f"Tiles z{a.zoom_min}-{a.zoom_max}:\n" + estimate(tuple(a.bbox), a.zoom_min, a.zoom_max))
    if a.estimate:
        return 0
    try:
        import qgis.core  # noqa: F401
    except ImportError:
        print("\nThis step needs QGIS's Python. Install QGIS (https://qgis.org), open the 'OSGeo4W Shell' and run:\n"
              "    cd <this project folder>\n    python-qgis -m map_builder.generate_tiles --zoom-max 9      (quick test first)\n"
              "    python-qgis -m map_builder.generate_tiles                  (full z5-13)")
        return 3
    src, out = Path(a.src), Path(a.out)
    gpkg, boundary, qgz = src / "odisha.gpkg", src / "odisha_boundary.geojson", src / "odisha_style.qgz"
    try:
        app = _init_qgis()
        if a.use_project:
            from qgis.core import QgsProject
            project = QgsProject.instance()
            if not project.read(a.use_project):
                raise RuntimeError(f"cannot read {a.use_project}")
        else:
            for f in (gpkg, boundary):
                if not f.is_file():
                    raise FileNotFoundError(f"{f} not found - run download_osm and extract_odisha first")
            project = build_project(gpkg, boundary, qgz)
            print(f"Styled project written: {qgz}  (open it in QGIS to adjust the style, then use --use-project)")
        if a.project_only:
            return 0
        out.parent.mkdir(parents=True, exist_ok=True)
        render(project, tuple(a.bbox), a.zoom_min, a.zoom_max, out)
        app.exitQgis()
    except (OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}")
        return 2
    fix_metadata(out, tuple(a.bbox), a.zoom_min, a.zoom_max)
    from .verify_tiles import verify_mbtiles
    rep = verify_mbtiles(out)
    print(rep.summary())
    update_manifest(src, out.name, {"derived_from": ["odisha.gpkg", "odisha_boundary.geojson"], "tool": "QGIS native:tilesxyzmbtiles",
                                    "zoom": [a.zoom_min, a.zoom_max], "verified_ok": rep.ok})
    if not rep.ok:
        print("The rendered file has problems (see above). If most tiles are 'missing', QGIS may have written XYZ rows; report it.")
        return 1
    print(f"Done: {out}\nNext: python -m map_builder.export_esp32 {out} maps/esp32   and   python main.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
