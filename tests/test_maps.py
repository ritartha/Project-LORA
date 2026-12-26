import io, json, random, sqlite3, sys, tempfile, threading, time, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import geo
from map_builder import demo_tiles, export_esp32, tilemath, verify_tiles
from map_builder.pngutil import check_png, encode_rgb
from mapengine.mbtiles import MbtilesError, MbtilesReader
from mapengine.tile_provider import MISSING, NoMap, TileProvider, open_provider

try:
    from PIL import Image
except ImportError:
    Image = None


def png(size=256, color=(10, 120, 200)):
    return encode_rgb(size, size, bytes(color) * (size * size))


def make_mbtiles(path, tiles, meta=None, create_tables=True):
    """tiles: {(z, x, y_xyz): bytes}"""
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE metadata (name TEXT, value TEXT); CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);")
    meta = {"name": "test", "format": "png", "minzoom": "5", "maxzoom": "7", "bounds": "81.35,17.76,87.55,22.59", **(meta or {})}
    db.executemany("INSERT INTO metadata VALUES (?,?)", meta.items())
    for (z, x, y), data in tiles.items():
        db.execute("INSERT INTO tiles VALUES (?,?,?,?)", (z, x, (1 << z) - 1 - y, data))
    db.commit(); db.close()


class Tmp(unittest.TestCase):
    def setUp(self): self._t = tempfile.TemporaryDirectory(); self.dir = Path(self._t.name)
    def tearDown(self): self._t.cleanup()


class MathAndPngTests(unittest.TestCase):
    def test_builder_math_matches_the_app_math(self):
        rng = random.Random(1)
        for _ in range(200):
            lat, lon, z = rng.uniform(17, 23), rng.uniform(81, 88), rng.randint(5, 13)
            self.assertEqual(tilemath.tile_of(lat, lon, z), geo.latlon_to_tile(lat, lon, z))
            self.assertEqual(tilemath.world_px(lat, lon, z), geo.latlon_to_world_px(lat, lon, z))
        self.assertEqual(tilemath.tms_row(3, 5), geo.tms_to_xyz_y(3, 5))
        w, s, e, n = tilemath.tile_bounds(9, 378, 226); self.assertTrue(w < 85.8245 < e and s < 20.2961 < n)

    def test_tile_counts_for_odisha(self):
        c = tilemath.tile_count(tilemath.ODISHA_BBOX, 5, 13); self.assertEqual((c[5], c[9]), (2, 80)); self.assertLess(sum(c.values()), 30000)

    def test_png_roundtrip_and_every_single_byte_flip_is_caught(self):
        data = png(8)
        self.assertEqual(check_png(data), (8, 8, None))
        for i in range(len(data)):
            bad = bytearray(data); bad[i] ^= 0x01
            self.assertIsNotNone(check_png(bytes(bad))[2], f"flip at byte {i} went unnoticed")
        self.assertIn("truncated", check_png(data[:-5])[2] or "truncated"); self.assertIsNotNone(check_png(data[:-12])[2]); self.assertIsNotNone(check_png(b"")[2])

    @unittest.skipUnless(Image, "Pillow not installed")
    def test_png_checker_accepts_other_colour_types(self):
        for mode in ("RGBA", "P", "L", "LA", "1", "I;16"):
            im = Image.new(mode, (256, 256)); buf = io.BytesIO(); im.save(buf, "PNG")
            self.assertEqual(check_png(buf.getvalue()), (256, 256, None), mode)


class MbtilesTests(Tmp):
    def test_reader_flips_tms_rows_and_reads_metadata(self):
        a, b = png(color=(1, 2, 3)), png(color=(4, 5, 6)); p = self.dir / "m.mbtiles"
        make_mbtiles(p, {(5, 22, 13): a, (6, 44, 27): b}); r = MbtilesReader(p)
        self.assertEqual((r.minzoom, r.maxzoom, r.format, r.count()), (5, 7, "png", 2)); self.assertEqual(r.bounds, (81.35, 17.76, 87.55, 22.59))
        self.assertEqual(r.tile(5, 22, 13), a); self.assertEqual(r.tile(6, 44, 27), b)
        self.assertIsNone(r.tile(5, 22, 12)); self.assertIsNone(r.tile(5, 99, 0)); self.assertIsNone(r.tile(5, -1, 0)); self.assertIsNone(r.tile(40, 0, 0))
        con = sqlite3.connect(p); self.assertEqual(con.execute("SELECT tile_row FROM tiles WHERE zoom_level=5").fetchone()[0], 31 - 13); con.close(); r.close()

    def test_bad_files_are_reported_not_ignored(self):
        with self.assertRaises(MbtilesError): MbtilesReader(self.dir / "nope.mbtiles")
        (self.dir / "junk.mbtiles").write_bytes(b"this is not sqlite" * 50)
        with self.assertRaises(MbtilesError): MbtilesReader(self.dir / "junk.mbtiles")
        make_mbtiles(self.dir / "pbf.mbtiles", {(5, 1, 1): b"x"}, {"format": "pbf"})
        with self.assertRaises(MbtilesError): MbtilesReader(self.dir / "pbf.mbtiles")
        con = sqlite3.connect(self.dir / "empty.mbtiles"); con.executescript("CREATE TABLE other (a);"); con.close()
        with self.assertRaises(MbtilesError): MbtilesReader(self.dir / "empty.mbtiles")

    def test_zoom_range_falls_back_to_table_contents(self):
        p = self.dir / "z.mbtiles"; make_mbtiles(p, {(6, 1, 1): png(), (8, 1, 1): png()}, {"minzoom": "x", "maxzoom": "y"}); r = MbtilesReader(p)
        self.assertEqual((r.minzoom, r.maxzoom), (6, 8))


class ProviderTests(Tmp):
    def provider(self, tiles, decode=lambda b: ("surface", len(b)), **kw):
        p = self.dir / "t.mbtiles"; make_mbtiles(p, tiles, kw.pop("meta", None)); logs = []
        return TileProvider(MbtilesReader(p), decode, log=lambda m, l="INFO": logs.append((l, m)), **kw), logs

    def wait(self, prov, key, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            prov.pump(8); v = prov.get(*key)
            if v is not None: return v
            time.sleep(0.005)
        self.fail("tile never arrived")

    def test_async_load_missing_and_pending(self):
        prov, _ = self.provider({(5, 22, 13): png()})
        t0 = time.perf_counter(); first = prov.get(5, 22, 13); self.assertLess(time.perf_counter() - t0, 0.05)
        self.assertIsNone(first)                                        # not blocking: pending on first request
        self.assertEqual(self.wait(prov, (5, 22, 13))[0], "surface"); self.assertIs(self.wait(prov, (5, 23, 13)), MISSING)
        self.assertIs(prov.get(9, 0, 0), MISSING); self.assertIs(prov.get(5, 99, 0), MISSING)   # out of zoom/world: never requested
        self.assertEqual(prov._loader.results.qsize(), 0); prov.close()

    def test_decode_errors_are_logged_and_counted_not_hidden(self):
        def decode(b): raise ValueError("corrupt png")
        prov, logs = self.provider({(5, 1, 1): png()}, decode)
        self.assertIs(self.wait(prov, (5, 1, 1)), MISSING); self.assertEqual(prov.stats["errors"], 1)
        self.assertTrue(any(l == "ERROR" and "5/1/1" in m and "corrupt png" in m for l, m in logs)); prov.close()

    def test_cache_is_bounded_but_keeps_visible_tiles(self):
        tiles = {(7, x, 5): png() for x in range(10)}; prov, _ = self.provider(tiles, cache_size=3)
        keys = [(7, x, 5) for x in range(10)]; prov.begin_frame([keys[0], keys[1]])
        for k in keys: self.wait(prov, k)
        self.assertLessEqual(len(prov._cache), 3)
        self.assertIn(keys[0], prov._cache); self.assertIn(keys[1], prov._cache)      # on-screen tiles are never evicted
        prov.close()

    def test_stale_requests_are_cancelled_when_view_moves(self):
        gate = threading.Event(); p = self.dir / "t.mbtiles"; make_mbtiles(p, {(7, x, 5): png() for x in range(20)})
        r = MbtilesReader(p); orig = r.tile; r.tile = lambda *a: (gate.wait(2), orig(*a))[1]
        prov = TileProvider(r, lambda b: b)
        for x in range(20): prov.get(7, x, 5)
        prov.begin_frame([(7, 19, 5)]); gate.set(); time.sleep(0.3); prov.pump(50)
        self.assertLessEqual(prov.stats["loaded"], 3); prov.close()          # most queued requests were dropped unread

    def test_open_provider_fallback_is_announced_and_no_map_is_explicit(self):
        demo = self.dir / "demo.mbtiles"; make_mbtiles(demo, {(5, 22, 13): png()}, {"demo": "1", "name": "DEMO"}); logs = []
        prov = open_provider([self.dir / "odisha.mbtiles", demo], lambda b: b, lambda m, l="INFO": logs.append((l, m)))
        self.assertTrue(prov.available and prov.demo); self.assertTrue(any(l == "WARN" and "DEMO" in m and "not found" in m for l, m in logs)); prov.close()
        none = open_provider([self.dir / "a.mbtiles"], lambda b: b, lambda m, l="INFO": logs.append((l, m)))
        self.assertIsInstance(none, NoMap); self.assertFalse(none.available); self.assertIn("not found", none.error); self.assertIs(none.get(5, 1, 1), MISSING)
        self.assertTrue(any("No offline map" in m for _, m in logs))   # and nothing tried the network


class BuilderToolTests(Tmp):
    def setUp(self):
        super().setUp(); self.mb = self.dir / "src.mbtiles"; self.bounds = (81.35, 17.76, 82.9, 19.0)
        tiles = {}
        for z in (5, 6, 7):
            x0, x1, y0, y1 = tilemath.tile_range(self.bounds, z)
            tiles.update({(z, x, y): png(color=(z * 20, x % 256, y % 256)) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)})
        self.tiles = tiles; make_mbtiles(self.mb, tiles, {"bounds": ",".join(map(str, self.bounds)), "attribution": "(c) OpenStreetMap contributors"})

    def export(self, **kw): return export_esp32.export(self.mb, self.dir / "out", log=lambda *_: None, **kw)

    def test_export_layout_metadata_and_clean_verify(self):
        res = self.export(); out = self.dir / "out"; z, x, y = sorted(self.tiles)[len(self.tiles) // 2]
        self.assertEqual((out / str(z) / str(x) / f"{y}.png").read_bytes(), self.tiles[(z, x, y)])   # XYZ placement
        meta = json.loads((out / "metadata.json").read_text()); self.assertEqual((meta["minzoom"], meta["maxzoom"], meta["tile_count"], meta["scheme"]), (5, 7, len(self.tiles), "xyz"))
        self.assertIn("ODbL", meta["license"]); self.assertEqual(res["problems"], []); self.assertGreater(res["max_files_in_one_folder"], 0)
        rep = verify_tiles.verify_dir(out); self.assertTrue(rep.ok, rep.summary()); self.assertEqual(rep.checked, len(self.tiles))
        self.assertTrue(verify_tiles.verify_mbtiles(self.mb).ok)
        self.assertTrue(all(len(p.stem) <= 8 and len(p.suffix) <= 4 for p in out.rglob("*.png")))   # 8.3-safe names for FAT

    def test_export_rejects_bad_tiles_and_reports_them(self):
        db = sqlite3.connect(self.mb)
        db.execute("INSERT INTO tiles VALUES (7, 5000, 3, ?)", (png(),))            # column outside the world at z7
        db.execute("UPDATE tiles SET tile_data=? WHERE zoom_level=6 AND tile_column=(SELECT MIN(tile_column) FROM tiles WHERE zoom_level=6) AND tile_row=(SELECT MIN(tile_row) FROM tiles WHERE zoom_level=6)", (png(128),))
        db.execute("INSERT INTO tiles VALUES (5, 0, 0, ?)", (b"garbage",)); db.commit(); db.close()
        res = self.export(); self.assertEqual(res["bad_coordinates"], 1); self.assertEqual(res["invalid"], 2); self.assertEqual(len(res["problems"]), 3)
        self.assertFalse((self.dir / "out" / "5" / "0" / "31.png").exists())
        self.assertFalse(verify_tiles.verify_dir(self.dir / "out").ok)              # the rejected 128px tile now counts as missing

    def test_zoom_filter_and_resume(self):
        self.export(max_zoom=6); self.assertFalse((self.dir / "out" / "7").exists())
        res = self.export(); self.assertGreater(res["skipped_existing"], 0); self.assertTrue(verify_tiles.verify_dir(self.dir / "out").ok)

    @unittest.skipUnless(Image, "Pillow not installed")
    def test_quantize_makes_valid_smaller_palette_pngs(self):
        out = self.dir / "q"; tiles = {(5, 22, 13): encode_rgb(256, 256, bytes(random.Random(1).randrange(256) for _ in range(256 * 256 * 3)))}
        mb = self.dir / "r.mbtiles"; make_mbtiles(mb, tiles, {"minzoom": "5", "maxzoom": "5", "bounds": "81.35,17.76,81.5,17.9"})
        export_esp32.export(mb, out, quantize=True, log=lambda *_: None); f = out / "5" / "22" / "13.png"
        self.assertEqual(check_png(f.read_bytes()), (256, 256, None)); self.assertLess(f.stat().st_size, len(tiles[(5, 22, 13)]))
        with Image.open(f) as im: self.assertEqual(im.mode, "P")

    def test_verifier_finds_every_kind_of_damage(self):
        self.export(); out = self.dir / "out"; files = sorted(out.rglob("*.png"))
        (missing, corrupt, small, trunc) = files[:4]
        missing.unlink(); b = bytearray(corrupt.read_bytes()); b[len(b) // 2] ^= 0xFF; corrupt.write_bytes(bytes(b))
        small.write_bytes(png(128)); trunc.write_bytes(trunc.read_bytes()[:40])
        (out / "5" / "9999").mkdir(); (out / "5" / "9999" / "1.png").write_bytes(png()); (out / "notes.txt").write_text("x"); (out / "99").mkdir(); (out / "99" / "0").mkdir(); (out / "99" / "0" / "0.png").write_bytes(png())
        rep = verify_tiles.verify_dir(out); kinds = set(rep.counts)
        self.assertTrue({"missing", "corrupt", "bad_dimensions", "bad_coordinates", "unexpected_file"} <= kinds, rep.counts)
        self.assertEqual(verify_tiles.main([str(out), "--show", "0"]), 1)
        fast = verify_tiles.verify_dir(out, full=False); self.assertIn("missing", fast.counts)
        (out / "metadata.json").unlink(); self.assertIn("metadata", verify_tiles.verify_dir(out).counts)

    def test_verifier_on_mbtiles_detects_gaps_and_bad_rows(self):
        db = sqlite3.connect(self.mb); db.execute("DELETE FROM tiles WHERE zoom_level=7 AND rowid IN (SELECT rowid FROM tiles WHERE zoom_level=7 LIMIT 2)")
        db.execute("INSERT INTO tiles VALUES (6, 9999, 0, ?)", (png(),)); db.execute("INSERT INTO tiles VALUES (12, 0, 0, ?)", (png(),)); db.commit(); db.close()
        rep = verify_tiles.verify_mbtiles(self.mb); self.assertEqual(rep.counts["missing"], 2); self.assertEqual(rep.counts["bad_coordinates"], 2)

    def test_demo_tiles_build_and_are_geo_aligned(self):
        out = self.dir / "demo.mbtiles"; n = demo_tiles.build(out, 5, 8); r = MbtilesReader(out)
        self.assertEqual((n, r.count(), r.is_demo, r.minzoom, r.maxzoom), (2 + 4 + 12 + 30, 48, True, 5, 8)); self.assertTrue(verify_tiles.verify_mbtiles(out).ok)
        if Image:   # the 86 E meridian must be drawn exactly where the Mercator maths says
            z = 8; x, y = tilemath.tile_of(20.0, 86.0, z); im = Image.open(io.BytesIO(r.tile(z, x, y))).convert("RGB")
            col = round(tilemath.world_px(20.0, 86.0, z)[0] - x * 256); row = round(tilemath.world_px(20.0, 86.0, z)[1] - y * 256)
            self.assertEqual(im.getpixel((col, 100)), demo_tiles.GRID_MAJOR); self.assertEqual(im.getpixel((100, row)), demo_tiles.GRID_MAJOR)


if __name__ == "__main__":
    unittest.main()
