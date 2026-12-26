"""Shared virtual LoRa channel (hosted by the controller hub). Pure Python, deterministic with a seed.

Signal model: RSSI = 22 dBm - (31.2 dB + 27 log10(distance in m)) - extra loss from "signal quality"; SNR = RSSI - noise floor (capped).
Rules: one transmission on air at a time (FIFO queue = listen-before-talk), half-duplex by construction,
Semtech airtime formula, signal quality -> RSSI/SNR, weak-signal and random loss, extra delay,
and one-shot fault injection (drop / duplicate / corrupt the next transmission).
"""
from __future__ import annotations

import math
import random
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

TX_POWER_DBM = 22.0     # E22-900M22S
PATH_LOSS_1M_DB = 31.2  # free-space loss at 1 m, 866 MHz
PATH_LOSS_EXP = 2.7     # rural / lightly obstructed
NOISE_FLOOR_DBM = -117.0  # -174 + 10log10(125 kHz) + 6 dB noise figure
SNR_CAP_DB = 10.0
EXTRA_LOSS_DB_PER_QUALITY = 0.6  # signal_quality 100 -> 0 dB extra loss, 0 -> 60 dB

DEMOD_SNR_LIMIT = {7: -7.5, 8: -10.0, 9: -12.5, 10: -15.0, 11: -17.5, 12: -20.0}


def airtime_s(payload_len: int, sf: int = 9, bw_khz: int = 125, cr: int = 5, preamble: int = 8,
              explicit_header: bool = True, crc: bool = True) -> float:
    """Semtech LoRa time-on-air. cr is 5..8 for coding rates 4/5..4/8."""
    tsym = (2 ** sf) / (bw_khz * 1000.0)
    de = 1 if tsym > 0.016 else 0
    ih = 0 if explicit_header else 1
    num = 8 * payload_len - 4 * sf + 28 + (16 if crc else 0) - 20 * ih
    n_payload = 8 + max(math.ceil(num / (4 * (sf - 2 * de))) * cr, 0)
    return (preamble + 4.25) * tsym + n_payload * tsym


@dataclass
class ChannelParams:
    loss_pct: float = 0.0
    extra_delay_ms: float = 0.0
    signal_quality: float = 100.0  # 0..100: environment (extra attenuation); 100 = ideal
    distance_m: float = 100.0  # separation of the nodes; the hub updates it from their true positions
    sf: int = 9
    bw_khz: int = 125
    cr: int = 5


@dataclass
class Transmission:
    tx_id: int
    src: str
    seq: int
    data: bytes
    submitted: float
    start: float = 0.0
    end: float = 0.0
    airtime: float = 0.0


class RadioChannel:
    def __init__(self, params: Optional[ChannelParams] = None, nodes=("a", "b"), clock=time.monotonic, seed: Optional[int] = None) -> None:
        self.params = params or ChannelParams()
        self.nodes = tuple(nodes)
        self.clock = clock
        self.rng = random.Random(seed)
        self.queue: deque[Transmission] = deque()
        self.active: Optional[Transmission] = None
        self.busy_until = -1e18
        self._inflight: list[tuple[float, dict]] = []
        self._next_id = 1
        self._inject = {"drop": 0, "duplicate": 0, "corrupt": 0}
        self._airlog: deque[tuple[float, float]] = deque()
        self.stats = {"tx": 0, "delivered": 0, "lost": 0, "corrupted": 0, "duplicated": 0}

    # ---- API -----------------------------------------------------------
    def submit(self, src: str, data: bytes, seq: int = 0, now: Optional[float] = None) -> Transmission:
        now = self.clock() if now is None else now
        tx = Transmission(self._next_id, src, seq, bytes(data), now)
        self._next_id += 1
        self.queue.append(tx)
        return tx

    def inject_next(self, kind: str) -> None:
        if kind not in self._inject:
            raise ValueError(f"unknown injection {kind!r}")
        self._inject[kind] += 1

    def status(self, now: Optional[float] = None) -> dict:
        now = self.clock() if now is None else now
        while self._airlog and self._airlog[0][0] < now - 60:
            self._airlog.popleft()
        duty = sum(a for _, a in self._airlog) / 60.0 * 100.0
        return {"busy": self.active is not None, "queued": len(self.queue), "duty_pct": round(duty, 2),
                "pending_inject": dict(self._inject), **self.stats}

    def advance(self, now: Optional[float] = None) -> list[dict]:
        now = self.clock() if now is None else now
        events: list[dict] = []
        while True:
            if self.active is not None and self.active.end <= now:
                self._finish(self.active, events)
                self.busy_until = self.active.end
                self.active = None
                continue
            if self.active is None and self.queue:
                tx = self.queue[0]
                start = max(tx.submitted, self.busy_until)
                if start <= now:
                    self.queue.popleft()
                    p = self.params
                    tx.start, tx.airtime = start, airtime_s(len(tx.data), p.sf, p.bw_khz, p.cr)
                    tx.end = start + tx.airtime
                    self.active = tx
                    self.stats["tx"] += 1
                    self._airlog.append((tx.end, tx.airtime))
                    events.append({"kind": "tx_start", "src": tx.src, "seq": tx.seq, "tx_id": tx.tx_id,
                                   "airtime": tx.airtime, "size": len(tx.data)})
                    continue
            break
        due = sorted((x for x in self._inflight if x[0] <= now), key=lambda x: x[0])
        self._inflight = [x for x in self._inflight if x[0] > now]
        for _, ev in due:
            self.stats["delivered"] += 1
            events.append(ev)
        return events

    # ---- internals -----------------------------------------------------
    def _take(self, kind: str) -> bool:
        if self._inject[kind] > 0:
            self._inject[kind] -= 1
            return True
        return False

    def _finish(self, tx: Transmission, events: list[dict]) -> None:
        p = self.params
        events.append({"kind": "tx_done", "src": tx.src, "seq": tx.seq, "tx_id": tx.tx_id, "airtime": tx.airtime})
        inj_drop, inj_dup, inj_cor = self._take("drop"), self._take("duplicate"), self._take("corrupt")
        q = max(0.0, min(100.0, p.signal_quality))
        for dst in self.nodes:
            if dst == tx.src:
                continue
            path_loss = PATH_LOSS_1M_DB + 10 * PATH_LOSS_EXP * math.log10(max(1.0, p.distance_m))
            rssi = TX_POWER_DBM - path_loss - (100.0 - q) * EXTRA_LOSS_DB_PER_QUALITY + self.rng.gauss(0, 1.5)
            snr = min(SNR_CAP_DB, rssi - NOISE_FLOOR_DBM) + self.rng.gauss(0, 0.8)
            reason = None
            if inj_drop:
                reason = "injected drop"
            elif snr < DEMOD_SNR_LIMIT.get(p.sf, -12.5):
                reason = "weak signal (SNR below demodulation limit)"
            elif self.rng.random() * 100.0 < p.loss_pct:
                reason = f"random loss ({p.loss_pct:g}%)"
            if reason:
                self.stats["lost"] += 1
                events.append({"kind": "drop", "src": tx.src, "dst": dst, "tx_id": tx.tx_id, "reason": reason})
                continue
            data, corrupted = tx.data, False
            if inj_cor and data:
                b = bytearray(data)
                b[self.rng.randrange(len(b))] ^= 1 << self.rng.randrange(8)
                data, corrupted = bytes(b), True
                self.stats["corrupted"] += 1
            due = tx.end + p.extra_delay_ms / 1000.0
            ev = {"kind": "rx", "src": tx.src, "dst": dst, "tx_id": tx.tx_id, "data": data,
                  "rssi": round(rssi, 1), "snr": round(snr, 1), "corrupted": corrupted, "dup": False}
            self._inflight.append((due, ev))
            if inj_dup:
                self.stats["duplicated"] += 1
                self._inflight.append((due + 0.25, dict(ev, dup=True)))
