import contextlib, hashlib, io, json, os, re, sqlite3, sys, tempfile, threading, unittest, urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from map_builder import common, demo_tiles, download_osm as dl, extract_odisha as ex, generate_tiles as gt, verify_tiles
from map_builder.tilemath import ODISHA_BBOX

DATA = os.urandom(3 * 1024 * 1024 + 123)


class Handler(BaseHTTPRequestHandler):
    mode = "normal"          # normal | no_range | gone | always416
    ranges: list = []
    def log_message(self, *a): pass
    def do_GET(self):
        if self.mode == "gone": self.send_error(404); return
        rng = self.headers.get("Range"); start = 0
        if self.mode == "always416": self.send_response(416); self.end_headers(); return
        if rng and self.mode == "normal":
            Handler.ranges.append(rng); start = int(re.match(r"bytes=(\d+)-", rng).group(1))
            if start >= len(DATA): self.send_response(416); self.end_headers(); return
            body = DATA[start:]; self.send_response(206)
        else:
            body = DATA; self.send_response(200)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Handler); threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/india.pbf"; cls.md5 = hashlib.md5(DATA).hexdigest()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()
    def setUp(self): self._t = tempfile.TemporaryDirectory(); self.dir = Path(self._t.name); Handler.mode = "normal"; Handler.ranges = []
    def tearDown(self): self._t.cleanup()

    def test_full_download_verified_and_named_only_when_good(self):
        info = dl.download(self.url, self.dir / "x.pbf", md5=self.md5, min_bytes=1000)
        self.assertEqual(info["bytes"], len(DATA)); self.assertEqual((self.dir / "x.pbf").read_bytes(), DATA); self.assertFalse((self.dir / "x.pbf.part").exists())

    def test_interrupted_download_resumes_with_a_range_request(self):
        (self.dir / "x.pbf.part").write_bytes(DATA[:1_000_000])
        dl.download(self.url, self.dir / "x.pbf", md5=self.md5)
        self.assertEqual(Handler.ranges, ["bytes=1000000-"]); self.assertEqual((self.dir / "x.pbf").read_bytes(), DATA)

    def test_server_that_ignores_range_restarts_cleanly(self):
        Handler.mode = "no_range"; (self.dir / "x.pbf.part").write_bytes(DATA[:500_000])
        dl.download(self.url, self.dir / "x.pbf", md5=self.md5); self.assertEqual((self.dir / "x.pbf").read_bytes(), DATA)

    def test_complete_part_file_with_416_is_accepted(self):
        (self.dir / "x.pbf.part").write_bytes(DATA); dl.download(self.url, self.dir / "x.pbf", md5=self.md5); self.assertEqual((self.dir / "x.pbf").stat().st_size, len(DATA))

    def test_checksum_mismatch_size_check_and_http_errors(self):
        with self.assertRaises(dl.DownloadError) as cm: dl.download(self.url, self.dir / "a.pbf", md5="0" * 32)
        self.assertIn("checksum", str(cm.exception)); self.assertFalse((self.dir / "a.pbf").exists()); self.assertFalse((self.dir / "a.pbf.part").exists())
        with self.assertRaises(dl.DownloadError): dl.download(self.url, self.dir / "b.pbf", min_bytes=10 ** 9)
        Handler.mode = "gone"
        with self.assertRaises(dl.DownloadError) as cm: dl.download(self.url, self.dir / "c.pbf")
        self.assertIn("404", str(cm.exception))
        with self.assertRaises(dl.DownloadError): dl.download("http://127.0.0.1:1/none", self.dir / "d.pbf", timeout=1)

    def test_md5_file_parsing(self):
        self.assertEqual(dl.parse_md5("d41d8cd98f00b204e9800998ecf8427e  india-latest.osm.pbf\n", "india-latest.osm.pbf"), "d41d8cd98f00b204e9800998ecf8427e")
        with self.assertRaises(dl.DownloadError): dl.parse_md5("<html>error</html>", "x")


def feature(name="Odisha", box=(81.4, 17.8, 87.5, 22.6), gtype="Polygon", **props):
    w, s, e, n = box; ring = [[w, s], [e, s], [e, n], [w, n], [w, s]]
    return {"type": "Feature", "properties": {"name": name, "osm_type": "relation", "osm_id": 1, "addresstype": "state", **props},
            "geometry": {"type": gtype, "coordinates": [ring] if gtype == "Polygon" else [[ring]]}}


class BoundaryTests(unittest.TestCase):
    def test_picks_the_state_polygon_and_computes_bbox(self):
        fc = {"features": [feature("Cuttack district", addresstype="county"), feature(), feature("Odisha", gtype="MultiPolygon")]}
        f = dl.pick_odisha(fc); self.assertEqual(f["properties"]["name"], "Odisha"); self.assertEqual(dl.bbox_of(f["geometry"]), (81.4, 17.8, 87.5, 22.6))

    def test_rejects_wrong_or_absent_boundaries(self):
        with self.assertRaises(dl.DownloadError) as cm: dl.pick_odisha({"features": [feature(box=(2.0, 40.0, 8.0, 45.0))]})
        self.assertIn("refusing", str(cm.exception))
        for fc in ({"features": []}, {"features": [{"type": "Feature", "properties": {"name": "Odisha"}, "geometry": {"type": "Point", "coordinates": [85, 20]}}]},
                   {"features": [feature("Kerala", box=(75, 8, 77, 12))]}):
            with self.assertRaises(dl.DownloadError): dl.pick_odisha(fc)

    def test_fetch_boundary_writes_a_clean_geojson_and_manifest(self):
        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        seen = {}
        def opener(req, timeout=0): seen["ua"] = req.get_header("User-agent"); seen["url"] = req.full_url; return Resp(json.dumps({"features": [feature()]}).encode())
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "b.geojson"; info = dl.fetch_boundary(out, dl.user_agent("me@example.com"), opener)
            data = json.loads(out.read_text()); self.assertEqual(data["features"][0]["properties"]["name"], "Odisha"); self.assertEqual(info["bbox"], (81.4, 17.8, 87.5, 22.6))
            self.assertIn("me@example.com", seen["ua"]); self.assertIn("nominatim.openstreetmap.org", seen["url"]); self.assertNotIn("tile", seen["url"])
            common.update_manifest(Path(d), "b.geojson", info); self.assertIn("ODbL", json.loads((Path(d) / "SOURCES.json").read_text())["b.geojson"]["license"])
        def broken(req, timeout=0): raise urllib.error.URLError("offline")
        with self.assertRaises(dl.DownloadError): dl.fetch_boundary(Path(tempfile.gettempdir()) / "never.geojson", "ua", broken)

    def test_urls_are_geofabrik_and_not_a_tile_server(self):
        self.assertTrue(dl.GEOFABRIK_PBF.startswith("https://download.geofabrik.de/asia/india")); self.assertNotIn("tile.openstreetmap", dl.GEOFABRIK_PBF + dl.NOMINATIM_SEARCH)


OGRINFO = """INFO: Open of `odisha.gpkg' using driver `GPKG' successful.

Layer name: points
Geometry: Point
Feature Count: 52341
Layer name: lines
Feature Count: 1203441
Layer name: multipolygons
Feature Count: 804112
Layer name: other_relations
Feature Count: 0
"""


class ExtractTests(unittest.TestCase):
    def test_command_clips_to_the_boundary_in_one_streaming_pass(self):
        cmd = ex.build_command(Path("ogr2ogr"), Path("in.pbf"), Path("b.geojson"), Path("o.gpkg"))
        self.assertEqual(cmd[:5], ["ogr2ogr", "-f", "GPKG", "o.gpkg", "in.pbf"]); self.assertEqual(cmd[cmd.index("-clipsrc") + 1], "b.geojson")
        self.assertIn("OGR_INTERLEAVED_READING", cmd); self.assertIn("-skipfailures", cmd)
        self.assertEqual(ex.build_command(Path("o"), Path("i"), Path("b"), Path("g"), ["points"])[5], "points")

    def test_layer_report_parsing_and_validation(self):
        c = ex.parse_layer_counts(OGRINFO); self.assertEqual(c["lines"], 1203441); self.assertEqual(ex.check_layers(c), [])
        c["lines"] = 0; self.assertEqual(len(ex.check_layers(c)), 1); self.assertEqual(len(ex.check_layers({})), 3)

    def test_missing_inputs_give_a_helpful_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ex.main(["--src", d]), 2)
        self.assertIn("download_osm", out.getvalue())

    def test_boundary_must_be_a_polygon(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.json"; p.write_text(json.dumps({"features": [{"geometry": {"type": "Point", "coordinates": [1, 2]}}]}))
            with self.assertRaises(ValueError): ex.check_boundary(p)
            p.write_text(json.dumps({"features": [feature()]})); ex.check_boundary(p)


class GenerateTests(unittest.TestCase):
    def test_scale_denominators_match_the_web_map_standard(self):
        self.assertAlmostEqual(gt.scale_for_zoom(0), 559082264.03, delta=1); self.assertAlmostEqual(gt.scale_for_zoom(5), 17471320.75, delta=1)
        self.assertAlmostEqual(gt.scale_for_zoom(10) * 2, gt.scale_for_zoom(9), delta=1)

    def test_rule_scale_windows_select_exactly_the_intended_zooms(self):
        lo, hi = gt.scale_limits(9, 12)
        active = lambda z: hi <= gt.scale_for_zoom(z) <= lo           # QGIS: maxScale <= scale <= minScale
        self.assertEqual([z for z in range(5, 14) if active(z)], [9, 10, 11])
        lo, hi = gt.scale_limits(12, None); self.assertEqual(hi, 0.0); self.assertTrue(gt.scale_for_zoom(13) <= lo and not gt.scale_for_zoom(11) <= lo)

    def test_style_table_is_sane(self):
        hexcol = re.compile(r"^#[0-9a-fA-F]{6}$"); names = set()
        for name, flt, fill, outline, zmin in gt.POLYGON_RULES:
            self.assertTrue(hexcol.match(fill) and (outline is None or hexcol.match(outline)), name); self.assertTrue(5 <= zmin <= 13); names.add(name)
        for name, flt, col, casing, widths, zmin, dashed in gt.LINE_RULES:
            self.assertTrue(hexcol.match(col) and (casing is None or hexcol.match(casing)), name); self.assertEqual([z for z, _ in widths], sorted({z for z, _ in widths}))
            self.assertGreaterEqual(widths[0][0], zmin); self.assertTrue(all(w > 0 for _, w in widths)); names.add(name)
            bands = gt.width_bands(widths); self.assertEqual(bands[-1][1], None); self.assertTrue(all(b[1] == bands[i + 1][0] for i, b in enumerate(bands[:-1])))
        for name, flt, zmin, pt in gt.LABEL_RULES: self.assertTrue(5 <= zmin <= 13 and pt > 0)
        for expr in [r[1] for r in gt.POLYGON_RULES + gt.LINE_RULES + gt.LABEL_RULES]:
            self.assertEqual(expr.count("("), expr.count(")"), expr); self.assertEqual(expr.count('"') % 2, 0, expr)
        self.assertEqual(len(names), len(gt.POLYGON_RULES) + len(gt.LINE_RULES))
        needed = " ".join(r[1] for r in gt.POLYGON_RULES + gt.LINE_RULES + gt.LABEL_RULES) + gt.BOUNDARY_RULE[1]    # every item the map package must contain
        for word in ("highway", "railway", "waterway", "coastline", "building", "landuse", "natural", "boundary", "place", "water"): self.assertIn(word, needed)

    def test_estimate_and_cli(self):
        self.assertIn("22,527", gt.estimate(ODISHA_BBOX, 5, 13))
        with contextlib.redirect_stdout(io.StringIO()): self.assertEqual(gt.main(["--estimate"]), 0); self.assertEqual(gt.main(["--zoom-max", "20"]), 2)
        try:
            import qgis.core  # noqa: F401
        except ImportError:
            with contextlib.redirect_stdout(io.StringIO()) as out: self.assertEqual(gt.main(["--zoom-max", "7"]), 3)
            self.assertIn("OSGeo4W", out.getvalue())

    def test_metadata_fixup_and_full_pipeline_stand_in(self):
        with tempfile.TemporaryDirectory() as d:
            mb = Path(d) / "o.mbtiles"; demo_tiles.build(mb, 5, 7)
            db = sqlite3.connect(mb); db.execute("DELETE FROM metadata"); db.execute("DROP INDEX tile_index"); db.commit(); db.close()   # what a bare QGIS file may look like
            gt.fix_metadata(mb, ODISHA_BBOX, 5, 7)
            from mapengine.mbtiles import MbtilesReader
            r = MbtilesReader(mb); self.assertEqual((r.minzoom, r.maxzoom, r.format), (5, 7, "png")); self.assertIn("OpenStreetMap", r.attribution); self.assertEqual(r.bounds, ODISHA_BBOX)
            self.assertFalse(r.is_demo); r.close(); self.assertTrue(verify_tiles.verify_mbtiles(mb).ok)
            from map_builder import export_esp32
            export_esp32.export(mb, Path(d) / "esp", log=lambda *_: None); self.assertTrue(verify_tiles.verify_dir(Path(d) / "esp").ok)
            self.assertIn("ODbL", json.loads((Path(d) / "esp" / "metadata.json").read_text())["license"])


if __name__ == "__main__":
    unittest.main()
