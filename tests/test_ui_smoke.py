import os, shutil, sys, tempfile, unittest
from pathlib import Path
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    import pygame
except ImportError:
    pygame = None


@unittest.skipUnless(pygame, "pygame not installed")
class UiSmoke(unittest.TestCase):
    def setUp(self):
        from core.event_manager import EventManager
        from simulator.node import VirtualNode
        pygame.init(); pygame.display.set_mode((10, 10))
        self.tmp = Path(tempfile.mkdtemp()); shutil.copytree(ROOT / "config", self.tmp / "config"); (self.tmp / "maps" / "desktop").mkdir(parents=True); shutil.copy(ROOT / "maps" / "desktop" / "demo.mbtiles", self.tmp / "maps" / "desktop" / "demo.mbtiles")
        from tools.provision import provision_dev
        provision_dev(self.tmp)        # random development key + fresh counters in the temp project
        self.node = VirtualNode("node_a", self.tmp, EventManager(), "A"); self.node.boot_until = 0

    def tearDown(self):
        self.node.close(); pygame.quit(); shutil.rmtree(self.tmp, ignore_errors=True)

    def tap(self, pos):
        self.node.pointer_down(pos); self.node.pointer_up(pos)

    def test_every_screen_renders_320x240(self):
        for name in ("home", "map", "chat", "settings"):
            self.node.ui.navigate(name)
            self.assertEqual(self.node.render().get_size(), (320, 240))

    def test_bottom_navigation_taps(self):
        for x, name in ((40, "home"), (120, "map"), (200, "chat"), (280, "settings")):
            self.tap((x, 220)); self.assertEqual(self.node.ui.current, name)

    def test_chat_typing_and_send(self):
        self.node.ui.navigate("chat"); chat = self.node.ui.screens["chat"]; self.node.render()
        self.tap(chat._layout()[1].center); self.assertTrue(chat.focus); self.node.render()
        for ch in "hi":
            key = next(k for k in chat.kb.keys if k.action == ("char", ch)); self.tap(key.rect.center)
        self.assertEqual(chat.input, "hi")
        enter = next(k for k in chat.kb.keys if k.action == ("enter",)); self.tap(enter.rect.center)
        self.assertEqual([m.text for m in self.node.state.messages], ["hi"])
        self.assertEqual(self.node.state.messages[0].status, "sending")  # handed to the protocol; no link in this test, so never "delivered"
        self.node.render()

    def test_chat_limit_150(self):
        chat = self.node.ui.screens["chat"]
        for _ in range(200): chat._type("a")
        self.assertEqual(len(chat.input), 150)

    def test_map_zoom_pan_and_centering(self):
        self.node.ui.navigate("map"); m = self.node.ui.screens["map"]; self.node.render()
        z = m.zoom; self.tap((300, 41)); self.assertEqual(m.zoom, z + 1)
        cx = m.cx; self.node.pointer_down((100, 100)); self.node.pointer_move((140, 100)); self.node.pointer_up((140, 100))
        self.assertLess(m.cx, cx)
        self.tap((34, 180))  # "Me" chip must not crash
        other = type(self.node)("node_b", self.tmp, self.node.events, "B"); other.boot_until = 0
        self.node.state.demo_share_position(other.state); self.tap((154, 180)); self.node.render()

    def test_settings_sliders_and_toggle(self):
        self.node.ui.navigate("settings"); self.node.render()
        st, s = self.node.state, self.node.ui.screens["settings"]
        by_n = lambda n: next(x for x in s._sliders if x[1] == n)
        rect, _, _ = by_n(6); self.tap((rect.x + 6, rect.centery)); self.assertEqual(st.gps_interval_s, 1)       # GPS interval: first stop
        rect, _, _ = by_n(5); self.tap((rect.right - 6, rect.centery)); self.assertEqual(st.beacon_interval_s, 300)  # beacon: last stop
        s.scroll = 120; self.node.render(); st.brightness = 50
        rect, _, _ = by_n(10); self.tap((rect.right - 6, rect.centery)); self.assertEqual(st.brightness, 100)
        s.scroll = 200; self.node.render(); before = (st.sound, st.location_logging, st.wifi_enabled, st.discord_enabled)
        self.assertTrue(s._hits); self.tap(s._hits[0][0].center)
        self.assertNotEqual(before, (st.sound, st.location_logging, st.wifi_enabled, st.discord_enabled))

    def test_map_follows_self_until_panned_and_chips_refollow(self):
        self.node.ui.navigate("map"); m = self.node.ui.screens["map"]; self.node.render()
        self.assertEqual(m.follow, "me")
        self.node.state.gps.set_position(20.5, 86.0); self.node.state.tick(1.0); self.node.ui.update(0.1)
        self.assertAlmostEqual(m._center_latlon()[0], 20.5, places=3)               # view followed the node
        self.node.pointer_down((100, 100)); self.node.pointer_move((140, 100)); self.node.pointer_up((140, 100)); self.assertIsNone(m.follow)
        self.tap((34, 180)); self.assertEqual(m.follow, "me")
        self.node.state.demo_set_peer("Bravo", 20.6, 86.1); self.tap((154, 180)); self.assertEqual(m.follow, "both"); self.node.render()
        self.node.state.peer_track.append((20.6, 86.1)); self.node.state.peer_track.append((20.61, 86.11)); self.node.render()

    def test_map_shows_real_tiles_asynchronously_and_obeys_zoom_limits(self):
        import time
        self.assertTrue(self.node.tiles.available and self.node.tiles.demo)              # no odisha.mbtiles in the temp root -> demo fallback
        self.node.ui.navigate("map"); m = self.node.ui.screens["map"]; self.assertEqual((m.minz, m.maxz), (5, 10))
        end = time.time() + 5
        while time.time() < end and self.node.tiles.stats["loaded"] == 0:
            self.node.render(); time.sleep(0.02)
        self.assertGreater(self.node.tiles.stats["loaded"], 0)
        x, y = __import__("core.geo", fromlist=["x"]).latlon_to_tile(self.node.state.lat, self.node.state.lon, m.zoom)
        self.assertIsInstance(self.node.tiles.get(m.zoom, x, y), pygame.Surface)
        for _ in range(8): m.on_wheel((100, 100), 1)
        self.assertEqual(m.zoom, 10)                                                         # cannot zoom past the map's maxzoom
        self.assertEqual(self.node.tiles.stats["errors"], 0); self.node.render()

    def test_missing_map_is_reported_never_replaced_by_online_tiles(self):
        from simulator.node import VirtualNode
        (self.tmp / "maps" / "desktop" / "demo.mbtiles").unlink()
        n = VirtualNode("node_b", self.tmp, self.node.events, "B"); n.boot_until = 0
        self.assertFalse(n.tiles.available); n.ui.navigate("map"); n.render()
        self.assertTrue(any("No offline map" in e.message for e in self.node.events.entries)); n.close()

    def test_chat_history_and_settings_survive_a_node_restart_and_clear_needs_two_taps(self):
        st = self.node.state; m = st.send_text("remember me"); st.add_incoming("hello back", "Bravo", msg_id=77)
        self.node.restart(); st = self.node.state
        self.assertEqual([(x.direction, x.text) for x in st.messages], [("out", "remember me"), ("in", "hello back")]); self.assertEqual(st.unread, 1)
        self.node.ui.navigate("settings"); s = self.node.ui.screens["settings"]; self.node.render()
        self.assertIn("2 msgs", st.storage_summary())
        s.scroll = 400; self.node.render(); rows = [r for r, cb in s._hits if cb == s._clear_tap]; self.assertTrue(rows)
        self.tap(rows[0].center); self.assertEqual(len(st.messages), 2)                 # first tap only arms
        self.tap(rows[0].center); self.assertEqual(st.messages, [])                     # second tap within 3 s clears

    def test_node_without_a_usable_counter_is_blocked_visibly_and_never_sends_plaintext(self):
        (self.tmp / "data" / "node_a" / "counter.json").unlink(); self.node.restart(); st = self.node.state
        self.assertFalse(st.crypto.ok); self.assertIn("OFF", st.crypto.short())
        self.node.ui.navigate("chat"); chat = self.node.ui.screens["chat"]; self.node.render()
        chat.input = "hello"; chat._send(); self.assertEqual(st.messages, [])                  # refused, not queued as if it were on its way
        self.node.ui.navigate("settings"); self.node.render(); self.node.ui.navigate("home"); self.node.render()
        self.assertTrue(any("ENCRYPTION UNAVAILABLE" in e.message for e in self.node.events.entries))

    def test_encrypted_node_shows_its_key_in_settings_and_status(self):
        st = self.node.state; self.assertTrue(st.crypto.ok); self.assertIn("DEV", st.crypto.short())
        from simulator.node_app import build_status
        b = build_status(self.node); self.assertTrue(b["crypto_ok"]); self.assertIn("AES-256-GCM", b["crypto"]); self.node.ui.navigate("settings"); self.node.render()

    def test_gps_commands_from_controller(self):
        from simulator.node_app import apply_command, build_status
        g = self.node.state.gps
        apply_command(self.node, {"cmd": "set_gps_mode", "mode": "heading", "course": 45}); self.assertEqual(g.mode, "heading")
        apply_command(self.node, {"cmd": "set_gps_speed", "value": 50}); self.assertEqual(g.speed_kmh, 50)
        apply_command(self.node, {"cmd": "set_position", "lat": 21.0, "lon": 86.0}); self.assertEqual((g.mode, g.true_lat), ("stationary", 21.0))
        apply_command(self.node, {"cmd": "set_route", "name": "cuttack_road"}); self.assertEqual(g.route.name, "cuttack_road")
        apply_command(self.node, {"cmd": "toggle_gps_signal"}); self.assertFalse(self.node.state.gps_valid)
        apply_command(self.node, {"cmd": "set_route", "name": "nope"}); apply_command(self.node, {"cmd": "set_position", "lat": 99, "lon": 0})
        st = build_status(self.node); self.assertTrue(st["signal_lost"]); self.assertEqual(st["gps_source"], "simulated"); self.assertIn("bhubaneswar_loop", st["routes"])

    def test_hub_commands_applied(self):
        from simulator.node_app import apply_command, build_status
        apply_command(self.node, {"cmd": "toggle_radio"}); self.assertFalse(self.node.state.radio_connected)
        apply_command(self.node, {"cmd": "set_screen", "screen": "map"}); self.assertEqual(self.node.ui.current, "map")
        apply_command(self.node, {"cmd": "demo_peer", "name": "Bravo", "lat": 20.5, "lon": 85.9})
        self.assertTrue(self.node.state.peer_position_known())
        apply_command(self.node, {"cmd": "bogus"}); apply_command(self.node, {"cmd": "set_battery", "value": "x"})
        self.assertEqual(build_status(self.node)["screen"], "map")


if __name__ == "__main__":
    unittest.main()
