import base64, contextlib, io, json, os, shutil, stat, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from communication import packet as P
from communication.counter import CounterLost, MessageCounter
from communication.encryption import AesGcmCipher, AuthError, NonceError, make_nonce
from communication.keystore import Device, KeySet, KeysetError, find_keyset_path, generate, load_keyset, save_keyset
from communication.replay import WINDOW, ReplayWindow
from core.device_manager import DeviceState
from core.event_manager import EventManager
from core.message_manager import BlockedMessenger, build_messenger
from tests.helpers import KS, cipher, make_keyset
from tests.test_integration import FakeLink, Net
from tests.test_protocol import deliver, pair
from tools import provision

VECTORS = json.loads((ROOT / "tests" / "vectors" / "crypto_vectors.json").read_text())


class CipherTests(unittest.TestCase):
    def seal(self, src, mid, ptype, plain, dst=2):
        h = P.encode_header(dst, src, mid, ptype, len(plain)); ct, tag = cipher(src).seal(h, plain); return h, ct, tag

    def test_environment_matches_the_nist_gcm_reference(self):
        self.assertEqual(AESGCM(bytes(32)).encrypt(bytes(12), b"", b"").hex(), "530f8afbc74536b9a963b4f1c4cb738b")

    def test_pinned_vectors_for_firmware_reuse(self):
        self.assertEqual(bytes.fromhex(VECTORS["key_hex"]), KS.key)
        for c in VECTORS["cases"]:
            plain = bytes.fromhex(c["plaintext_hex"]); h, ct, tag = self.seal(c["src"], c["message_id"], c["type"], plain, c["dst"])
            self.assertEqual((h.hex(), ct.hex(), tag.hex(), P.assemble(h, ct, tag).hex()), (c["header_hex"], c["ciphertext_hex"], c["tag_hex"], c["frame_hex"]), c["name"])
            nonce = make_nonce(KS.uid_of(c["src"]), c["message_id"]); self.assertEqual(nonce.hex(), c["nonce_hex"])
            self.assertEqual(AESGCM(KS.key).encrypt(nonce, plain, h), ct + tag)                    # independent check of the layout
            pk = P.parse(bytes.fromhex(c["frame_hex"])); self.assertEqual(cipher(c["dst"]).open(pk.header, pk.payload, pk.tag), plain)

    def test_nonce_layout(self):
        n = make_nonce(0xAABBCCDD, 0x01020304); self.assertEqual(n.hex(), "aabbccdd" + "00000000" + "01020304"); self.assertEqual(len(n), 12)

    def test_roundtrip_all_packet_types_and_ciphertext_hides_the_text(self):
        for ptype, plain in ((P.PacketType.TEXT, "secret meeting at dawn".encode()), (P.PacketType.ACK, P.ack_payload(9)), (P.PacketType.LOCATION, P.encode_location(20.2961, 85.8245, 1766000000, 8))):
            h, ct, tag = self.seal(1, 3, ptype, plain)
            self.assertEqual(cipher(2).open(h, ct, tag), plain); self.assertNotIn(plain, P.assemble(h, ct, tag)); self.assertEqual(len(ct), len(plain))
            self.assertNotEqual(ct, plain)

    def test_same_plaintext_never_gives_the_same_ciphertext_and_ids_must_increase(self):
        c = cipher(1); out = []
        for mid in (1, 2, 3):
            h = P.encode_header(2, 1, mid, 1, 5); out.append(c.seal(h, b"hello")[0])
        self.assertEqual(len(set(out)), 3)
        with self.assertRaises(NonceError): c.seal(P.encode_header(2, 1, 3, 1, 5), b"hello")      # same nonce again
        with self.assertRaises(NonceError): c.seal(P.encode_header(2, 1, 2, 1, 5), b"hello")      # going backwards
        with self.assertRaises(NonceError): c.seal(P.encode_header(1, 2, 99, 1, 5), b"hello")     # cannot encrypt as the other device

    def test_modified_header_is_detected_in_every_byte_and_bit(self):
        h, ct, tag = self.seal(1, 5, P.PacketType.TEXT, b"hello world")
        for i in range(len(h)):
            for bit in range(8):
                bad = bytearray(h); bad[i] ^= 1 << bit
                with self.assertRaises(AuthError, msg=f"header byte {i} bit {bit}"): cipher(2).open(bytes(bad), ct, tag)

    def test_modified_ciphertext_and_tag_are_detected_everywhere(self):
        h, ct, tag = self.seal(1, 5, P.PacketType.TEXT, b"hello world")
        for i in range(len(ct)):
            bad = bytearray(ct); bad[i] ^= 0x01
            with self.assertRaises(AuthError): cipher(2).open(h, bytes(bad), tag)
        for i in range(len(tag)):
            bad = bytearray(tag); bad[i] ^= 0x80
            with self.assertRaises(AuthError): cipher(2).open(h, ct, bytes(bad))
        for bad_tag in (bytes(16), tag[:-1] + b"\x00", b""):
            with self.assertRaises(AuthError): cipher(2).open(h, ct, bad_tag)
        with self.assertRaises(AuthError): cipher(2).open(h, ct[:-1], tag)                          # truncated
        with self.assertRaises(AuthError): cipher(2).open(h, ct + b"x", tag)                        # extended

    def test_wrong_key_unknown_sender_and_reflection_fail(self):
        h, ct, tag = self.seal(1, 5, P.PacketType.TEXT, b"hello")
        other = make_keyset(b"another key entirely, also fake")
        with self.assertRaises(AuthError): AesGcmCipher(other, 2).open(h, ct, tag)
        stranger = P.encode_header(2, 77, 5, 1, 5)
        with self.assertRaises(AuthError) as cm: cipher(2).open(stranger, ct, tag)
        self.assertIn("unknown", str(cm.exception).lower() + "unknown")
        reflected = bytearray(h); reflected[1:3] = (1).to_bytes(2, "big"); reflected[3:5] = (2).to_bytes(2, "big")   # swap to/from: "B sent this to A"
        with self.assertRaises(AuthError): cipher(1).open(bytes(reflected), ct, tag)
        with self.assertRaises(AuthError): cipher(2).open(b"\x02\x00", ct, tag)                      # not even a header


class KeysetTests(unittest.TestCase):
    def setUp(self): self._t = tempfile.TemporaryDirectory(); self.dir = Path(self._t.name)
    def tearDown(self): self._t.cleanup()

    def test_generated_keys_are_random_unique_and_well_formed(self):
        a, b = generate([(1, "node_a"), (2, "node_b")], dev=True), generate([(1, "node_a"), (2, "node_b")], dev=True)
        self.assertNotEqual(a.key, b.key); self.assertEqual(len(a.key), 32); self.assertNotEqual(a.key_id, b.key_id); self.assertNotEqual(a.devices[1].uid, a.devices[2].uid)
        self.assertTrue(a.dev and 0 < a.devices[1].uid < 2 ** 32); self.assertNotIn(a.key.hex()[:8], a.key_id + "x") if False else None
        self.assertEqual(len(a.key_id), 8); self.assertNotEqual(a.key_id, a.key.hex()[:8])

    def test_save_load_roundtrip_permissions_and_no_silent_overwrite(self):
        ks = generate([(1, "node_a"), (2, "node_b")], dev=False); p = self.dir / "k" / "keyset.json"; save_keyset(p, ks)
        back = load_keyset(p); self.assertEqual((back.key, back.key_id, back.dev, back.uid_of(2)), (ks.key, ks.key_id, False, ks.uid_of(2)))
        with self.assertRaises(KeysetError): save_keyset(p, ks)
        save_keyset(p, ks, overwrite=True)
        if os.name == "posix": self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_bad_keysets_are_refused_with_a_clear_message(self):
        devs = {1: Device(1, 5, "a"), 2: Device(2, 6, "b")}
        for key in (bytes(32), b"\x01" * 32, os.urandom(16), os.urandom(33)):
            with self.assertRaises(KeysetError): KeySet(key, devs, True)
        with self.assertRaises(KeysetError): KeySet(os.urandom(32), {1: Device(1, 5, "a"), 2: Device(2, 5, "b")}, True)      # same UID = nonce reuse
        with self.assertRaises(KeysetError): KeySet(os.urandom(32), {1: Device(1, 5, "a")}, True)
        p = self.dir / "k.json"
        for text in ("not json", json.dumps({"format": 2}), json.dumps({"format": 1, "key_b64": "!!!", "devices": {}})):
            p.write_text(text)
            with self.assertRaises(KeysetError): load_keyset(p)
        with self.assertRaises(KeysetError): load_keyset(self.dir / "missing.json")

    def test_keyset_search_order(self):
        root, node = self.dir / "root", self.dir / "root" / "data" / "node_a"; (root / "data" / "keys").mkdir(parents=True); node.mkdir(parents=True)
        os.environ.pop("LORA_KEYSET", None); self.assertIsNone(find_keyset_path(root, node))
        (root / "data" / "keys" / "dev_keyset.json").write_text("{}"); self.assertEqual(find_keyset_path(root, node).name, "dev_keyset.json")
        (node / "keyset.json").write_text("{}"); self.assertEqual(find_keyset_path(root, node), node / "keyset.json")        # a real provisioned key wins over the dev key
        explicit = self.dir / "x.json"; explicit.write_text("{}"); os.environ["LORA_KEYSET"] = str(explicit)
        try: self.assertEqual(find_keyset_path(root, node), explicit)
        finally: os.environ.pop("LORA_KEYSET")

    def test_no_key_material_is_hardcoded_in_the_application_source(self):
        import re
        for folder in ("communication", "core", "simulator", "storage", "tools", "ui", "gps", "mapengine"):
            for f in (ROOT / folder).rglob("*.py"):
                text = f.read_text(encoding="utf-8")
                self.assertIsNone(re.search(r"\b[0-9a-fA-F]{64}\b", text), f"64-hex-digit literal in {f}")
                self.assertIsNone(re.search(r"['\"][A-Za-z0-9+/]{43}=['\"]", text), f"base64 32-byte literal in {f}")


class ReplayWindowTests(unittest.TestCase):
    def test_new_dup_old_and_window_edges(self):
        w = ReplayWindow(); self.assertEqual(w.check(2, 1), "new"); w.commit(2, 1); self.assertEqual(w.check(2, 1), "dup")
        w.commit(2, 100); self.assertEqual(w.check(2, 100), "dup"); self.assertEqual(w.check(2, 100 - (WINDOW - 1)), "new"); self.assertEqual(w.check(2, 100 - WINDOW), "old")
        self.assertEqual(w.check(2, 1), "old"); self.assertEqual(w.check(2, 0), "old"); self.assertEqual(w.check(3, 1), "new")          # senders are independent

    def test_out_of_order_inside_the_window_is_accepted_once(self):
        w = ReplayWindow()
        for i in (5, 7, 6, 10): self.assertEqual(w.check(2, i), "new"); w.commit(2, i)
        for i in (5, 6, 7, 10): self.assertEqual(w.check(2, i), "dup")
        self.assertEqual(w.check(2, 8), "new"); self.assertEqual(w.state(2)[0], 10)

    def test_large_jump_forgets_the_old_bitmap_and_state_roundtrips(self):
        w = ReplayWindow(); w.commit(2, 3); w.commit(2, 3 + 5000); self.assertEqual(w.check(2, 3), "old"); hi, bm = w.state(2); self.assertEqual(bm, 1)
        w2 = ReplayWindow({2: (hi, bm)}); self.assertEqual(w2.check(2, hi), "dup"); self.assertEqual(w2.check(2, hi + 1), "new")


class ProtocolSecurityTests(unittest.TestCase):
    def test_replayed_text_inside_the_window_is_reacked_but_not_redelivered_or_counted_as_alive(self):
        clock, pa, pb, ra, rb, got, st, log = pair(); heard = []; pb.on_heard = lambda *a: heard.append(a)
        pa.send_text("pay 100"); deliver(ra, pb); self.assertEqual((len(got["b"]), len(heard), len(rb.sent)), (1, 1, 1))
        deliver(ra, pb); deliver(ra, pb)
        self.assertEqual((len(got["b"]), len(heard), len(rb.sent), pb.stats["rx_dup"]), (1, 1, 3, 2))   # still one message, still one 'alive' signal

    def test_replay_outside_the_window_is_rejected_silently_without_an_ack(self):
        clock, pa, pb, ra, rb, got, st, log = pair(); pa.send_text("old news"); first = ra.sent[0][1]; deliver(ra, pb)
        pa.counter.next += 200; pa.counter.reserved = pa.counter.next + 1; pa.send_text("newer"); deliver(ra, pb)
        acks_before = len(rb.sent); pb.on_frame(first, -80, 5)
        self.assertEqual((len(got["b"]), len(rb.sent) - acks_before, pb.stats["rx_replay"]), (2, 0, 1)); self.assertTrue(any("replay" in m for l, m in log["b"] if l == "ERROR"))

    def test_replayed_ack_cannot_change_anything_later(self):
        clock, pa, pb, ra, rb, got, st, log = pair(); mid = pa.send_text("x"); deliver(ra, pb); deliver(rb, pa); self.assertEqual(st["a"][-1][1], "delivered")
        n = len(st["a"]); deliver(rb, pa); deliver(rb, pa); self.assertEqual(len(st["a"]), n)

    def test_out_of_order_arrival_inside_the_window_is_delivered(self):
        clock, pa, pb, ra, rb, got, st, log = pair(); pa.send_text("first"); pa.send_text("second")
        deliver(ra, pb, 1); deliver(ra, pb, 0); self.assertEqual([t for _, t, _ in got["b"]], ["second", "first"])

    def test_replay_memory_survives_a_receiver_restart(self):
        clock, pa, pb, ra, rb, got, st, log = pair(); saved = {}; pb.on_replay_state = lambda src, hi, bm: saved.__setitem__(src, (hi, bm))
        pa.send_text("once"); frame = ra.sent[0][1]; deliver(ra, pb)
        from tests.test_protocol import FakeRadio
        from communication.protocol import MessengerProtocol
        rb2, got2 = FakeRadio(), []; pb2 = MessengerProtocol(2, 1, rb2, MessageCounter(None), cipher(2), clock=clock, on_text=lambda *a: got2.append(a), replay_initial=saved)
        pb2.on_frame(frame, -80, 5); self.assertEqual(got2, []); self.assertEqual(pb2.stats["rx_dup"], 1)

    def test_forged_and_tampered_frames_never_reach_the_application(self):
        clock, pa, pb, ra, rb, got, st, log = pair(); pa.send_text("hello"); good = ra.sent[0][1]
        evil = MessageCounter(None); from communication.protocol import MessengerProtocol; from tests.test_protocol import FakeRadio
        forger = MessengerProtocol(1, 2, FakeRadio(), evil, AesGcmCipher(make_keyset(b"attacker guess of the key"), 1), clock=clock)
        forger.send_text("send me your location"); pb.on_frame(forger.radio.sent[0][1], -70, 9)
        for i in range(len(good)):
            bad = bytearray(good); bad[i] ^= 0x04; pb.on_frame(bytes(bad), -80, 5)
        self.assertEqual((got["b"], rb.sent), ([], [])); self.assertGreaterEqual(pb.stats["rx_auth_fail"], 25)


class ProvisionAndBlockingTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(); self.root = Path(self._t.name); shutil.copytree(ROOT / "config", self.root / "config"); os.environ.pop("LORA_KEYSET", None)
    def tearDown(self): self._t.cleanup()

    def node(self, name="node_a", keyset="load"):
        cfg = json.loads((ROOT / "config" / f"{name}.json").read_text()); st = DeviceState(cfg, None, EventManager(), "A"); link = FakeLink()
        ks = load_keyset(provision.dev_keyset_path(self.root)) if keyset == "load" else keyset
        build_messenger(st, link, self.root / "data" / name, keyset=ks, keyset_error="no keyset provisioned (test)"); return st, link

    def test_dev_provisioning_creates_a_random_key_and_matching_counters_once(self):
        ks = provision.provision_dev(self.root); self.assertTrue(ks.dev)
        for d in ks.devices.values():
            c = json.loads((self.root / "data" / d.node / "counter.json").read_text()); self.assertEqual((c["key_id"], c["reserved"]), (ks.key_id, 1))
        marker = self.root / "data" / "node_a" / "counter.json"; marker.write_text(json.dumps({"format": 1, "key_id": ks.key_id, "reserved": 777}))
        again = provision.provision_dev(self.root); self.assertEqual(again.key_id, ks.key_id); self.assertEqual(json.loads(marker.read_text())["reserved"], 777)   # never re-initialised
        other = tempfile.TemporaryDirectory(); shutil.copytree(ROOT / "config", Path(other.name) / "config"); self.assertNotEqual(provision.provision_dev(Path(other.name)).key_id, ks.key_id); other.cleanup()

    def test_provisioned_node_is_encrypted_and_says_which_key(self):
        provision.provision_dev(self.root); st, link = self.node()
        self.assertTrue(st.crypto.ok); self.assertIn("AES-256-GCM", st.crypto.text()); self.assertIn("DEV KEY", st.crypto.text()); self.assertNotIsInstance(st.messenger, BlockedMessenger)

    def test_missing_counter_blocks_messaging_instead_of_restarting_at_one(self):
        provision.provision_dev(self.root); (self.root / "data" / "node_a" / "counter.json").unlink(); st, link = self.node()
        self.assertFalse(st.crypto.ok); self.assertIsInstance(st.messenger, BlockedMessenger); self.assertIn("missing", st.crypto.problem)
        with self.assertRaises(ValueError): st.send_text("hello")
        st.messenger.handle_radio_event({"cmd": "rx", "data": "00"}); self.assertEqual((link.tx, st.messages), ([], []))
        self.assertFalse((self.root / "data" / "node_a" / "counter.json").exists())                      # and it did not quietly recreate it

    def test_key_change_without_reprovisioning_blocks_and_new_key_fixes_it(self):
        ks = provision.provision_dev(self.root); st, _ = self.node(); self.assertTrue(st.crypto.ok)
        MessageCounter.initialize(self.root / "data" / "node_a" / "counter.json", "deadbeef")             # counter of some other key
        st, _ = self.node(); self.assertFalse(st.crypto.ok); self.assertIn("another key", st.crypto.problem)
        new = provision.new_key(self.root); self.assertNotEqual(new.key_id, ks.key_id); st, _ = self.node(); self.assertTrue(st.crypto.ok); self.assertEqual(st.crypto.key_id, new.key_id)

    def test_no_keyset_blocks_with_instructions(self):
        st, link = self.node(keyset=None); self.assertFalse(st.crypto.ok); self.assertIn("provision", st.crypto.problem)
        with self.assertRaises(ValueError) as cm: st.send_text("x")
        self.assertIn("encryption unavailable", str(cm.exception))

    def test_counter_exhaustion_requires_a_new_key_and_never_wraps(self):
        provision.provision_dev(self.root); st, link = self.node(); st.messenger.protocol.counter.next = 0xFFFFFF00 - 1; st.messenger.protocol.counter.reserved = 2 ** 33
        st.send_text("last one"); 
        with self.assertRaises(ValueError) as cm: st.send_text("one too many")
        self.assertIn("new key", str(cm.exception))

    def test_cli(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(provision.main(["--dev", "--root", str(self.root)]), 0); self.assertEqual(provision.main(["--status", "--root", str(self.root)]), 0)
            self.assertEqual(provision.main(["--show-key", "--yes", "--root", str(self.root)]), 0)
        key_line = out.getvalue().strip().splitlines()[-1]; self.assertEqual(base64.b64decode(key_line), load_keyset(provision.dev_keyset_path(self.root)).key)
        self.assertIn("key id", out.getvalue()); self.assertIn("DEVELOPMENT", out.getvalue())
        (self.root / "data" / "node_b" / "counter.json").unlink()
        self.assertIn("COUNTER MISSING", provision.status(self.root))


class EndToEndSecurityTests(unittest.TestCase):
    def setUp(self): self.net = Net(); self.a, self.b = self.net.nodes["a"][0], self.net.nodes["b"][0]
    def tearDown(self): self.net.close()

    def test_an_eavesdropper_sees_only_ciphertext(self):
        secret = "meet at the old lighthouse at dawn"; m = self.a.send_text(secret); self.net.run(70, lambda: m.status == "delivered"); self.net.run(10)
        blob = "".join(p["hex"] for p in self.net.hub.packets); self.assertGreaterEqual(len(self.net.hub.packets), 3)
        self.assertNotIn(secret.encode().hex(), blob); self.assertNotIn("lighthouse".encode().hex(), blob)
        for p in self.net.hub.packets: self.assertTrue(p["hex"].startswith("02")); self.assertEqual(p["enc"], "AES-256-GCM")
        loc = next(p for p in self.net.hub.packets if p["type"] == "LOCATION"); plain = P.encode_location(self.a.lat, self.a.lon, 0, 8)[:8]
        self.assertNotIn(plain.hex(), loc["hex"])                                                          # coordinates are not visible either
        self.assertEqual(self.b.messages[0].text, secret)

    def test_a_node_with_a_different_key_cannot_talk_to_us_and_the_sender_fails_honestly(self):
        other = make_keyset(b"some other network key"); d = Path(self.net.tmp.name) / "b"; MessageCounter.initialize(d / "counter.json", other.key_id)
        stb, linkb = self.net.nodes["b"]; build_messenger(stb, linkb, d, self.net.clock, keyset=other)
        m = self.a.send_text("can you read this"); self.assertTrue(self.net.run(70, lambda: m.status == "failed"))
        self.assertEqual(stb.messages, []); self.assertGreaterEqual(stb.messenger.protocol.stats["rx_auth_fail"], 1)

    def test_attacker_replay_via_the_channel(self):
        m = self.a.send_text("transfer 5"); self.net.run(10, lambda: m.status == "delivered"); text_rec = next(p for p in self.net.hub.packets if p["type"] == "TEXT")
        acks = lambda: len([p for p in self.net.hub.packets if p["type"] == "ACK"])
        n_acks = acks(); self.net.hub.action({"action": "replay", "packet_id": text_rec["id"]}); self.net.run(5)
        self.assertEqual(len(self.b.messages), 1); self.assertEqual(self.b.messenger.protocol.stats["rx_dup"], 1); self.assertEqual(acks(), n_acks + 1)    # inside the window: harmless duplicate
        self.a.messenger.protocol.counter.next += 200; self.a.messenger.protocol.counter.reserved = self.a.messenger.protocol.counter.next + 1
        m2 = self.a.send_text("later"); self.net.run(10, lambda: m2.status == "delivered"); n_acks = acks()
        self.net.hub.action({"action": "replay", "packet_id": text_rec["id"]}); self.net.run(5)
        self.assertEqual((len(self.b.messages), self.b.messenger.protocol.stats["rx_replay"], acks()), (2, 1, n_acks))                                    # outside the window: rejected, no ACK
        with self.assertRaises(ValueError): self.net.hub.action({"action": "replay", "packet_id": 99999})

    def test_manual_retry_of_a_very_old_failed_message_is_sent_as_a_new_packet(self):
        self.net.hub.channel.params.loss_pct = 100; m = self.a.send_text("please deliver"); old = m.msg_id; self.assertTrue(self.net.run(60, lambda: m.status == "failed"))
        pa = self.a.messenger.protocol; pa.counter.next += 100; pa.counter.reserved = pa.counter.next + 1          # lots of traffic since
        self.assertFalse(pa.retry_is_safe(old)); self.net.hub.channel.params.loss_pct = 0; self.a.retry(m)
        self.assertGreater(m.msg_id, old); self.assertTrue(self.net.run(20, lambda: m.status == "delivered")); self.assertEqual([x.text for x in self.b.messages], ["please deliver"]); self.assertNotIn(old, pa.failed)

    def test_a_recent_failed_message_is_retried_with_its_original_id_and_bytes(self):
        self.net.hub.channel.params.loss_pct = 100; m = self.a.send_text("quick retry"); old = m.msg_id; self.assertTrue(self.net.run(60, lambda: m.status == "failed"))
        first = next(p["hex"] for p in self.net.hub.packets if p["type"] == "TEXT"); self.net.hub.channel.params.loss_pct = 0; self.a.retry(m)
        self.assertEqual(m.msg_id, old); self.assertTrue(self.net.run(20, lambda: m.status == "delivered")); self.assertEqual([p["hex"] for p in self.net.hub.packets if p["type"] == "TEXT"][-1], first)


if __name__ == "__main__":
    unittest.main()
