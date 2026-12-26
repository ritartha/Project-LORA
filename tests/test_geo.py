import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import geo


class GeoTests(unittest.TestCase):
    def test_world_origin_and_center(self):
        self.assertEqual(geo.latlon_to_world_px(0, 0, 0), (128.0, 128.0))
        x, y = geo.latlon_to_world_px(0, 0, 1)
        self.assertAlmostEqual(x, 256); self.assertAlmostEqual(y, 256)

    def test_roundtrip(self):
        for z in (5, 9, 13):
            lat, lon = geo.world_px_to_latlon(*geo.latlon_to_world_px(20.2961, 85.8245, z), z)
            self.assertAlmostEqual(lat, 20.2961, places=6); self.assertAlmostEqual(lon, 85.8245, places=6)

    def test_tile_indices_and_tms(self):
        self.assertEqual(geo.latlon_to_tile(0.001, -0.001, 1), (0, 0))
        self.assertEqual(geo.latlon_to_tile(-0.001, 0.001, 1), (1, 1))
        self.assertEqual(geo.tms_to_xyz_y(0, 3), 7)
        self.assertEqual(geo.xyz_to_tms_y(geo.tms_to_xyz_y(5, 9), 9), 5)

    def test_distance_bearing(self):
        self.assertAlmostEqual(geo.haversine_m(0, 0, 1, 0), 111195, delta=50)
        self.assertAlmostEqual(geo.bearing_deg(0, 0, 1, 0), 0, places=3)
        self.assertAlmostEqual(geo.bearing_deg(0, 0, 0, 1), 90, places=3)
        self.assertAlmostEqual(geo.bearing_deg(0, 0, -1, 0), 180, places=3)
        self.assertEqual(geo.compass_point(135), "SE"); self.assertEqual(geo.compass_point(359), "N")

    def test_format_distance(self):
        self.assertEqual(geo.format_distance(420), "420 m"); self.assertEqual(geo.format_distance(2400), "2.40 km")
        self.assertEqual(geo.format_distance(24000), "24.0 km")


if __name__ == "__main__":
    unittest.main()
