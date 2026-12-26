"""Messenger protocol engine: message ids, ACKs, retries, replay protection, validation.

Pure Python (no pygame, no sockets) so it can be tested alone and later ported to C++.
Retransmissions resend the *identical bytes* (same id, same nonce, same ciphertext).
Receive pipeline: parse -> address check -> AES-GCM authentication -> replay window -> deliver / re-ACK."""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Optional

from .counter import CounterExhausted, CounterLost, MessageCounter  # noqa: F401  (re-exported)
from .encryption import AuthError
from .packet import (BROADCAST, MAX_TEXT_BYTES, MAX_TEXT_CHARS, VERSION, Packet, PacketError, PacketType, ack_payload,
                     assemble, decode_location, encode_header, encode_location, parse, parse_ack_payload)
from .replay import WINDOW, ReplayWindow

MAX_RETRIES = 3
DEFAULT_ACK_TIMEOUT_S = 4.0
TX_WAIT_S = 30.0  # how long we wait for the channel to actually transmit before counting an attempt as lost
FAILED_KEEP = 50
RETRY_SAFE_WINDOW = WINDOW - 16  # a failed message may be re-sent with its old id only while it is this close to our newest id


@dataclass
class Pending:
    msg_id: int
    frame: bytes
    retries: int = 0
    deadline: float = 0.0


class MessengerProtocol:
    def __init__(self, address: int, peer: int, radio, counter: MessageCounter, cipher, *,
                 clock: Callable[[], float] = time.monotonic, ack_timeout_s: float = DEFAULT_ACK_TIMEOUT_S,
                 max_retries: int = MAX_RETRIES, on_text=None, on_delivery=None, on_heard=None, on_location=None,
                 on_replay_state=None, replay_initial=None, log=None) -> None:
        self.address, self.peer, self.radio, self.counter, self.cipher = address, peer, radio, counter, cipher
        self.clock, self.ack_timeout_s, self.max_retries = clock, ack_timeout_s, max_retries
        self.on_text, self.on_delivery, self.on_heard, self.on_location = on_text, on_delivery, on_heard, on_location
        self.on_replay_state = on_replay_state  # (src, highest_id, bitmap) after every accepted packet, for persistence
        self.replay = ReplayWindow(replay_initial)
        self._log = log or (lambda msg, level="INFO": None)
        self.pending: dict[int, Pending] = {}
        self.failed: OrderedDict[int, bytes] = OrderedDict()
        self._tx_map: dict[int, int] = {}
        self.stats = {"tx_text": 0, "tx_ack": 0, "tx_loc": 0, "rx_text": 0, "rx_ack": 0, "rx_loc": 0, "rx_dup": 0, "rx_invalid": 0,
                      "rx_auth_fail": 0, "rx_replay": 0, "retries": 0, "failed": 0, "delivered": 0}
        radio.on_frame = self.on_frame
        radio.on_tx_done = self.on_tx_done

    # ---- sending -------------------------------------------------------
    def _build(self, dst: int, mid: int, ptype: PacketType, payload: bytes) -> bytes:
        header = encode_header(dst, self.address, mid, ptype, len(payload), VERSION)
        wire, tag = self.cipher.seal(header, payload)
        return assemble(header, wire, tag)

    def send_text(self, text: str) -> int:
        """Create, encrypt, queue and transmit a TEXT packet. Returns its message id. Callbacks never fire from here."""
        if not text.strip():
            raise ValueError("empty message")
        data = text.encode("utf-8")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"message longer than {MAX_TEXT_CHARS} characters")
        if len(data) > MAX_TEXT_BYTES:
            raise ValueError(f"message too long for one LoRa frame ({len(data)} > {MAX_TEXT_BYTES} bytes)")
        mid = self.counter.take()
        p = Pending(mid, self._build(self.peer, mid, PacketType.TEXT, data))
        self.pending[mid] = p
        self.stats["tx_text"] += 1
        self._log(f"TX TEXT id={mid} to={self.peer} {len(p.frame)}B")
        self._transmit(p)
        return mid

    def send_location(self, lat: float, lon: float, utc: int, sats: int) -> Optional[int]:
        """Transmit a LOCATION beacon once. No ACK, no retransmission. Returns its id, or None if the radio refused."""
        mid = self.counter.take()
        frame = self._build(self.peer, mid, PacketType.LOCATION, encode_location(lat, lon, utc, sats))
        self.stats["tx_loc"] += 1
        self._log(f"TX LOCATION id={mid} {lat:.5f},{lon:.5f} sats={sats}")
        return mid if self.radio.send(frame) is not None else None

    def _transmit(self, p: Pending) -> None:
        seq = self.radio.send(p.frame)
        if seq is None:
            p.deadline = self.clock() + self.ack_timeout_s  # attempt lost; the retry cycle continues
        else:
            self._tx_map[seq] = p.msg_id
            p.deadline = self.clock() + TX_WAIT_S  # shortened to ack_timeout when the channel reports tx done

    def on_tx_done(self, seq: int) -> None:
        mid = self._tx_map.pop(seq, None)
        p = self.pending.get(mid) if mid is not None else None
        if p:
            p.deadline = self.clock() + self.ack_timeout_s

    def poll(self) -> None:
        now = self.clock()
        for mid, p in list(self.pending.items()):
            if now < p.deadline:
                continue
            if p.retries < self.max_retries:
                p.retries += 1
                self.stats["retries"] += 1
                self._log(f"TX TEXT id={mid} retry {p.retries}/{self.max_retries} (no ACK)", "WARN")
                self._notify(mid, "sending", p.retries, f"no ACK, retry {p.retries}/{self.max_retries}")
                self._transmit(p)
            else:
                del self.pending[mid]
                self.adopt_failed(mid, p.frame)
                self.stats["failed"] += 1
                self._log(f"TX TEXT id={mid} FAILED: no ACK after {self.max_retries} retries", "ERROR")
                self._notify(mid, "failed", p.retries, f"no ACK after {self.max_retries} retries")

    # ---- recovery after a restart ----------------------------------------
    def adopt_pending(self, mid: int, frame: bytes, retries: int) -> None:
        """Resume an unacknowledged message from before a restart: same id, same bytes, retry budget as it was.
        It is treated as timed out immediately, so the next poll() retransmits (or fails it if the budget is spent)."""
        self.pending[mid] = Pending(mid, frame, retries, self.clock())

    def adopt_failed(self, mid: int, frame: bytes) -> None:
        self.failed[mid] = frame
        while len(self.failed) > FAILED_KEEP:
            self.failed.popitem(last=False)

    # ---- manual retry ----------------------------------------------------
    def retry_is_safe(self, mid: int) -> bool:
        """True if the old packet is still inside the receiver's replay window. Beyond that the receiver would
        (correctly) reject it as a replay, so the caller must send the text again as a NEW message."""
        return self.counter.last_issued - mid <= RETRY_SAFE_WINDOW

    def retry(self, mid: int) -> bool:
        """Manual retry of a failed message: same id, same bytes, fresh retry budget (see retry_is_safe)."""
        frame = self.failed.pop(mid, None)
        if frame is None:
            return False
        p = Pending(mid, frame)
        self.pending[mid] = p
        self._log(f"TX TEXT id={mid} manual retry (identical bytes)", "WARN")
        self._notify(mid, "sending", 0, "manual retry")
        self._transmit(p)
        return True

    def discard_failed(self, mid: int) -> None:
        self.failed.pop(mid, None)

    def force_timeout(self) -> int:
        now = self.clock()
        for p in self.pending.values():
            p.deadline = now
        return len(self.pending)

    def shift_deadlines(self, dt: float) -> None:
        """Used while the simulation is paused so timers do not expire."""
        for p in self.pending.values():
            p.deadline += dt

    def _notify(self, mid: int, status: str, retries: int, reason: str) -> None:
        if self.on_delivery:
            self.on_delivery(mid, status, retries, reason)

    # ---- receiving -----------------------------------------------------
    def on_frame(self, data: bytes, rssi: float, snr: float) -> None:
        try:
            pkt = parse(data)
        except PacketError as exc:
            self.stats["rx_invalid"] += 1
            self._log(f"RX invalid packet dropped: {exc} ({len(data)}B, rssi {rssi:.0f})", "ERROR")
            return
        if pkt.dst not in (self.address, BROADCAST):
            self._log(f"RX ignored: addressed to {pkt.dst}", "DEBUG")
            return
        try:
            payload = self.cipher.open(pkt.header, pkt.payload, pkt.tag)
        except AuthError as exc:
            self.stats["rx_auth_fail"] += 1
            self._log(f"RX id={pkt.message_id} from {pkt.src} REJECTED: {exc}", "ERROR")
            return
        verdict = self.replay.check(pkt.src, pkt.message_id)
        if verdict == "old":
            self.stats["rx_replay"] += 1
            self._log(f"RX id={pkt.message_id} from {pkt.src} REJECTED: replay (id is outside the {WINDOW}-packet window)", "ERROR")
            return
        dup = verdict == "dup"
        if not dup:
            state = self.replay.commit(pkt.src, pkt.message_id)
            if self.on_replay_state:
                self.on_replay_state(pkt.src, *state)
            if self.on_heard:  # only fresh, authenticated packets count as "the peer is alive"
                self.on_heard(pkt.src, rssi, snr)
        if pkt.ptype == PacketType.TEXT:
            self._rx_text(pkt, payload, rssi, snr, dup)
        elif dup:
            self.stats["rx_dup"] += 1
            self._log(f"RX {PacketType(pkt.ptype).name} id={pkt.message_id} duplicate ignored", "WARN")
        elif pkt.ptype == PacketType.ACK:
            self._rx_ack(pkt, payload, rssi, snr)
        else:
            self._rx_location(pkt, payload, rssi, snr)

    def _rx_location(self, pkt: Packet, payload: bytes, rssi: float, snr: float) -> None:
        try:
            lat, lon, utc, sats = decode_location(payload)
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise PacketError("coordinate out of range")
        except PacketError as exc:
            self.stats["rx_invalid"] += 1
            self._log(f"RX bad LOCATION payload: {exc}", "ERROR")
            return
        self.stats["rx_loc"] += 1
        self._log(f"RX LOCATION id={pkt.message_id} from {pkt.src} {lat:.5f},{lon:.5f} sats={sats} rssi={rssi:.0f} snr={snr:.1f}")
        if self.on_location:
            self.on_location(pkt.src, lat, lon, utc, sats, pkt.message_id, rssi, snr)

    def _rx_text(self, pkt: Packet, payload: bytes, rssi: float, snr: float, dup: bool) -> None:
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            self.stats["rx_invalid"] += 1
            self._log(f"RX TEXT id={pkt.message_id}: payload is not valid UTF-8, dropped (no ACK)", "ERROR")
            return
        if dup:
            self.stats["rx_dup"] += 1
            self._log(f"RX TEXT id={pkt.message_id} duplicate - not shown again, re-ACKing", "WARN")
        else:
            self.stats["rx_text"] += 1
            self._log(f"RX TEXT id={pkt.message_id} from {pkt.src} rssi={rssi:.0f} snr={snr:.1f}")
            if self.on_text:
                self.on_text(pkt.src, text, pkt.message_id, rssi, snr)
        self._send_ack(pkt.src, pkt.message_id)  # always ACK, even duplicates (our earlier ACK may have been lost)

    def _send_ack(self, dst: int, acked_id: int) -> None:
        mid = self.counter.take()
        frame = self._build(dst, mid, PacketType.ACK, ack_payload(acked_id))
        self.stats["tx_ack"] += 1
        self._log(f"TX ACK id={mid} for #{acked_id} to={dst}")
        self.radio.send(frame)

    def _rx_ack(self, pkt: Packet, payload: bytes, rssi: float, snr: float) -> None:
        try:
            acked = parse_ack_payload(payload)
        except PacketError as exc:
            self.stats["rx_invalid"] += 1
            self._log(f"RX bad ACK: {exc}", "ERROR")
            return
        self.stats["rx_ack"] += 1
        p = self.pending.pop(acked, None)
        late = False
        if p is None and acked in self.failed:
            del self.failed[acked]
            late = True
        elif p is None:
            self._log(f"RX ACK id={pkt.message_id} for unknown #{acked} (already handled)", "DEBUG")
            return
        self.stats["delivered"] += 1
        retries = p.retries if p else self.max_retries
        self._log(f"RX ACK id={pkt.message_id} for #{acked} - delivered" + (" (late ACK)" if late else "") + f" rssi={rssi:.0f}")
        self._notify(acked, "delivered", retries, "late ACK" if late else "ACK received")
