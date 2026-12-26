"""End-to-end without pygame: two nodes (state + messenger + protocol + radio) <-> hub channel on a fake clock."""
import json, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.device_manager import DeviceState
from core.event_manager import EventManager
from communication.counter import MessageCounter
from core.message_manager import build_messenger
from tests.helpers import KS
from simulator.hub import Hub


class Clock:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t


class FakeLink:
    connected = True
    def __init__(self): self.tx = []
    def send_tx(self, seq, frame): self.tx.append({"seq": seq, "data": frame.hex()})


class Net:
    def __init__(self, seed=1, physics=False, storage=False):
        self.physics, self.storage = physics, storage
        self.clock, self.tmp = Clock(), tempfile.TemporaryDirectory()
        self.hub = Hub(Path("."), clock=self.clock, seed=seed); self.nodes = {}
        for k in "ab": self.nodes[k] = self._make(k, FakeLink())

    def _make(self, k, link):
        cfg = json.loads((ROOT / "config" / f"node_{k}.json").read_text()); cfg["protocol"] = {"ack_timeout_s": 2.0, "max_retries": 3}
        st = DeviceState(cfg, None, EventManager(), k.upper()); d = Path(self.tmp.name) / k; d.mkdir(exist_ok=True)
        if self.storage:
            from storage.chat_storage import ChatStorage
            from storage.filesystem import LocalFileSystem
            from storage.location_logger import LocationLogger
            cs = ChatStorage(d / "chat.db", st.log)
            st.attach_storage(cs, LocationLogger(LocalFileSystem(d), st.node_id, enabled=lambda: st.location_logging, log=st.log))
        if not (d / "counter.json").exists():  # first start of this node = provisioning; a restart finds the file
            MessageCounter.initialize(d / "counter.json", KS.key_id)
        build_messenger(st, link, d, self.clock, keyset=KS)
        return st, link

    def restart(self, k):
        """Power-cycle a node: flush/close its storage, then build a brand-new node from the same data folder."""
        st, link = self.nodes[k]
        if st.storage is not None:
            st.location_logger.close(); st.storage.close()
        self.nodes[k] = self._make(k, link)
        return self.nodes[k][0]

    def step(self, dt=0.05):
        self.clock.t += dt
        for k, (st, link) in self.nodes.items():
            st.tick(dt)
            status = {"address": st.address, "name": st.name, "gps": True, "lat": st.lat, "lon": st.lon}
            if self.physics:
                status["true_lat"], status["true_lon"] = st.gps.true_position
            tx, link.tx = link.tx, []
            resp = self.hub.report(k, {"status": status, "log": [], "tx": tx})
            for cmd in resp["commands"]: st.messenger.handle_radio_event(cmd)
            st.messenger.poll()
        self.hub.advance()

    def run(self, seconds, until=None):
        for _ in range(int(seconds / 0.05)):
            self.step()
            if until and until(): return True
        return until is None

    def close(self):
        for st, _ in self.nodes.values():
            if st.storage is not None: st.storage.close()
        self.tmp.cleanup()


class IntegrationTests(unittest.TestCase):
    def setUp(self): self.net = Net(); self.a, self.b = self.net.nodes["a"][0], self.net.nodes["b"][0]
    def tearDown(self): self.net.close()
    def msgs(self, st): return [(m.direction, m.text, m.status) for m in st.messages]

    def test_two_way_messaging_with_ack(self):
        self.net.run(0.2); m = self.a.send_text("hello bravo")
        self.assertTrue(self.net.run(10, lambda: m.status == "delivered"))
        self.assertEqual(self.msgs(self.b), [("in", "hello bravo", "received")])
        r = self.b.send_text("hi alpha"); self.assertTrue(self.net.run(10, lambda: r.status == "delivered"))
        self.assertIn(("in", "hi alpha", "received"), self.msgs(self.a))
        self.assertEqual(self.b.peer_status(), "Online"); self.assertLess(self.b.peer.rssi, 0)
        pk = list(self.net.hub.packets)
        self.assertEqual([p["type"] for p in pk], ["TEXT", "ACK", "TEXT", "ACK"])
        self.assertEqual((pk[0]["ack"], pk[1]["note"], pk[0]["enc"]), ("ACK seen (inferred)", "payload encrypted", "AES-256-GCM")); self.assertTrue(all(p["airtime_ms"] for p in pk))
        self.assertTrue(pk[0]["result"].startswith("delivered"))

    def test_lost_text_is_retried_and_delivered(self):
        self.net.hub.channel.inject_next("drop"); m = self.a.send_text("retry me")
        self.assertTrue(self.net.run(20, lambda: m.status == "delivered")); self.assertGreaterEqual(m.retries, 1)
        self.assertEqual(len(self.b.messages), 1)
        texts = [p for p in self.net.hub.packets if p["type"] == "TEXT"]; self.assertEqual(len({p["hex"] for p in texts}), 1)  # identical bytes
        self.assertEqual([p["retx"] for p in texts], list(range(len(texts))))

    def test_lost_ack_does_not_duplicate_the_chat_message(self):
        m = self.a.send_text("only once")
        self.net.run(10, lambda: len(self.b.messages) == 1); self.net.hub.channel.inject_next("drop")   # the ACK now on its way is lost
        self.assertTrue(self.net.run(30, lambda: m.status == "delivered"))
        self.assertEqual(len(self.b.messages), 1); self.assertGreaterEqual(self.b.messenger.protocol.stats["rx_dup"], 1)

    def test_corrupted_packet_rejected_then_retry_succeeds(self):
        self.net.hub.channel.inject_next("corrupt"); m = self.a.send_text("garbled?")
        self.assertTrue(self.net.run(30, lambda: m.status == "delivered")); self.assertGreaterEqual(self.b.messenger.protocol.stats["rx_invalid"] + self.b.messenger.protocol.stats["rx_auth_fail"], 1)   # a flipped bit fails GCM authentication
        self.assertEqual(self.msgs(self.b), [("in", "garbled?", "received")])

    def test_injected_duplicate_shows_once(self):
        self.net.hub.channel.inject_next("duplicate"); m = self.a.send_text("dup test")
        self.net.run(15, lambda: m.status == "delivered"); self.net.run(2)
        self.assertEqual(len(self.b.messages), 1); self.assertEqual(self.b.messenger.protocol.stats["rx_dup"], 1)

    def test_total_loss_fails_honestly_and_manual_retry_recovers(self):
        self.net.hub.channel.params.loss_pct = 100; m = self.a.send_text("into the void")
        self.assertTrue(self.net.run(60, lambda: m.status == "failed")); self.assertEqual(m.retries, 3); self.assertEqual(self.b.messages, [])
        self.net.hub.channel.params.loss_pct = 0; self.a.retry(m)
        self.assertTrue(self.net.run(20, lambda: m.status == "delivered")); self.assertEqual(len(self.b.messages), 1)

    def test_disconnected_radio_never_fakes_delivery(self):
        self.a.radio_connected = False; m = self.a.send_text("offline")
        self.assertTrue(self.net.run(60, lambda: m.status == "failed")); self.assertEqual(self.b.messages, [])
        self.assertEqual([p for p in self.net.hub.packets if p["type"] == "TEXT"], [])  # the text never reached the air (B's own beacons may)

    def test_receiver_radio_off_means_no_ack_and_failure(self):
        self.b.radio_connected = False; m = self.a.send_text("is anyone there")
        self.assertTrue(self.net.run(60, lambda: m.status == "failed")); self.assertEqual(self.b.messages, [])

    def test_weak_signal_blocks_delivery(self):
        self.net.close(); self.net = Net(physics=True); self.a, self.b = self.net.nodes["a"][0], self.net.nodes["b"][0]
        self.net.hub.channel.params.signal_quality = 0; m = self.a.send_text("too weak")
        self.assertTrue(self.net.run(60, lambda: m.status == "failed"))
        self.assertTrue(any("weak signal" in p["result"] for p in self.net.hub.packets))

    def test_simultaneous_senders_share_the_channel(self):
        m1, m2 = self.a.send_text("from A"), self.b.send_text("from B")
        self.assertTrue(self.net.run(20, lambda: m1.status == m2.status == "delivered"))
        self.assertEqual(self.net.hub.channel.stats["tx"], 4)

    def test_tx_state_battery_drain_and_unread(self):
        self.a.send_text("x"); seen_tx = False
        for _ in range(40):
            self.net.step(); seen_tx = seen_tx or self.a.radio_tx_active
        self.assertTrue(seen_tx); self.assertEqual(self.b.unread, 1)
        self.a.battery_pct = 50.0; self.a.tick(60); idle = 50.0 - self.a.battery_pct
        self.a.battery_pct = 50.0; self.a.messenger.radio._tx_active = True; self.a.tick(60); tx = 50.0 - self.a.battery_pct
        self.assertAlmostEqual(tx - idle, self.a.tx_extra_drain_per_min, places=3)


if __name__ == "__main__":
    unittest.main()
