import json, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import notifier as N
from core.device_manager import DeviceState
from core.event_manager import EventManager

URL = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz_ABCDEFGH-1234"


class FakeClock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def make(post, online=True, enabled=True, cats=None, url=URL):
    clock = FakeClock(); st = {"online": online, "enabled": enabled}
    n = N.DiscordNotifier(url, cats if cats is not None else {"low_battery": True, "message": False, "peer": True},
                          lambda: st["enabled"], lambda: st["online"], lambda: "Alpha (NODE_01)", post, clock=clock)
    return n, st, clock


class NotifierTests(unittest.TestCase):
    def test_webhook_validation(self):
        self.assertTrue(N.validate_webhook(URL))
        for bad in ("", None, "http://discord.com/api/webhooks/123456789012345678/" + "a" * 30,
                    "https://evil.example/api/webhooks/123456789012345678/" + "a" * 30,
                    "https://discord.com.evil.io/api/webhooks/123456789012345678/" + "a" * 30):
            self.assertFalse(N.validate_webhook(bad))

    def test_load_webhook_from_file_and_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ.pop("LORA_DISCORD_WEBHOOK", None); os.environ.pop("LORA_DISCORD_WEBHOOK_A", None)
            self.assertIsNone(N.load_webhook(Path(d), "a"))
            (Path(d) / "secrets.json").write_text(json.dumps({"discord_webhook_url": "https://example.com/x"}))
            self.assertIsNone(N.load_webhook(Path(d), "a"))
            (Path(d) / "secrets.json").write_text(json.dumps({"discord_webhook_url": URL}))
            self.assertEqual(N.load_webhook(Path(d), "a"), URL)

    def test_opt_in_and_categories(self):
        n, st, _ = make(lambda u, p: (204, None))
        self.assertFalse(n.enqueue("message", "hi"))            # category off
        self.assertTrue(n.enqueue("low_battery", "low"))
        st["enabled"] = False; self.assertFalse(n.enqueue("low_battery", "x"))
        n2, _, _ = make(lambda u, p: (204, None), url=None); self.assertFalse(n2.enqueue("low_battery", "x"))

    def test_buffers_while_offline_then_sends_with_safe_payload(self):
        sent = []
        n, st, clock = make(lambda u, p: (sent.append((u, p)) or (204, None)), online=False)
        n.enqueue("low_battery", "@everyone battery low")
        self.assertEqual(n.deliver_one(), "offline"); self.assertEqual(n.queued, 1); self.assertEqual(n.sent, 0)
        st["online"] = True; self.assertEqual(n.deliver_one(), "sent")
        self.assertEqual((n.sent, n.queued), (1, 0))
        url, p = sent[0]; self.assertEqual(url, URL); self.assertEqual(p["allowed_mentions"], {"parse": []})
        self.assertEqual(p["username"], "Alpha (NODE_01)")

    def test_rate_limit_and_429_retry_after(self):
        replies = [(429, 5.0), (204, None)]
        n, _, clock = make(lambda u, p: replies.pop(0))
        n.enqueue("low_battery", "a")
        self.assertEqual(n.deliver_one(), "retry"); self.assertEqual(n.deliver_one(), "wait")
        clock.t += 5.1; self.assertEqual(n.deliver_one(), "sent")

    def test_failures_are_counted_never_counted_as_sent(self):
        def boom(u, p): raise OSError("down")
        n, _, clock = make(boom); n.enqueue("low_battery", "a")
        res = []
        for _ in range(3):
            res.append(n.deliver_one()); clock.t += 30
        self.assertEqual(res, ["retry", "retry", "failed"]); self.assertEqual((n.sent, n.failed, n.queued), (0, 1, 0))
        self.assertIn("network", n.last_error)

    def test_dead_webhook_disables_notifier(self):
        n, _, _ = make(lambda u, p: (404, None)); n.enqueue("low_battery", "a"); n.enqueue("low_battery", "b")
        self.assertEqual(n.deliver_one(), "fatal"); self.assertFalse(n.configured); self.assertEqual(n.queued, 0)
        self.assertFalse(n.enqueue("low_battery", "c")); self.assertEqual(n.status_text(), "webhook rejected")

    def test_cooldown_and_queue_bound(self):
        n, _, clock = make(lambda u, p: (204, None))
        self.assertTrue(n.enqueue("low_battery", "a", key="k", cooldown_s=60)); self.assertFalse(n.enqueue("low_battery", "a", key="k", cooldown_s=60))
        clock.t += 61; self.assertTrue(n.enqueue("low_battery", "a", key="k", cooldown_s=60))
        n3, _, _ = make(lambda u, p: (204, None))
        for i in range(N.MAX_QUEUE + 5): n3.enqueue("low_battery", str(i))
        self.assertEqual((n3.queued, n3.dropped), (N.MAX_QUEUE, 5))

    def test_send_test_messages(self):
        n, st, _ = make(lambda u, p: (204, None), online=False)
        self.assertIn("queued", n.send_test()); self.assertIn("waiting", n.send_test())
        st["enabled"] = False; self.assertIn("switched off", n.send_test())
        self.assertIn("no webhook", make(lambda u, p: (204, None), url=None)[0].send_test())

    def test_default_post_against_local_server(self):
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if body["content"] == "limit":
                    data = b'{"retry_after": 3.5}'; self.send_response(429); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
                else:
                    self.send_response(204); self.end_headers()
            def log_message(self, *a): pass
        srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/x"
            self.assertEqual(N.default_post(url, {"content": "ok"}), (204, None))
            self.assertEqual(N.default_post(url, {"content": "limit"}), (429, 3.5))
        finally:
            srv.shutdown(); srv.server_close()
        with self.assertRaises(OSError): N.default_post("http://127.0.0.1:1/x", {"content": "x"}, timeout=1)


class Rec:
    def __init__(self): self.calls = []
    def enqueue(self, cat, text, key=None, cd=0.0, force=False): self.calls.append((cat, text, key)); return True


def state():
    cfg = json.loads((ROOT / "config" / "node_a.json").read_text()); s = DeviceState(cfg, None, EventManager(), "A"); s.notifier = Rec(); return s


class StateAlertTests(unittest.TestCase):
    def test_battery_alerts_fire_once_and_rearm(self):
        s = state(); s.battery_pct = 19.9; s.tick(0); s.tick(0)
        self.assertEqual([c[2] for c in s.notifier.calls], ["b20"])
        s.battery_pct = 9.0; s.tick(0); s.tick(0); self.assertEqual([c[2] for c in s.notifier.calls], ["b20", "b10"])
        s.battery_pct = 50; s.tick(0); s.battery_pct = 15; s.tick(0); self.assertEqual(s.notifier.calls[-1][2], "b20")

    def test_no_battery_alert_while_charging(self):
        s = state(); s.charging = True; s.battery_pct = 5; s.tick(0); self.assertEqual(s.notifier.calls, [])

    def test_peer_transitions(self):
        import time
        s = state(); s.tick(0); self.assertEqual(s.notifier.calls, [])
        o = state(); s.demo_share_position(o); s.tick(0)
        self.assertEqual(s.notifier.calls[-1][2], "peer_up")
        s.peer.last_seen = time.time() - 1000; s.tick(0); self.assertEqual(s.notifier.calls[-1][2], "peer_up")   # no beacons yet: silence is not "lost"
        s.peer.last_seen = time.time(); s.tick(0); s.link_monitoring = True
        s.peer.last_seen = time.time() - 1000; s.tick(0); self.assertEqual(s.notifier.calls[-1][2], "peer_lost")
        n = len(s.notifier.calls); s.radio_connected = False; s.tick(0); self.assertEqual(len(s.notifier.calls), n)  # radio off != peer lost

    def test_incoming_message_offered_to_notifier_and_wifi_flags(self):
        s = state(); s.add_incoming("hello", "Bravo"); self.assertEqual(s.notifier.calls[-1], ("message", "Bravo: hello", None))
        self.assertTrue(s.wifi_connected); s.wifi_in_range = False; self.assertFalse(s.wifi_connected); self.assertEqual(s.wifi_status(), "Searching\u2026")
        s.set_setting("wifi_enabled", False); self.assertEqual(s.wifi_status(), "Off")


if __name__ == "__main__":
    unittest.main()
