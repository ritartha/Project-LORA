"""TEST-ONLY key material. This key exists solely inside the test suite and protects nothing; the application never uses it."""
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from communication.encryption import AesGcmCipher
from communication.keystore import Device, KeySet


def make_keyset(seed: bytes = b"unit-test-key-NOT-A-REAL-KEY", dev: bool = True) -> KeySet:
    return KeySet(hashlib.sha256(seed).digest(), {1: Device(1, 0x11111111, "node_a"), 2: Device(2, 0x22222222, "node_b")}, dev, "test")


KS = make_keyset()


def cipher(address: int, keyset: KeySet = KS) -> AesGcmCipher:
    return AesGcmCipher(keyset, address)
