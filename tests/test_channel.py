import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simulator.radio_channel import ChannelParams, RadioChannel, airtime_s


def run(ch, until, step=0.01):
    ev, t = [], 0.0
    while t <= until:
        ev += ch.advance(t); t += step
    return ev


class ChannelTests(unittest.TestCase):
    def test_airtime_matches_semtech_calculator(self):
        self.assertAlmostEqual(airtime_s(10, sf=7, bw_khz=125, cr=5) * 1000, 41.2, delta=0.2)
        self.assertAlmostEqual(airtime_s(50, sf=9, bw_khz=125, cr=5) * 1000, 328.7, delta=0.5)
        self.assertGreater(airtime_s(50, sf=12), airtime_s(50, sf=7))

    def test_delivery_after_airtime_plus_delay(self):
        ch = RadioChannel(ChannelParams(extra_delay_ms=500), seed=1); tx = ch.submit("a", b"x" * 40, 1, now=0)
        ev = run(ch, 5)
        kinds = [e["kind"] for e in ev]; self.assertEqual(kinds, ["tx_start", "tx_done", "rx"])
        self.assertEqual(ev[2]["dst"], "b"); self.assertEqual(ev[2]["data"], b"x" * 40)
        self.assertAlmostEqual(tx.end, tx.airtime); self.assertEqual(ch.stats["delivered"], 1)

    def test_transmissions_are_serialised(self):
        ch = RadioChannel(seed=1); a = ch.submit("a", b"1" * 30, 1, now=0); b = ch.submit("b", b"2" * 30, 1, now=0)
        run(ch, 3)
        self.assertGreaterEqual(b.start, a.end - 1e-9); self.assertEqual(ch.stats["tx"], 2)

    def test_signal_quality_and_loss(self):
        weak = RadioChannel(ChannelParams(signal_quality=0, distance_m=5000), seed=1); weak.submit("a", b"x" * 20, 1, now=0)
        ev = run(weak, 2); self.assertEqual([e["kind"] for e in ev][-1], "drop"); self.assertIn("weak", ev[-1]["reason"])
        lossy = RadioChannel(ChannelParams(loss_pct=100), seed=1); lossy.submit("a", b"x" * 20, 1, now=0)
        self.assertIn("random loss", run(lossy, 2)[-1]["reason"])

    def test_loss_is_deterministic_for_a_seed(self):
        def outcome(seed):
            ch = RadioChannel(ChannelParams(loss_pct=50), seed=seed)
            for i in range(20): ch.submit("a", bytes([i]) * 20, i, now=0)
            return [e["kind"] for e in run(ch, 20) if e["kind"] in ("rx", "drop")]
        self.assertEqual(outcome(7), outcome(7)); self.assertIn("drop", outcome(7)); self.assertIn("rx", outcome(7))

    def test_rssi_snr_follow_quality(self):
        def rx(q, d=3000):
            ch = RadioChannel(ChannelParams(signal_quality=q, distance_m=d), seed=3); ch.submit("a", b"x" * 20, 1, now=0); return run(ch, 2)[-1]
        self.assertGreater(rx(100)["rssi"], rx(90)["rssi"]); self.assertGreater(rx(100)["snr"], rx(90)["snr"])

    def test_signal_falls_with_distance_and_dies_at_long_range(self):
        near, mid = rx = [RadioChannel(ChannelParams(distance_m=d), seed=3) for d in (100, 5000)]
        for ch in rx: ch.submit("a", b"x" * 20, 1, now=0)
        e_near, e_mid = run(near, 2)[-1], run(mid, 2)[-1]
        self.assertEqual((e_near["kind"], e_mid["kind"]), ("rx", "rx")); self.assertGreater(e_near["rssi"], e_mid["rssi"] + 30)
        self.assertAlmostEqual(e_near["rssi"], 22 - 31.2 - 54, delta=6)          # 100 m, free-space-like
        far = RadioChannel(ChannelParams(distance_m=60000), seed=3); far.submit("a", b"x" * 20, 1, now=0)
        ev = run(far, 2)[-1]; self.assertEqual(ev["kind"], "drop"); self.assertIn("weak signal", ev["reason"])

    def test_one_shot_injection(self):
        ch = RadioChannel(seed=2)
        for kind in ("drop", "duplicate", "corrupt"): ch.inject_next(kind)
        ch.submit("a", b"payload-1", 1, now=0); ch.submit("a", b"payload-2", 2, now=0)
        ev = run(ch, 3); first = [e for e in ev if e.get("tx_id") == 1 and e["kind"] in ("rx", "drop")]
        self.assertEqual([e["kind"] for e in first], ["drop"])  # drop consumed the first tx
        second = [e for e in ev if e.get("tx_id") == 2 and e["kind"] == "rx"]
        self.assertEqual(len(second), 1); self.assertFalse(second[0]["corrupted"])   # injections were all consumed by tx 1
        ch2 = RadioChannel(seed=2); ch2.inject_next("duplicate"); ch2.inject_next("corrupt")  # fresh: both on one tx
        ch2.submit("a", b"payload-1", 1, now=0); rxs = [e for e in run(ch2, 3) if e["kind"] == "rx"]
        self.assertEqual(len(rxs), 2); self.assertTrue(all(e["corrupted"] for e in rxs)); self.assertTrue(rxs[1]["dup"])
        self.assertNotEqual(rxs[0]["data"], b"payload-1"); self.assertEqual(len(rxs[0]["data"]), 9)
        with self.assertRaises(ValueError): ch2.inject_next("nope")

    def test_status_reports_duty_cycle(self):
        ch = RadioChannel(seed=1); ch.submit("a", b"x" * 100, 1, now=0); run(ch, 3)
        st = ch.status(3.0); self.assertGreater(st["duty_pct"], 0); self.assertFalse(st["busy"])


if __name__ == "__main__":
    unittest.main()
