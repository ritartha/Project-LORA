import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from communication import packet as P
from communication.counter import CounterExhausted, CounterLost
from communication.protocol import MessageCounter, MessengerProtocol
from tests.helpers import KS, cipher


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t


class FakeRadio:
    """Records frames; a test moves them to the peer by hand so loss/duplication is explicit."""
    def __init__(self): self.sent = []; self.on_frame = None; self.on_tx_done = None; self.connected = True; self.busy = False; self._seq = 0; self.refuse = False
    def send(self, frame):
        if self.refuse: return None
        self._seq += 1; self.sent.append((self._seq, frame)); return self._seq


def pair(timeout=2.0, retries=3):
    clock = Clock(); a, b = FakeRadio(), FakeRadio(); log = {"a": [], "b": []}; got = {"a": [], "b": []}; st = {"a": [], "b": []}
    def mk(me, peer, radio, k):
        return MessengerProtocol(me, peer, radio, MessageCounter(None), cipher(me), clock=clock, ack_timeout_s=timeout, max_retries=retries,
                                 on_text=lambda s, t, i, r, n: got[k].append((s, t, i)), on_delivery=lambda i, s, r, why: st[k].append((i, s, r)),
                                 log=lambda m, l="INFO": log[k].append((l, m)))
    return clock, mk(1, 2, a, "a"), mk(2, 1, b, "b"), a, b, got, st, log


def ack_target(frame, opener=2):
    pkt = P.parse(frame); return P.parse_ack_payload(cipher(opener).open(pkt.header, pkt.payload, pkt.tag))


def deliver(radio, to_proto, index=-1, rssi=-80.0, snr=5.0):
    to_proto.on_frame(radio.sent[index][1], rssi, snr)


class ProtocolTests(unittest.TestCase):
    def test_text_ack_delivery(self):
        clock, pa, pb, ra, rb, got, st, _ = pair()
        mid = pa.send_text("hello")
        ra.on_tx_done(1)
        deliver(ra, pb); self.assertEqual(got["b"], [(1, "hello", mid)])
        self.assertEqual(len(rb.sent), 1); ack = P.parse(rb.sent[0][1])
        self.assertEqual((ack.ptype, ack.dst, ack.src), (P.PacketType.ACK, 1, 2)); self.assertEqual(ack_target(rb.sent[0][1], 1), mid)
        self.assertEqual(ack.message_id, 1)  # the ACK carries B's own counter value, not the id it acknowledges
        deliver(rb, pa); self.assertEqual(st["a"][-1], (mid, "delivered", 0)); self.assertNotIn(mid, pa.pending)

    def test_retries_resend_identical_bytes_then_fail(self):
        clock, pa, pb, ra, rb, got, st, _ = pair(timeout=2.0, retries=3)
        mid = pa.send_text("anyone?"); ra.on_tx_done(1)
        for n in range(1, 4):
            clock.t += 2.1; pa.poll(); self.assertEqual(st["a"][-1], (mid, "sending", n)); ra.on_tx_done(len(ra.sent))
        self.assertEqual(len({f for _, f in ra.sent}), 1); self.assertEqual(len(ra.sent), 4)  # original + 3 identical retries
        clock.t += 2.1; pa.poll(); self.assertEqual(st["a"][-1], (mid, "failed", 3)); self.assertEqual(pa.stats["failed"], 1)
        self.assertNotIn(mid, pa.pending); self.assertEqual(got["b"], [])

    def test_manual_retry_reuses_id_and_bytes_and_receiver_dedupes(self):
        clock, pa, pb, ra, rb, got, st, _ = pair(retries=0)
        mid = pa.send_text("important"); first = ra.sent[0][1]; deliver(ra, pb)          # delivered, but ACK is lost
        clock.t += 31; pa.poll(); self.assertEqual(st["a"][-1][1], "failed")
        self.assertTrue(pa.retry(mid)); self.assertEqual(ra.sent[-1][1], first)          # identical bytes, same id
        deliver(ra, pb); self.assertEqual(len(got["b"]), 1); self.assertEqual(pb.stats["rx_dup"], 1)  # no duplicate chat message
        self.assertEqual(len(rb.sent), 2)                                                 # but the duplicate is ACKed again
        deliver(rb, pa); self.assertEqual(st["a"][-1][1], "delivered"); self.assertFalse(pa.retry(mid))

    def test_late_ack_after_failure_marks_delivered(self):
        clock, pa, pb, ra, rb, got, st, _ = pair(retries=0)
        mid = pa.send_text("x"); deliver(ra, pb); clock.t += 31; pa.poll(); self.assertEqual(st["a"][-1][1], "failed")
        deliver(rb, pa); self.assertEqual(st["a"][-1], (mid, "delivered", 0)); self.assertEqual(pa.failed, {})  # 0 = all (zero) retries had been used

    def test_duplicate_frame_never_creates_second_message(self):
        clock, pa, pb, ra, rb, got, st, _ = pair()
        pa.send_text("once"); deliver(ra, pb); deliver(ra, pb); deliver(ra, pb)
        self.assertEqual(len(got["b"]), 1); self.assertEqual(pb.stats["rx_dup"], 2)

    def test_corrupted_and_foreign_frames_rejected(self):
        clock, pa, pb, ra, rb, got, st, log = pair()
        pa.send_text("hello"); good = ra.sent[0][1]
        for i in range(len(good)):                       # flip every single byte in turn
            bad = bytearray(good); bad[i] ^= 0x40; pb.on_frame(bytes(bad), -90, 3)
        self.assertEqual(got["b"], []); self.assertEqual(rb.sent, []); self.assertGreaterEqual(pb.stats["rx_invalid"] + pb.stats["rx_auth_fail"], len(good) - 2)  # only flips of the 2 'to' bytes are silently ignored as 'not for me'
        other = pa._build(9, pa.counter.take(), P.PacketType.TEXT, b"x")
        pb.on_frame(other, -90, 3); self.assertEqual(got["b"], [])  # addressed to someone else
        pb.on_frame(b"\x01\x02", -90, 3)                            # runt frame

    def test_radio_refusal_still_runs_retry_cycle_and_fails(self):
        clock, pa, pb, ra, rb, got, st, _ = pair(timeout=1.0, retries=2); ra.refuse = True
        mid = pa.send_text("no radio")
        for _ in range(3): clock.t += 1.1; pa.poll()
        self.assertEqual(st["a"][-1], (mid, "failed", 2))

    def test_force_timeout_and_pause_shift(self):
        clock, pa, pb, ra, rb, got, st, _ = pair(timeout=10)
        mid = pa.send_text("x"); ra.on_tx_done(1); pa.poll(); self.assertEqual(st["a"], [])
        pa.shift_deadlines(100); clock.t += 50; pa.poll(); self.assertEqual(st["a"], [])
        self.assertEqual(pa.force_timeout(), 1); pa.poll(); self.assertEqual(st["a"][-1], (mid, "sending", 1))

    def test_text_validation(self):
        clock, pa, *_ = pair()
        for bad in ("", "   ", "x" * 151, "\u00e9" * 150 + "\u20ac" * 40):
            with self.assertRaises(ValueError): pa.send_text(bad)
        pa.send_text("x" * 150); pa.send_text("\u00e9" * 100)  # 150 ASCII chars and 100 two-byte chars both fit

    def test_message_ids_unique_across_text_and_acks(self):
        clock, pa, pb, ra, rb, *_ = pair(); ids = []
        for i in range(5):
            ids.append(pa.send_text(f"m{i}")); deliver(ra, pb, -1)
        ack_ids = [P.parse(f).message_id for _, f in rb.sent]       # ids are unique per sender (A's texts, B's ACKs)
        self.assertEqual(len(ids), len(set(ids))); self.assertEqual(len(ack_ids), len(set(ack_ids)))
        self.assertEqual([ack_target(f, 1) for _, f in rb.sent], ids)


class CounterTests(unittest.TestCase):
    def test_counter_never_reuses_ids_after_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "counter.json"; MessageCounter.initialize(path, KS.key_id); c = MessageCounter(path, KS.key_id, block=10)
            used = [c.take() for _ in range(25)]; c2 = MessageCounter(path, KS.key_id, block=10)   # "crash": nothing saved beyond reservations
            nxt = [c2.take() for _ in range(5)]
            self.assertGreater(min(nxt), max(used)); self.assertEqual(len(set(used + nxt)), 30)

    def test_block_is_reserved_on_disk_before_its_ids_are_used(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "counter.json"; MessageCounter.initialize(path, KS.key_id); c = MessageCounter(path, KS.key_id, block=8)
            for _ in range(20):
                n = c.take(); self.assertGreater(json.loads(path.read_text())["reserved"], n)      # always ahead of every id handed out

    def test_lost_damaged_or_foreign_counter_refuses_to_start(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "counter.json"
            with self.assertRaises(CounterLost): MessageCounter(path, KS.key_id)                 # missing: never recreated silently
            path.write_text("{not json"); 
            with self.assertRaises(CounterLost): MessageCounter(path, KS.key_id)
            path.write_text(json.dumps({"reserved": 50})); 
            with self.assertRaises(CounterLost): MessageCounter(path, KS.key_id)                 # legacy file without key id
            MessageCounter.initialize(path, "otherkey"); 
            with self.assertRaises(CounterLost) as cm: MessageCounter(path, KS.key_id)           # key changed
            self.assertIn("another key", str(cm.exception))

    def test_counter_stops_before_the_id_space_runs_out(self):
        c = MessageCounter(None, limit=5); self.assertEqual([c.take() for _ in range(4)], [1, 2, 3, 4])
        with self.assertRaises(CounterExhausted): c.take()


import json


if __name__ == "__main__":
    unittest.main()
