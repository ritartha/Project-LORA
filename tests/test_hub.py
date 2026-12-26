import json, sys, threading, time, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simulator.hub import Hub, make_handler


class HubTests(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(Path("."))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub)); self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close()

    def post(self, path, obj):
        req = urllib.request.Request(self.base + path, json.dumps(obj).encode(), {"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    def report(self, k, **status):
        base = dict(name=k.upper(), id="N", gps=True, lat=20.0, lon=85.0)
        base.update(status)
        return self.post(f"/hub/report/{k}", {"status": base, "log": [{"ts": time.time(), "src": k.upper(), "lvl": "INFO", "msg": "hello"}]})

    def state(self):
        return json.loads(urllib.request.urlopen(self.base + "/api/state").read())

    def test_page_and_offline_state(self):
        self.assertIn(b"<html", urllib.request.urlopen(self.base + "/").read())
        st = self.state(); self.assertFalse(st["nodes"]["a"]["online"])

    def test_report_marks_online_and_collects_log(self):
        self.report("a"); st = self.state()
        self.assertTrue(st["nodes"]["a"]["online"]); self.assertFalse(st["nodes"]["b"]["online"])
        self.assertTrue(any(e["msg"] == "hello" and e["src"] == "A" for e in st["log"]))

    def test_commands_are_delivered_once(self):
        self.report("a")
        self.post("/api/action", {"action": "toggle_radio", "node": "a"})
        self.post("/api/action", {"action": "toggle_wifi_range", "node": "a"}); self.post("/api/action", {"action": "discord_test", "node": "a"})
        self.post("/api/action", {"action": "set_battery", "node": "a", "value": 150})
        cmds = self.report("a")["commands"]
        self.assertEqual([c["cmd"] for c in cmds], ["toggle_radio", "toggle_wifi_range", "discord_test", "set_battery"]); self.assertEqual(cmds[3]["value"], 100.0)
        self.assertEqual(self.report("a")["commands"], [])

    def test_offline_and_invalid_actions_rejected(self):
        for body in ({"action": "toggle_gps", "node": "a"},          # offline
                     {"action": "nope", "node": "a"}, {"action": "toggle_gps", "node": "z"}):
            self.report("b")
            with self.assertRaises(urllib.error.HTTPError) as cm: self.post("/api/action", body)
            self.assertEqual(cm.exception.code, 400)
        self.report("a")
        with self.assertRaises(urllib.error.HTTPError): self.post("/api/action", {"action": "set_screen", "node": "a", "screen": "bogus"})

    def test_pause_is_broadcast_in_reply(self):
        self.report("a"); self.post("/api/action", {"action": "pause"})
        self.assertTrue(self.report("a")["paused"]); self.post("/api/action", {"action": "pause"})
        self.assertFalse(self.report("a")["paused"])

    def test_demo_share_needs_both_nodes_then_cross_sends_positions(self):
        self.report("a", lat=20.1, lon=85.1)
        with self.assertRaises(urllib.error.HTTPError): self.post("/api/action", {"action": "demo_share"})
        self.report("b", lat=20.5, lon=85.9)
        self.post("/api/action", {"action": "demo_share"})
        ca = self.report("a", lat=20.1, lon=85.1)["commands"][0]; cb = self.report("b", lat=20.5, lon=85.9)["commands"][0]
        self.assertEqual((ca["cmd"], ca["lat"]), ("demo_peer", 20.5)); self.assertEqual(cb["lon"], 85.1)

    def test_channel_params_injection_and_packet_api(self):
        self.post("/api/action", {"action": "set_param", "param": "loss_pct", "value": 30})
        self.post("/api/action", {"action": "inject", "kind": "drop"})
        ch = self.state()["channel"]; self.assertEqual(ch["loss_pct"], 30); self.assertEqual(ch["pending_inject"]["drop"], 1)
        for bad in ({"action": "set_param", "param": "loss_pct", "value": 101}, {"action": "set_param", "param": "bogus", "value": 1},
                    {"action": "inject", "kind": "explode"}):
            with self.assertRaises(urllib.error.HTTPError): self.post("/api/action", bad)
        from communication import packet as P
        from tests.helpers import cipher
        h = P.encode_header(2, 1, 9, P.PacketType.TEXT, 2); w, t = cipher(1).seal(h, b"hi")
        self.post("/hub/report/a", {"status": {"address": 1}, "log": [], "tx": [{"seq": 1, "data": P.assemble(h, w, t).hex()}, {"seq": 2, "data": "zz"}]})
        got = json.loads(urllib.request.urlopen(self.base + "/api/packets?since=0").read())
        self.assertEqual(len(got["packets"]), 1); rec = got["packets"][0]
        self.assertEqual((rec["type"], rec["msg_id"], rec["src"], rec["size"]), ("TEXT", 9, "A", len(P.assemble(h, w, t))))
        self.assertEqual(json.loads(urllib.request.urlopen(self.base + f"/api/packets?since={got['rev']}").read())["packets"], [])

    def test_gps_commands_validated_and_forwarded(self):
        self.report("a", routes=["loop1"])
        self.post("/api/action", {"action": "set_gps_mode", "node": "a", "mode": "heading", "course": 400})
        self.post("/api/action", {"action": "set_gps_speed", "node": "a", "value": 40})
        self.post("/api/action", {"action": "set_position", "node": "a", "lat": 20.5, "lon": 85.5})
        self.post("/api/action", {"action": "set_route", "node": "a", "name": "loop1"})
        self.post("/api/action", {"action": "toggle_gps_signal", "node": "a"}); self.post("/api/action", {"action": "beacon_now", "node": "a"})
        cmds = self.report("a", routes=["loop1"])["commands"]
        self.assertEqual([c["cmd"] for c in cmds], ["set_gps_mode", "set_gps_speed", "set_position", "set_route", "toggle_gps_signal", "beacon_now"])
        self.assertEqual(cmds[0]["course"], 40.0)
        for bad in ({"action": "set_gps_mode", "mode": "flying"}, {"action": "set_gps_speed", "value": 500}, {"action": "set_gps_speed", "value": "fast"},
                    {"action": "set_position", "lat": 95, "lon": 0}, {"action": "set_position", "lat": "x", "lon": 0}, {"action": "set_route", "name": "nope"}):
            with self.assertRaises(urllib.error.HTTPError): self.post("/api/action", dict(bad, node="a"))

    def test_radio_distance_comes_from_true_positions(self):
        self.report("a", true_lat=20.0, true_lon=85.0); self.report("b", true_lat=20.0, true_lon=85.1)
        self.hub.advance(); ch = self.state()["channel"]
        self.assertTrue(ch["distance_known"]); self.assertAlmostEqual(ch["distance_m"], 10460, delta=100)
        self.report("a", true_lat=None, true_lon=None); self.hub.advance(); self.assertFalse(self.state()["channel"]["distance_known"])

    def test_gps_log_export_merges_days_with_one_header_and_skips_damage(self):
        import tempfile
        from storage.location_logger import COLUMNS
        head = ",".join(COLUMNS)
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d) / "data" / "node_a" / "logs"; logs.mkdir(parents=True)
            (logs / "2026-12-19.csv").write_text(head + "\n2026-12-19T10:00:00Z,NODE_01,gps_sim,20.3,85.8,,,8,,,,\n")
            (logs / "2026-12-20.csv").write_text(head + "\n2026-12-20T10:00:00Z,NODE_01,gps_sim,20.4,85.9,,,8,,,,\n2026-12-20T10:00:10Z,NODE_01,gps_sim,20.5")   # half-written
            (logs / "2026-12-21.csv").write_text("not,the,right,header\n1,2,3,4\n")
            hub = Hub(Path(d)); out = hub.merged_log("a").decode().splitlines()
            self.assertEqual(out[0], head); self.assertEqual(len(out), 3); self.assertEqual([r.split(",")[0] for r in out[1:]], ["2026-12-19T10:00:00Z", "2026-12-20T10:00:00Z"])
            self.assertTrue(any("unexpected CSV header" in e["msg"] for e in hub.snapshot()["log"]))
            with self.assertRaises(FileNotFoundError): hub.merged_log("b")
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub)); httpd.daemon_threads = True; threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                r = urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/logs/a.csv")
                self.assertIn("attachment", r.headers["Content-Disposition"]); self.assertEqual(r.read().decode().splitlines()[0], head)
                with self.assertRaises(urllib.error.HTTPError) as cm: urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/logs/b.csv")
                self.assertEqual(cm.exception.code, 404)
            finally: httpd.shutdown(); httpd.server_close()

    def test_clear_chat_command_is_accepted(self):
        self.report("a"); self.post("/api/action", {"action": "clear_chat", "node": "a"}); self.assertEqual(self.report("a")["commands"][0]["cmd"], "clear_chat")


if __name__ == "__main__":
    unittest.main()
