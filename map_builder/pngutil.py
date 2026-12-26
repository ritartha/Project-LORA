"""PNG validation and a minimal encoder, standard library only (no Pillow needed)."""
from __future__ import annotations

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SAMPLES = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def check_png(data: bytes, full: bool = True) -> tuple[int, int, str | None]:
    """Return (width, height, error). error is None for a sound PNG.
    full=True also verifies every chunk CRC and that the pixel data decompresses to the right size."""
    if len(data) < 33 or data[:8] != SIGNATURE:
        return 0, 0, "not a PNG (bad signature)"
    pos, width, height, ihdr, idat, seen_end, interlace = 8, 0, 0, None, bytearray(), False, 0
    first = True
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 8 + length + 4
        if end > len(data):
            return width, height, "truncated chunk"
        body, crc = data[pos + 8:pos + 8 + length], struct.unpack(">I", data[end - 4:end])[0]
        if first:
            if ctype != b"IHDR" or length != 13:
                return 0, 0, "first chunk is not a valid IHDR"
            width, height, depth, ctype_, _, _, interlace = struct.unpack(">IIBBBBB", body)
            ihdr, first = (depth, ctype_), False
            if width == 0 or height == 0 or ctype_ not in _SAMPLES:
                return width, height, "invalid IHDR values"
        if full and (zlib.crc32(ctype + body) & 0xFFFFFFFF) != crc:
            return width, height, f"CRC mismatch in {ctype.decode('latin1')} chunk"
        if ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            seen_end = True
            break
        pos = end
    if ihdr is None:
        return 0, 0, "no IHDR"
    if not seen_end:
        return width, height, "missing IEND (file truncated?)"
    if not idat:
        return width, height, "no image data"
    if full:
        try:
            raw = zlib.decompress(bytes(idat))
        except zlib.error as exc:
            return width, height, f"corrupt image data ({exc})"
        if not interlace:
            bpp = ihdr[0] * _SAMPLES[ihdr[1]]
            expect = height * (1 + (width * bpp + 7) // 8)
            if len(raw) != expect:
                return width, height, f"image data is {len(raw)} bytes, expected {expect}"
    return width, height, None


def _chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)


def encode_rgb(width: int, height: int, rgb: bytes) -> bytes:
    """Encode 8-bit RGB (len = w*h*3) as a PNG."""
    if len(rgb) != width * height * 3:
        raise ValueError("pixel buffer has the wrong size")
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))
    return SIGNATURE + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + _chunk(b"IDAT", zlib.compress(raw, 9)) + _chunk(b"IEND", b"")
