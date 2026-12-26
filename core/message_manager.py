"""Application layer between the chat model (DeviceState) and the protocol engine."""
from __future__ import annotations

import time
from typing import Optional

from pathlib import Path

from communication.counter import CounterLost, MessageCounter
from communication.encryption import AesGcmCipher
from communication.keystore import KeySet, KeysetError
from communication.protocol import DEFAULT_ACK_TIMEOUT_S, MAX_RETRIES, MessengerProtocol
from communication.virtual_radio import VirtualRadioTransport
from .device_manager import ChatMessage, CryptoStatus, DeviceState
from .location_manager import LocationManager


class MessageManager:
    def __init__(self, state: DeviceState, protocol: MessengerProtocol, radio, location=None) -> None:
        self.state, self.protocol, self.radio, self.location = state, protocol, radio, location
        protocol.on_text = self._on_text
        protocol.on_delivery = self._on_delivery
        protocol.on_heard = self._on_heard

    # ---- user actions --------------------------------------------------
    def send_text(self, text: str) -> Optional[ChatMessage]:
        text = text.strip()
        if not text:
            return None
        mid = self.protocol.send_text(text)  # raises ValueError for invalid text
        return self.state.add_outgoing(text, msg_id=mid, status="sending", frame=self.protocol.pending[mid].frame)

    def retry(self, msg: ChatMessage) -> None:
        if self.protocol.retry_is_safe(msg.msg_id):
            if not self.protocol.retry(msg.msg_id):
                self.state.log(f"Cannot retry #{msg.msg_id}: packet no longer available", "ERROR")
            return
        # The old id is too far behind our newest one: the receiver would reject it as a replay.
        # Send the same text again as a brand-new packet (new id, new nonce).
        old = msg.msg_id
        try:
            new = self.protocol.send_text(msg.text)
        except ValueError as exc:
            self.state.log(f"Cannot retry #{old}: {exc}", "ERROR")
            return
        self.protocol.discard_failed(old)
        self.state.renumber_message(msg, new, self.protocol.pending[new].frame)
        self.state.log(f"Retry of #{old} sent as new message #{new} (old id is outside the replay window)", "WARN")

    # ---- driven by the node loop ----------------------------------------
    def recover(self) -> int:
        """After a restart: re-adopt messages that were still being sent and failed ones that can be retried."""
        st = self.state.storage
        if st is None:
            return 0
        n = 0
        for mid, frame, retries in st.in_flight():
            self.protocol.adopt_pending(mid, frame, retries)
            n += 1
        for mid, frame in st.failed_with_frames():
            self.protocol.adopt_failed(mid, frame)
        if n:
            self.state.log(f"Recovered {n} unacknowledged message(s); resending the identical packets", "WARN")
        return n

    def poll(self) -> None:
        self.protocol.poll()
        if self.location:
            self.location.poll()

    def freeze(self, dt: float) -> None:
        self.protocol.shift_deadlines(dt)
        if self.location:
            self.location.shift(dt)

    def force_timeout(self) -> None:
        n = self.protocol.force_timeout()
        self.state.log(f"Forced ACK timeout on {n} pending message(s)", "WARN")

    def handle_radio_event(self, cmd: dict) -> bool:
        return self.radio.handle_event(cmd)

    # ---- protocol callbacks --------------------------------------------
    def _find(self, mid: int) -> Optional[ChatMessage]:
        return next((m for m in reversed(self.state.messages) if m.direction == "out" and m.msg_id == mid), None)

    def _on_delivery(self, mid: int, status: str, retries: int, reason: str) -> None:
        m = self._find(mid)
        if m is None:  # older than the in-memory history window: still keep the database right
            if self.state.storage is not None:
                self.state.storage.set_status(mid, status, retries)
            return
        self.state.set_message_status(m, status, retries)
        self.state.log(f"Message #{mid}: {status} ({reason})", "ERROR" if status == "failed" else "INFO")
        if status == "failed":
            peer = self.state.peer.name or self.state.peer.node_id
            self.state.emit("delivery", f"\u274C {self.state.name}: message to {peer} not delivered ({reason})", f"fail{mid}")

    def _on_text(self, src: int, text: str, mid: int, rssi: float, snr: float) -> None:
        sender = self.state.peer.name or self.state.peer.node_id if src == self.state.peer_address else f"#{src}"
        self.state.add_incoming(text, sender, msg_id=mid, rssi=rssi, snr=snr)

    def _on_heard(self, src: int, rssi: float, snr: float) -> None:
        self.state.rx_until = time.monotonic() + 0.4
        if src == self.state.peer_address:
            p = self.state.peer
            p.last_seen, p.rssi, p.snr = time.time(), rssi, snr


class _BlockedRadio:
    busy = False
    connected = False
    on_frame = None
    on_tx_done = None


class _BlockedProtocol:
    def __init__(self) -> None:
        self.stats: dict = {}
        self.pending: dict = {}
        self.failed: dict = {}


class BlockedMessenger:
    """Used when encryption cannot be guaranteed (no keyset, key/counter mismatch, counter lost).
    It never sends anything and drops everything received - there is no plaintext fallback."""

    location = None

    def __init__(self, state: DeviceState, reason: str) -> None:
        self.state, self.reason = state, reason
        self.radio, self.protocol = _BlockedRadio(), _BlockedProtocol()
        self._warned = False

    def send_text(self, text: str):
        raise ValueError(f"encryption unavailable: {self.reason}")

    def retry(self, msg) -> None:
        self.state.log(f"Cannot retry: encryption unavailable ({self.reason})", "ERROR")

    def poll(self) -> None: ...
    def freeze(self, dt: float) -> None: ...
    def recover(self) -> int: return 0

    def force_timeout(self) -> None:
        self.state.log("Nothing to time out: encryption unavailable", "WARN")

    def handle_radio_event(self, cmd: dict) -> bool:
        if cmd.get("cmd") == "rx" and not self._warned:
            self._warned = True
            self.state.log("Dropping received radio traffic: encryption unavailable (nothing is accepted unencrypted)", "ERROR")
        return cmd.get("cmd") in ("rx", "tx_start", "tx_done")


def build_messenger(state: DeviceState, link, data_dir: Path, clock=time.monotonic, keyset: Optional[KeySet] = None, keyset_error: str = ""):
    """Create radio + protocol + manager for a node. Without a usable keyset/counter the node is blocked, never plaintext."""
    radio = VirtualRadioTransport(link, lambda: state.radio_connected, state.log)
    try:
        if keyset is None:
            raise KeysetError(keyset_error or "no keyset provisioned (run: python -m tools.provision --dev)")
        cipher = AesGcmCipher(keyset, state.address)
        keyset.uid_of(state.peer_address)
        counter = MessageCounter(Path(data_dir) / "counter.json", keyset.key_id)
    except (KeysetError, CounterLost, KeyError) as exc:
        reason = str(exc).strip("'\"")
        state.crypto = CryptoStatus(False, keyset.key_id if keyset else "", bool(keyset and keyset.dev), "", reason)
        state.messenger = BlockedMessenger(state, reason)
        state.log(f"ENCRYPTION UNAVAILABLE - messaging is blocked: {reason}", "ERROR")
        return state.messenger
    storage = state.storage
    proto = MessengerProtocol(state.address, state.peer_address, radio, counter, cipher, clock=clock,
                              ack_timeout_s=float(state.protocol_cfg.get("ack_timeout_s", DEFAULT_ACK_TIMEOUT_S)),
                              max_retries=int(state.protocol_cfg.get("max_retries", MAX_RETRIES)), log=state.log,
                              replay_initial=storage.load_replay(keyset.key_id) if storage else None,
                              on_replay_state=(lambda src, hi, bm: storage.save_replay(keyset.key_id, src, hi, bm)) if storage else None)
    state.crypto = CryptoStatus(True, keyset.key_id, keyset.dev, cipher.name, "")
    state.messenger = MessageManager(state, proto, radio, LocationManager(state, proto, clock))
    state.messenger.recover()
    if keyset.dev:
        state.log(f"Using the DEVELOPMENT keyset (key {keyset.key_id}); real devices must use keys from tools.provision", "WARN")
    return state.messenger
