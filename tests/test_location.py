import json, struct, sys, time, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from communication import packet as P
from core.device_manager import DeviceState
from core.event_manager import EventManager
from core.geo import haversine_m
from gps.gps_simulator import Route, load_routes
from tests.test_integration import Net


class Rec:
    def __init__(self): self.calls = []
    def enqueue(self, cat, text, key=None, cd=0.0, force=False): self.calls.append((cat, key)); return True


class BeaconTests(unittest.TestCase):
    def setUp(self):
        self.net = Net(); self.a, self.b = self.net.nodes["a"][0], self.net.nodes["b"][0]
        for st in (self.a, self.b): st.gps.noise_m = 0.0; st.gps._refresh(force=True)
    def tearDown(self): self.net.close()
    def locs(self, **kw): return [p for p in self.net.hub.packets if p["type"] == "LOCATION" and all(p[k] == v for k, v in kw.items())]

    def test_peers_learn_each_others_position_from_beacons(self):
        self.assertIsNone(self.b.peer.lat); self.net.run(8)
        for me, other in ((self.a, self.b), (self.b, self.a)):
            self.assertAlmostEqual(me.peer.lat, other.lat, 6); self.assertAlmostEqual(me.peer.lon, other.lon, 6)
            self.assertEqual(me.peer.sats, other.satellites); self.assertEqual(me.peer_status(), "Online"); self.assertTrue(me.link_monitoring)
            self.assertAlmostEqual(me.distance_m(), haversine_m(me.lat, me.lon, other.lat, other.lon), 3); self.assertIsNotNone(me.bearing())
        self.assertLess(abs(self.b.peer.pos_utc - time.time()), 5)     # UTC epoch seconds
        pk = self.locs(src="A"); self.assertEqual(len(pk), 1); self.assertEqual((pk[0]["retx"], pk[0]["ack"]), (0, ""))
        self.assertEqual([p for p in self.net.hub.packets if p["type"] == "ACK"], [])   # beacons are never acknowledged
        self.assertEqual(self.a.messenger.protocol.pending, {})

    def test_default_interval_is_60_seconds_and_setting_changes_it(self):
        self.net.run(130); self.assertEqual(self.a.messenger.location.sent, 3)           # t = 5, 65, 125 s
        self.assertTrue(self.a.set_setting("beacon_interval_s", 15)); self.assertFalse(self.a.set_setting("beacon_interval_s", 7))
        before = self.a.messenger.location.sent; self.net.run(61); self.assertGreaterEqual(self.a.messenger.location.sent - before, 4)

    def test_no_fix_means_no_beacon_and_no_invented_position(self):
        self.a.gps.set_signal_lost(True); self.net.run(20)
        self.assertEqual(self.a.messenger.location.sent, 0); self.assertEqual(self.locs(src="A"), []); self.assertIsNone(self.b.peer.lat)
        self.assertFalse(self.a.messenger.location.send_now())                            # manual attempt is refused too
        self.a.gps.set_signal_lost(False); self.assertTrue(self.net.run(12, lambda: self.b.peer.lat is not None))   # 1 s reacquire + 5 s first delay

    def test_beacons_are_not_retransmitted_when_lost(self):
        self.net.hub.channel.params.loss_pct = 100; self.net.run(70)
        a_beacons = self.locs(src="A"); self.assertEqual(len(a_beacons), 2); self.assertTrue(all(p["retx"] == 0 for p in a_beacons))
        self.assertTrue(all(p["result"].startswith("lost") for p in a_beacons)); self.assertIsNone(self.b.peer.lat)

    def test_moving_node_updates_peer_track(self):
        self.a.gps.set_route(Route("r", [(20.30, 85.82), (20.30, 85.90)], "loop", 36.0))
        self.net.run(8); first = (self.b.peer.lat, self.b.peer.lon); self.net.run(65); second = (self.b.peer.lat, self.b.peer.lon)
        self.assertGreater(haversine_m(*first, *second), 400)                               # ~10 m/s for 60 s
        self.assertGreater(len(self.a.track), 5)

    def test_stale_foreign_and_invalid_positions_ignored(self):
        self.net.run(8); loc = self.b.messenger.location; good = (self.b.peer.lat, self.b.peer.pos_utc)
        loc._on_location(self.b.peer_address, 1.0, 2.0, good[1] - 100, 5, 99, -80, 5); self.assertEqual(self.b.peer.lat, good[0])    # older than current
        loc._on_location(77, 1.0, 2.0, good[1] + 100, 5, 99, -80, 5); self.assertEqual(self.b.peer.lat, good[0])                     # unknown sender
        pa = self.a.messenger.protocol; payload = struct.pack(">iiIB", 950000000, 0, 1766000000, 5)                                 # lat 95 deg, validly encrypted
        frame = pa._build(self.b.address, pa.counter.take(), P.PacketType.LOCATION, payload)
        before = self.b.messenger.protocol.stats["rx_invalid"]; self.b.messenger.protocol.on_frame(frame, -80, 5)
        self.assertEqual(self.b.messenger.protocol.stats["rx_invalid"], before + 1); self.assertEqual(self.b.peer.lat, good[0])

    def test_duplicate_beacon_frame_counts_once(self):
        self.net.hub.channel.inject_next("duplicate"); self.net.run(8)
        self.assertEqual(self.b.messenger.protocol.stats["rx_loc"], 1); self.assertEqual(self.b.messenger.protocol.stats["rx_dup"], 1)

    def test_peer_lost_alert_only_after_beacons_stop(self):
        rec = Rec(); self.b.notifier = rec; self.net.run(8); self.assertIn(("peer", "peer_up"), rec.calls)
        self.a.gps.enabled = False                                                          # A stops beaconing
        self.net.run(120); self.assertEqual(self.b.peer_status(), "Online")                 # < 2.5 x 60 s
        for _ in range(40): self.b.peer.last_seen = (self.b.peer.last_seen or time.time()) - 5; self.b.tick(0)
        self.assertEqual(self.b.peer_status(), "Lost"); self.assertIn(("peer", "peer_lost"), rec.calls)

    def test_text_and_beacons_share_the_channel_without_interfering(self):
        m = self.a.send_text("hello while tracking"); self.assertTrue(self.net.run(20, lambda: m.status == "delivered" and self.b.peer.lat is not None))
        self.assertEqual([x.text for x in self.b.messages], ["hello while tracking"])


class PhysicsTests(unittest.TestCase):
    def test_signal_gets_weaker_with_distance_and_dies_far_away(self):
        results = {}
        for km in (0.2, 20, 80):
            net = Net(physics=True); a, b = net.nodes["a"][0], net.nodes["b"][0]
            a.gps.set_position(20.0, 85.0); b.gps.set_position(20.0, 85.0 + km / 104.6)       # 1 deg lon ~ 104.6 km at 20 N
            net.run(15); results[km] = (b.peer.rssi, b.peer.lat is not None); self.assertAlmostEqual(net.hub.channel.params.distance_m, km * 1000, delta=km * 20); net.close()
        self.assertTrue(results[0.2][1]); self.assertTrue(results[20][1]); self.assertFalse(results[80][1])
        self.assertGreater(results[0.2][0], results[20][0] + 20)


class StateGpsTests(unittest.TestCase):
    def cfg(self, **gps):
        c = json.loads((ROOT / "config" / "node_a.json").read_text()); c["gps"].update(gps); return c

    def test_state_follows_route_and_records_track(self):
        routes = load_routes(ROOT / "config" / "routes.json"); s = DeviceState(self.cfg(noise_m=0.0), None, EventManager(), "A", routes=routes)
        start = (s.lat, s.lon); self.assertEqual(s.gps.mode, "route"); self.assertIn("bhubaneswar_loop", s.gps_description())
        for _ in range(120): s.tick(1.0)
        self.assertGreater(haversine_m(*start, s.lat, s.lon), 500); self.assertGreater(len(s.track), 10); self.assertAlmostEqual(s.speed_kmh, 30, delta=0.1)

    def test_unknown_route_falls_back_to_stationary_with_a_warning(self):
        ev = EventManager(); s = DeviceState(self.cfg(route="nope"), None, ev, "A", routes={}); self.assertEqual(s.gps.mode, "stationary")
        self.assertTrue(any("not found" in e.message for e in ev.entries))

    def test_gps_update_interval_setting_controls_refresh(self):
        s = DeviceState(self.cfg(mode="heading", speed_kmh=36, noise_m=0.0), None, EventManager(), "A"); s.set_setting("gps_interval_s", 10)
        first = s.lon
        for _ in range(5): s.tick(1.0)
        self.assertEqual(s.lon, first)
        for _ in range(6): s.tick(1.0)
        self.assertGreater(s.lon, first)

    def test_gps_off_hides_position_but_keeps_last_known(self):
        s = DeviceState(self.cfg(), None, EventManager(), "A"); lat = s.lat; s.gps_enabled = False
        self.assertFalse(s.gps_valid); self.assertEqual((s.satellites, s.lat), (0, lat)); self.assertIsNone(s.distance_m())


if __name__ == "__main__":
    unittest.main()
