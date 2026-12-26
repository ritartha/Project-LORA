import csv, io, sys, time, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_integration import Net


class Rec:
    def __init__(self): self.calls = []
    def enqueue(self, cat, text, key=None, cd=0.0, force=False): self.calls.append((cat, key)); return True


class PersistenceTests(unittest.TestCase):
    def setUp(self): self.net = Net(storage=True); self.a, self.b = self.net.nodes["a"][0], self.net.nodes["b"][0]
    def tearDown(self): self.net.close()
    def view(self, st): return [(m.direction, m.text, m.status) for m in st.messages]

    def test_chat_history_and_unread_survive_a_restart(self):
        m = self.a.send_text("hello bravo"); self.assertTrue(self.net.run(10, lambda: m.status == "delivered"))
        r = self.b.send_text("hi alpha"); self.assertTrue(self.net.run(10, lambda: r.status == "delivered"))
        before_a, before_b = self.view(self.a), self.view(self.b); self.assertEqual(self.b.unread, 1)
        a2, b2 = self.net.restart("a"), self.net.restart("b")
        self.assertEqual(self.view(a2), before_a); self.assertEqual(self.view(b2), before_b)
        self.assertEqual((a2.unread, b2.unread), (1, 1))           # each side has one message it has not opened yet
        b2.mark_chat_read(); b2 = self.net.restart("b"); self.assertEqual(b2.unread, 0)
        self.assertEqual([m.msg_id for m in a2.messages if m.direction == "out"], [m.msg_id])

    def test_message_in_flight_is_resumed_after_restart_and_is_not_duplicated(self):
        m = self.a.send_text("resume me"); mid = m.msg_id; self.net.step(); self.net.step()      # on its way; no ACK yet
        a2 = self.net.restart("a"); self.assertEqual(self.view(a2), [("out", "resume me", "sending")]); self.assertIn(mid, a2.messenger.protocol.pending)
        m2 = a2.messages[0]; self.assertTrue(self.net.run(30, lambda: m2.status == "delivered"))
        self.assertEqual(self.view(self.b), [("in", "resume me", "received")])                    # exactly once
        frames = {p["hex"] for p in self.net.hub.packets if p["type"] == "TEXT"}; self.assertEqual(len(frames), 1)   # identical bytes every time
        self.assertEqual(a2.storage.conn.execute("SELECT status, frame FROM messages").fetchone(), ("delivered", None))

    def test_failed_message_can_be_retried_after_a_restart(self):
        self.net.hub.channel.params.loss_pct = 100; m = self.a.send_text("into the void"); old_id = m.msg_id; self.assertTrue(self.net.run(60, lambda: m.status == "failed"))
        a2 = self.net.restart("a"); m2 = a2.messages[0]; self.assertEqual((m2.status, m2.retries, m2.msg_id), ("failed", 3, old_id)); self.assertIn(old_id, a2.messenger.protocol.failed)
        self.net.hub.channel.params.loss_pct = 0; a2.retry(m2)
        # After a restart our counter has skipped ahead (block reservation), so we cannot prove the old id is still inside the receiver's
        # replay window: the text is re-sent as a NEW packet rather than risk it being rejected as a replay.
        self.assertGreater(m2.msg_id, old_id); self.assertTrue(self.net.run(20, lambda: m2.status == "delivered")); self.assertEqual([x.text for x in self.b.messages], ["into the void"])
        self.assertEqual(a2.storage.conn.execute("SELECT msg_id, status FROM messages").fetchall(), [(m2.msg_id, "delivered")])
        self.assertEqual(self.net.restart("a").messages[0].msg_id, m2.msg_id)                      # the new id is what was persisted

    def test_duplicate_detection_survives_a_receiver_restart(self):
        m = self.a.send_text("only once"); self.assertTrue(self.net.run(10, lambda: m.status == "delivered"))
        frame = bytes.fromhex(next(p["hex"] for p in self.net.hub.packets if p["type"] == "TEXT"))
        b2 = self.net.restart("b"); self.assertEqual(len(b2.messages), 1)
        b2.messenger.protocol.on_frame(frame, -80, 5); b2.messenger.protocol.on_frame(frame, -80, 5)
        self.assertEqual(len(b2.messages), 1); self.assertEqual(b2.messenger.protocol.stats["rx_dup"], 2)

    def test_last_peer_position_is_restored_without_fake_alerts(self):
        self.net.run(8); self.assertIsNotNone(self.b.peer.lat); lat, lon, utc = self.b.peer.lat, self.b.peer.lon, self.b.peer.pos_utc
        b2 = self.net.restart("b"); rec = Rec(); b2.notifier = rec
        self.assertEqual((b2.peer.lat, b2.peer.lon, b2.peer.pos_utc), (lat, lon, utc)); self.assertEqual(b2.peer_status(), "Online")
        b2.tick(0); self.assertEqual(rec.calls, [])                       # restoring is not a "peer is online" event
        self.assertIsNotNone(b2.distance_m())

    def test_damaged_chat_database_is_quarantined_and_the_node_keeps_working(self):
        self.net.close(); self.net = Net.__new__(Net)
        import tempfile, json
        from tests.test_integration import Clock, FakeLink, Hub
        self.net.physics, self.net.storage, self.net.clock, self.net.tmp = False, True, Clock(), tempfile.TemporaryDirectory()
        self.net.hub = Hub(Path("."), clock=self.net.clock, seed=1); (Path(self.net.tmp.name) / "a").mkdir(); (Path(self.net.tmp.name) / "a" / "chat.db").write_bytes(b"not a database" * 200)
        self.net.nodes = {k: self.net._make(k, FakeLink()) for k in "ab"}; a, b = self.net.nodes["a"][0], self.net.nodes["b"][0]
        self.assertEqual(a.messages, []); self.assertTrue(list((Path(self.net.tmp.name) / "a").glob("chat.db.corrupt-*")))
        m = a.send_text("still works"); self.assertTrue(self.net.run(10, lambda: m.status == "delivered"))

    def test_clear_chat_empties_memory_and_database_but_keeps_the_peer(self):
        self.net.run(8); m = self.a.send_text("x"); self.net.run(5, lambda: m.status == "delivered"); self.a.clear_chat()
        self.assertEqual((self.a.messages, self.a.unread, self.a.storage.count()), ([], 0, 0)); a2 = self.net.restart("a"); self.assertEqual(a2.messages, []); self.assertIsNotNone(a2.peer.lat)

    def test_only_recent_history_is_loaded_but_all_of_it_is_kept(self):
        for i in range(300): self.a.storage.add("in", i + 1, 2, "Bravo", f"m{i}", 1000.0 + i, "received")
        a2 = self.net.restart("a"); self.assertEqual((len(a2.messages), a2.storage.count()), (200, 300)); self.assertEqual(a2.messages[-1].text, "m299")

    def test_message_ids_keep_increasing_across_restarts(self):
        ids = []
        for i in range(2):
            for j in range(3): m = self.a.send_text(f"m{i}{j}"); ids.append(m.msg_id)
            self.net.run(15, lambda: all(x.status == "delivered" for x in self.a.messages)); self.a = self.net.restart("a")
        self.assertEqual(len(set(ids)), 6); self.assertEqual(ids, sorted(ids))


class GpsLogIntegrationTests(unittest.TestCase):
    def test_own_and_peer_positions_are_logged_with_the_specified_columns(self):
        net = Net(storage=True)
        try:
            a, b = net.nodes["a"][0], net.nodes["b"][0]; net.run(70)
            for st in (a, b): st.location_logger.flush()
            rows = lambda st: list(csv.DictReader(io.StringIO("".join(p.read_text() for p in sorted((Path(net.tmp.name) / ("a" if st is a else "b") / "logs").glob("*.csv"))))))
            ra, rb = rows(a), rows(b)
            own = [r for r in ra if r["source"] == "gps_sim"]; peer = [r for r in rb if r["source"] == "lora"]
            self.assertGreaterEqual(len(own), 6); self.assertTrue(all(r["node_id"] == "NODE_01" and r["rssi_dbm"] == "" and r["message_id"] == "" for r in own))
            self.assertTrue(all(r["altitude_m"] and r["hdop"] and r["satellites"] for r in own))
            self.assertEqual(len(peer), 2); p = peer[0]                    # beacons at ~5 s and ~65 s
            self.assertEqual((p["node_id"], p["altitude_m"], p["speed_kmh"], p["hdop"]), ("NODE_01", "", "", "")); self.assertTrue(p["rssi_dbm"] and p["snr_db"] and p["message_id"] and p["satellites"])
            self.assertAlmostEqual(float(p["latitude"]), a.lat, delta=0.001)
            self.assertEqual(list(csv.reader(io.StringIO(next((Path(net.tmp.name) / "a" / "logs").glob("*.csv")).read_text())))[0],
                             ["utc_time", "node_id", "source", "latitude", "longitude", "altitude_m", "speed_kmh", "satellites", "hdop", "rssi_dbm", "snr_db", "message_id"])
        finally: net.close()

    def test_logging_can_be_switched_off_and_a_gps_fix_loss_writes_no_own_rows(self):
        net = Net(storage=True)
        try:
            a = net.nodes["a"][0]
            def sources():
                a.location_logger.flush(); out = []
                for f in (Path(net.tmp.name) / "a" / "logs").glob("*.csv"): out += [r["source"] for r in csv.DictReader(io.StringIO(f.read_text()))]
                return out
            a.set_setting("location_logging", False); net.run(35); self.assertEqual(sources(), [])               # nothing at all, peer beacons included
            a.set_setting("location_logging", True); a.gps.set_signal_lost(True); net.run(35)
            self.assertNotIn("gps_sim", sources())                                                                # no fix -> no own position, ever
            a.gps.set_signal_lost(False); net.run(15); self.assertIn("gps_sim", sources())
        finally: net.close()


if __name__ == "__main__":
    unittest.main()
