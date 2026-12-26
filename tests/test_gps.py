import sys, tempfile, time, unittest
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.geo import destination_point, haversine_m, bearing_deg
from gps.gps_simulator import Route, SimulatedGps, load_routes
from gps.nmea_parser import FileNmeaReader, NmeaGps, NmeaParser, checksum_ok

GGA = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"
RMC = "$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A"


def sim(**kw):
    kw.setdefault("noise_m", 0.0); kw.setdefault("interval_s", 0.1)
    return SimulatedGps(20.0, 85.0, **kw)


def run(g, seconds, step=0.1):
    for _ in range(round(seconds / step)): g.update(step)


class SimTests(unittest.TestCase):
    def test_stationary_fix_has_all_fields_and_utc(self):
        g = sim(altitude_m=45.0, satellites=9, hdop=1.3); f = g.fix
        self.assertTrue(f.valid); self.assertEqual((f.lat, f.lon, f.altitude_m, f.satellites, f.hdop), (20.0, 85.0, 45.0, 9, 1.3))
        self.assertEqual(f.speed_kmh, 0.0); self.assertEqual(f.utc.tzinfo, timezone.utc)

    def test_heading_mode_moves_at_configured_speed(self):
        g = sim(mode="heading", speed_kmh=36.0, course_deg=90.0); run(g, 100)  # 10 m/s for 100 s = 1 km east
        self.assertAlmostEqual(haversine_m(20.0, 85.0, *g.true_position), 1000, delta=2)
        self.assertAlmostEqual(bearing_deg(20.0, 85.0, *g.true_position), 90, delta=0.5); self.assertAlmostEqual(g.fix.speed_kmh, 36.0)

    def test_route_loop_visits_waypoints_in_order(self):
        wps = [(20.0, 85.0), (20.0, 85.01), (20.01, 85.01)]; r = Route("r", wps, "loop", 36.0); g = sim(mode="route", route=r)
        leg1 = haversine_m(*wps[0], *wps[1]); run(g, leg1 / 10 + 0.5)
        self.assertEqual(g._idx, 2); self.assertAlmostEqual(g.true_lon, 85.01, places=4)
        total = leg1 + haversine_m(*wps[1], *wps[2]) + haversine_m(*wps[2], *wps[0]); run(g, total / 10 - leg1 / 10 + 0.1)
        self.assertLess(haversine_m(*g.true_position, *wps[0]), 60)  # back near the start after one lap, still looping

    def test_pingpong_reverses_and_once_stops(self):
        wps = [(20.0, 85.0), (20.0, 85.001)]; length = haversine_m(*wps[0], *wps[1])
        g = sim(mode="route", route=Route("p", wps, "pingpong", 36.0)); run(g, length / 10 + 2)
        self.assertLess(g.true_lon, 85.001); self.assertEqual(g._dir, -1)
        o = sim(mode="route", route=Route("o", wps, "once", 36.0)); run(o, 60)
        self.assertEqual(o.true_position, wps[1]); self.assertFalse(o.moving); self.assertEqual(o.fix.speed_kmh, 0.0)

    def test_signal_loss_gives_no_coordinates_then_reacquires(self):
        g = sim(reacquire_s=1.0); g.set_signal_lost(True); f = g.fix
        self.assertEqual((f.valid, f.lat, f.lon, f.utc, f.satellites), (False, None, None, None, 0))
        run(g, 3); self.assertFalse(g.fix.valid)
        g.set_signal_lost(False); run(g, 0.5); self.assertFalse(g.fix.valid); run(g, 1.0); self.assertTrue(g.fix.valid)

    def test_disable_enable_needs_cold_start_ttff(self):
        g = sim(ttff_s=3.0); g.enabled = False; self.assertFalse(g.fix.valid)
        g.enabled = True; run(g, 2.0); self.assertFalse(g.fix.valid); run(g, 1.5); self.assertTrue(g.fix.valid)

    def test_receiver_keeps_moving_physically_without_fix(self):
        g = sim(mode="heading", speed_kmh=36.0); g.set_signal_lost(True); run(g, 10)
        self.assertAlmostEqual(haversine_m(20.0, 85.0, *g.true_position), 100, delta=1); self.assertIsNone(g.fix.lat)

    def test_fix_refreshes_only_every_interval(self):
        g = sim(mode="heading", speed_kmh=36.0, interval_s=5.0); first = g.fix.lon; run(g, 3.0)
        self.assertEqual(g.fix.lon, first); run(g, 2.5); self.assertGreater(g.fix.lon, first)

    def test_noise_is_seeded_and_scaled_by_hdop(self):
        a, b = sim(noise_m=2.0, seed=5), sim(noise_m=2.0, seed=5); self.assertEqual((a.fix.lat, a.fix.lon), (b.fix.lat, b.fix.lon))
        errs = [haversine_m(20.0, 85.0, g.fix.lat, g.fix.lon) for g in (sim(noise_m=2.0, seed=s, hdop=1.0) for s in range(40))]
        self.assertTrue(0.5 < sum(errs) / len(errs) < 6.0)

    def test_manual_position_and_validation(self):
        g = sim(mode="heading", speed_kmh=10); g.set_position(21.5, 86.5); self.assertEqual((g.mode, g.fix.lat, g.fix.lon), ("stationary", 21.5, 86.5))
        with self.assertRaises(ValueError): g.set_position(95, 0)
        with self.assertRaises(ValueError): g.set_mode("flying")
        with self.assertRaises(ValueError): sim().set_mode("route")

    def test_independent_instances_and_utc_clock(self):
        t = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc); a = sim(mode="heading", speed_kmh=36, utc_clock=lambda: t); b = sim()
        run(a, 10); self.assertEqual(b.true_position, (20.0, 85.0)); self.assertEqual(a.fix.utc, t)

    def test_bundled_routes_load_and_are_in_odisha(self):
        routes = load_routes(Path(__file__).resolve().parents[1] / "config" / "routes.json")
        self.assertEqual(set(routes), {"bhubaneswar_loop", "cuttack_road"})
        for r in routes.values():
            for lat, lon in r.waypoints: self.assertTrue(19 < lat < 22 and 84 < lon < 87.5)
        with self.assertRaises(ValueError): Route.from_dict("bad", {"waypoints": [[1, 1]]})

    def test_destination_point_roundtrip(self):
        lat, lon = destination_point(20.0, 85.0, 45.0, 5000)
        self.assertAlmostEqual(haversine_m(20.0, 85.0, lat, lon), 5000, delta=1); self.assertAlmostEqual(bearing_deg(20.0, 85.0, lat, lon), 45, delta=0.1)


class NmeaTests(unittest.TestCase):
    def test_checksum(self):
        self.assertTrue(checksum_ok(GGA)); self.assertTrue(checksum_ok(RMC + "\r\n"))
        self.assertFalse(checksum_ok(GGA.replace("0.9", "0.8"))); self.assertFalse(checksum_ok("$GPGGA,no,star")); self.assertFalse(checksum_ok(""))

    def test_gga_and_rmc_give_a_full_fix(self):
        p = NmeaParser(clock=lambda: 0.0); self.assertEqual(p.feed(GGA), "GGA"); self.assertEqual(p.feed(RMC), "RMC"); f = p.fix
        self.assertTrue(f.valid); self.assertAlmostEqual(f.lat, 48.1173, 5); self.assertAlmostEqual(f.lon, 11.516667, 5)
        self.assertEqual((f.satellites, f.hdop, f.altitude_m), (8, 0.9, 545.4)); self.assertAlmostEqual(f.speed_kmh, 22.4 * 1.852, 3)
        self.assertEqual(f.course_deg, 84.4); self.assertEqual(f.utc, datetime(1994, 3, 23, 12, 35, 19, tzinfo=timezone.utc))

    def test_invalid_checksum_is_rejected_and_counted(self):
        p = NmeaParser(clock=lambda: 0.0); self.assertIsNone(p.feed(GGA.replace("4807.038", "4807.039"))); self.assertFalse(p.fix.valid); self.assertEqual(p.sentences_bad, 1)

    def test_no_fix_quality_and_void_rmc_are_not_valid(self):
        def mk(body):
            c = 0
            for ch in body: c ^= ord(ch)
            return f"${body}*{c:02X}"
        p = NmeaParser(clock=lambda: 0.0)
        p.feed(mk("GPGGA,123519,,,,,0,00,99.9,,M,,M,,")); self.assertFalse(p.fix.valid)
        p.feed(mk("GPRMC,123519,V,,,,,,,230394,,")); self.assertFalse(p.fix.valid)

    def test_hemispheres_and_other_talkers(self):
        def mk(body):
            c = 0
            for ch in body: c ^= ord(ch)
            return f"${body}*{c:02X}"
        p = NmeaParser(clock=lambda: 0.0); self.assertEqual(p.feed(mk("GNGGA,000000.00,3351.000,S,15112.000,W,2,10,1.1,12.0,M,0,M,,")), "GGA")
        self.assertAlmostEqual(p.fix.lat, -33.85, 4); self.assertAlmostEqual(p.fix.lon, -151.2, 4)

    def test_stale_fix_expires(self):
        now = [0.0]; p = NmeaParser(max_age_s=3.0, clock=lambda: now[0]); p.feed(GGA); self.assertTrue(p.fix.valid)
        now[0] = 3.5; self.assertFalse(p.fix.valid)

    def test_nmea_source_and_file_replay(self):
        g = NmeaGps(); g.enabled = False; g.feed(GGA); self.assertFalse(g.fix.valid); g.enabled = True; self.assertTrue(g.fix.valid)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "log.nmea"; f.write_text(GGA + "\n" + RMC + "\n"); g2 = NmeaGps(); r = FileNmeaReader(g2, f, delay_s=0.01, loop=False); r.start(); r.join(2)
            self.assertTrue(g2.fix.valid); self.assertAlmostEqual(g2.fix.lat, 48.1173, 4)
            bad = NmeaGps(); r2 = FileNmeaReader(bad, Path(d) / "missing.nmea"); r2.start(); r2.join(2); self.assertIn("missing.nmea", bad.error)


if __name__ == "__main__":
    unittest.main()
