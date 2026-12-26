"""AES-256-GCM packet sealing (the `cryptography` library).

Wire: the 11-byte header is the GCM *additional authenticated data* (so any change to version/to/from/id/type/length
is detected), the payload is encrypted, and the 16-byte GCM tag follows it.

NONCE (12 bytes, fixed layout - implement exactly this in the ESP32 firmware):
    bytes 0..3   SENDER UID   u32 big-endian, provisioned per device, unique per key
    bytes 4..7   COUNTER HIGH u32 big-endian, currently always 0 (reserved: the 64-bit invocation counter's upper half)
    bytes 8..11  COUNTER LOW  u32 big-endian, = the packet's message_id
The nonce is not transmitted: the receiver rebuilds it from the sender's address (-> UID via the keyset) and message_id.
Uniqueness per (key, sender UID, counter) comes from the persistent counter (see counter.py). Retransmissions resend the
original ciphertext bytes, so they never encrypt anything twice under one nonce."""
from __future__ import annotations

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .keystore import KeySet
from .packet import HEADER_LEN, TAG_LEN, VERSION


class AuthError(Exception):
    """The packet failed authentication (modified, wrong key, unknown sender)."""


class NonceError(RuntimeError):
    """Refusing to encrypt: it could reuse a nonce."""


def make_nonce(sender_uid: int, message_id: int) -> bytes:
    return sender_uid.to_bytes(4, "big") + b"\x00\x00\x00\x00" + message_id.to_bytes(4, "big")


class AesGcmCipher:
    name = "AES-256-GCM"
    secure = True
    version = VERSION

    def __init__(self, keyset: KeySet, own_address: int) -> None:
        self.keyset, self.own_address = keyset, own_address
        self._aead = AESGCM(keyset.key)
        self._own_uid = keyset.uid_of(own_address)
        self._last_id = 0  # highest id sealed by this instance: ids must strictly increase

    @staticmethod
    def _src_and_id(header: bytes) -> tuple[int, int]:
        if len(header) != HEADER_LEN or header[0] != VERSION:
            raise ValueError("not a v2 header")
        return int.from_bytes(header[3:5], "big"), int.from_bytes(header[5:9], "big")

    def seal(self, header: bytes, payload: bytes) -> tuple[bytes, bytes]:
        src, mid = self._src_and_id(header)
        if src != self.own_address:
            raise NonceError("can only encrypt packets from this device's own address")
        if mid <= self._last_id:
            raise NonceError(f"message id {mid} is not above {self._last_id}: refusing to reuse a nonce")
        out = self._aead.encrypt(make_nonce(self._own_uid, mid), payload, header)
        self._last_id = mid
        return out[:-TAG_LEN], out[-TAG_LEN:]

    def open(self, header: bytes, payload: bytes, tag: bytes) -> bytes:
        try:
            src, mid = self._src_and_id(header)
            uid = self.keyset.uid_of(src)
        except (ValueError, KeyError) as exc:
            raise AuthError(f"cannot authenticate: {exc}") from None
        try:
            return self._aead.decrypt(make_nonce(uid, mid), payload + tag, header)
        except InvalidTag:
            raise AuthError("authentication failed (modified packet, wrong key or wrong header)") from None
