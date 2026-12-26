"""Anti-replay sliding window (as in IPsec/DTLS), one per sender and key.

An authenticated packet is
  new  - id above anything seen, or inside the window and not yet seen -> accept
  dup  - inside the window and already seen -> not delivered again (a legitimate retransmission, or a replay)
  old  - more than WINDOW below the highest id (or id 0)               -> reject (replay)
State is two integers per sender and is persisted by the caller."""
from __future__ import annotations

from typing import Optional

WINDOW = 64
_MASK = (1 << WINDOW) - 1


class ReplayWindow:
    def __init__(self, state: Optional[dict[int, tuple[int, int]]] = None) -> None:
        self._s: dict[int, tuple[int, int]] = dict(state or {})

    def check(self, src: int, mid: int) -> str:
        if mid <= 0:
            return "old"
        hi, bm = self._s.get(src, (0, 0))
        if mid > hi:
            return "new"
        d = hi - mid
        if d >= WINDOW:
            return "old"
        return "dup" if (bm >> d) & 1 else "new"

    def commit(self, src: int, mid: int) -> tuple[int, int]:
        hi, bm = self._s.get(src, (0, 0))
        if mid > hi:
            shift = mid - hi
            bm = (((bm << shift) & _MASK) | 1) if shift < WINDOW else 1
            hi = mid
        else:
            bm |= 1 << (hi - mid)
        self._s[src] = (hi, bm)
        return hi, bm

    def state(self, src: int) -> tuple[int, int]:
        return self._s.get(src, (0, 0))
