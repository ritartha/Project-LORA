"""Binary packet format (protocol v2, AES-256-GCM). Fixed-width, big-endian, no Python-specific encodings.

    offset size field
    0      1    version        = 2   (v1 was the unencrypted Phase 2-5 format and is rejected)
    1      2    to             destination node address (0xFFFF = broadcast)
    3      2    from           source node address
    5      4    message_id     u32, unique per sender
    9      1    type           1 TEXT, 2 ACK, 3 LOCATION
    10     1    length         number of payload bytes that follow
    11     len  payload
    11+len 16   tag            AES-GCM authentication tag; payload is the ciphertext

The header (first 11 bytes) is sent in clear and is authenticated (GCM additional data); payload is encrypted.
Total frame size is at most 255 bytes (SX1262 limit).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

VERSION = 2
HEADER_FMT = ">BHHIBB"
HEADER_LEN = struct.calcsize(HEADER_FMT)  # 11
TAG_LEN = 16
BROADCAST = 0xFFFF
MAX_FRAME = 255
MAX_PAYLOAD = MAX_FRAME - HEADER_LEN - TAG_LEN  # 228
MAX_TEXT_CHARS = 150
MAX_TEXT_BYTES = 220  # UTF-8 bytes; a 150-character message of non-ASCII text must still fit one frame


class PacketType(IntEnum):
    TEXT = 1
    ACK = 2
    LOCATION = 3


class PacketError(ValueError):
    """Malformed frame."""


@dataclass(frozen=True)
class Packet:
    version: int
    dst: int
    src: int
    message_id: int
    ptype: int
    payload: bytes  # as on the wire (ciphertext once encryption is active)
    tag: bytes
    header: bytes  # raw 11 header bytes (authenticated data)


def encode_header(dst: int, src: int, message_id: int, ptype: int, length: int, version: int = VERSION) -> bytes:
    if not (0 <= dst <= 0xFFFF and 0 <= src <= 0xFFFF):
        raise PacketError("address out of range")
    if not 0 <= message_id <= 0xFFFFFFFF:
        raise PacketError("message id out of range")
    if not 0 <= length <= MAX_PAYLOAD:
        raise PacketError(f"payload length {length} exceeds {MAX_PAYLOAD}")
    return struct.pack(HEADER_FMT, version, dst, src, message_id, int(ptype), length)


def assemble(header: bytes, payload: bytes, tag: bytes) -> bytes:
    if len(header) != HEADER_LEN or len(tag) != TAG_LEN:
        raise PacketError("bad header or tag size")
    return header + payload + tag


def parse(frame: bytes) -> Packet:
    if len(frame) < HEADER_LEN + TAG_LEN:
        raise PacketError("frame too short")
    if len(frame) > MAX_FRAME:
        raise PacketError("frame too long")
    version, dst, src, mid, ptype, length = struct.unpack_from(HEADER_FMT, frame)
    if version != VERSION:
        raise PacketError(f"unsupported version {version}" + (" (legacy unencrypted format)" if version == 1 else ""))
    if len(frame) != HEADER_LEN + length + TAG_LEN:
        raise PacketError("length field does not match frame size")
    if ptype not in (1, 2, 3):
        raise PacketError(f"unknown packet type {ptype}")
    return Packet(version, dst, src, mid, ptype, frame[HEADER_LEN:HEADER_LEN + length], frame[-TAG_LEN:], frame[:HEADER_LEN])


# ACK payload: u32 id of the message being acknowledged
def ack_payload(acked_id: int) -> bytes:
    return struct.pack(">I", acked_id)


def parse_ack_payload(payload: bytes) -> int:
    if len(payload) != 4:
        raise PacketError("ACK payload must be 4 bytes")
    return struct.unpack(">I", payload)[0]


# LOCATION payload (13 bytes): i32 lat, i32 lon (1e-7 degrees), u32 UTC epoch seconds, u8 satellites
LOCATION_FMT = ">iiIB"


def encode_location(lat: float, lon: float, utc: int, sats: int) -> bytes:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise PacketError("coordinate out of range")
    return struct.pack(LOCATION_FMT, round(lat * 1e7), round(lon * 1e7), int(utc), min(255, max(0, sats)))


def decode_location(payload: bytes) -> tuple[float, float, int, int]:
    if len(payload) != struct.calcsize(LOCATION_FMT):
        raise PacketError("LOCATION payload must be 13 bytes")
    lat, lon, utc, sats = struct.unpack(LOCATION_FMT, payload)
    return lat / 1e7, lon / 1e7, utc, sats
