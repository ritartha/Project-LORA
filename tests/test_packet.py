import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from communication import packet as P
from communication.encryption import AuthError
from tests.helpers import cipher


class PacketTests(unittest.TestCase):
    def test_golden_header_vector(self):
        h = P.encode_header(dst=2, src=1, message_id=0x01020304, ptype=P.PacketType.TEXT, length=5)
        self.assertEqual(h.hex(), "02000200010102030401" + "05")  # ver(2)|to|from|id|type|len, big-endian

    def test_roundtrip_and_sizes(self):
        c = cipher(1); payload = "hello".encode()
        h = P.encode_header(2, 1, 7, P.PacketType.TEXT, len(payload)); wire, tag = c.seal(h, payload)
        frame = P.assemble(h, wire, tag)
        self.assertEqual(len(frame), P.HEADER_LEN + 5 + P.TAG_LEN)
        pk = P.parse(frame); self.assertEqual((pk.dst, pk.src, pk.message_id, pk.ptype), (2, 1, 7, 1))
        self.assertNotEqual(pk.payload, payload)                       # the payload on the wire is ciphertext
        self.assertEqual(cipher(2).open(pk.header, pk.payload, pk.tag), payload)

    def test_malformed_frames_rejected(self):
        good = P.assemble(P.encode_header(2, 1, 1, 1, 0), b"", bytes(16))
        P.parse(good)
        with self.assertRaises(P.PacketError) as cm: P.parse(bytes([1]) + good[1:])
        self.assertIn("legacy unencrypted", str(cm.exception))
        for bad in (b"", good[:-1], good + b"x", bytes([9]) + good[1:], good[:9] + bytes([9]) + good[10:], good[:10] + bytes([4]) + good[11:]):
            with self.assertRaises(P.PacketError): P.parse(bad)

    def test_limits(self):
        with self.assertRaises(P.PacketError): P.encode_header(2, 1, 1, 1, P.MAX_PAYLOAD + 1)
        with self.assertRaises(P.PacketError): P.encode_header(70000, 1, 1, 1, 0)
        self.assertEqual(P.MAX_PAYLOAD, 228); self.assertLessEqual(P.MAX_TEXT_BYTES, P.MAX_PAYLOAD)

    def test_ack_and_location_codecs(self):
        self.assertEqual(P.ack_payload(0xA1B2C3D4).hex(), "a1b2c3d4"); self.assertEqual(P.parse_ack_payload(bytes.fromhex("a1b2c3d4")), 0xA1B2C3D4)
        loc = P.encode_location(20.2961, 85.8245, 1766000000, 8); self.assertEqual(len(loc), 13)
        lat, lon, utc, sats = P.decode_location(loc)
        self.assertAlmostEqual(lat, 20.2961, 6); self.assertAlmostEqual(lon, 85.8245, 6); self.assertEqual((utc, sats), (1766000000, 8))
        self.assertEqual(loc.hex(), "0c18f0683327c7886943058008")   # golden vector, also in docs/PROTOCOL.md
        with self.assertRaises(P.PacketError): P.encode_location(91, 0, 0, 0)


if __name__ == "__main__":
    unittest.main()
