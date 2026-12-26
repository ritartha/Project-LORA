import json, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.device_manager import DeviceState, MAX_TEXT
from core.event_manager import EventManager


def make(tmp=None):
    cfg = json.loads((ROOT / "config" / "node_a.json").read_text())
    path = Path(tmp) / "config.json" if tmp else None
    return DeviceState(cfg, path, EventManager(), "A")


class StateTests(unittest.TestCase):
    def test_outgoing_is_queued_never_delivered(self):
        s = make(); m = s.add_outgoing("  hello ")
        self.assertEqual((m.text, m.status, m.direction), ("hello", "queued", "out"))
        self.assertIsNone(s.add_outgoing("   "))

    def test_length_limit(self):
        s = make(); s.add_outgoing("x" * MAX_TEXT)
        with self.assertRaises(ValueError): s.add_outgoing("x" * (MAX_TEXT + 1))

    def test_unread_counts_only_when_chat_hidden(self):
        s = make(); s.add_incoming("a", "B"); s.add_incoming("b", "B"); self.assertEqual(s.unread, 2)
        s.unread = 0; s.chat_visible = True; s.add_incoming("c", "B"); self.assertEqual(s.unread, 0)

    def test_retry_only_from_failed(self):
        s = make(); m = s.add_outgoing("x"); s.retry(m); self.assertEqual(m.status, "queued")
        m.status = "failed"; s.retry(m); self.assertEqual(m.status, "queued")

    def test_peer_distance_requires_fix_and_position(self):
        s, o = make(), make(); o.lat, o.lon = s.lat + 0.1, s.lon
        self.assertIsNone(s.distance_m()); self.assertEqual(s.peer_status(), "Never seen")
        s.demo_share_position(o); self.assertAlmostEqual(s.distance_m(), 11119, delta=60)
        self.assertEqual(s.peer_status(), "Online")
        s.gps_enabled = False; self.assertIsNone(s.distance_m()); self.assertEqual(s.satellites, 0)
        s.radio_connected = False; self.assertEqual(s.peer_status(), "Radio off")

    def test_settings_validation_and_node_id_locked(self):
        s = make()
        self.assertFalse(s.set_setting("node_id", "HACK")); self.assertEqual(s.node_id, "NODE_01")
        self.assertFalse(s.set_setting("gps_interval_s", 7)); self.assertTrue(s.set_setting("gps_interval_s", 30))
        s.set_setting("brightness", 1); self.assertEqual(s.brightness, 10)
        self.assertFalse(s.set_setting("name", "   ")); self.assertFalse(s.set_setting("radio", 1))

    def test_settings_persist(self):
        with tempfile.TemporaryDirectory() as d:
            s = make(d); s.set_setting("name", "Zulu"); s.set_setting("sound", False)
            saved = json.loads((Path(d) / "config.json").read_text())
            self.assertEqual((saved["name"], saved["sound"], saved["node_id"]), ("Zulu", False, "NODE_01"))

    def test_battery(self):
        s = make(); p = s.battery_pct; s.tick(60); self.assertLess(s.battery_pct, p)
        s.charging = True; q = s.battery_pct; s.tick(60); self.assertGreater(s.battery_pct, q)
        s.battery_pct = 99.9; s.tick(600); self.assertEqual(s.battery_pct, 100.0)


if __name__ == "__main__":
    unittest.main()
