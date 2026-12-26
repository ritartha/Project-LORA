"""Simulator radio: frames travel to the controller hub, which hosts the shared virtual LoRa channel."""
from __future__ import annotations

from typing import Callable, Optional

from .radio_interface import RadioInterface


class VirtualRadioTransport(RadioInterface):
    def __init__(self, link, is_connected: Callable[[], bool], log: Callable[..., None]) -> None:
        self.link, self._is_connected, self.log = link, is_connected, log
        self._seq = 0
        self._tx_active = False
        self.on_tx_start: Optional[Callable[[int], None]] = None
        self.stats = {"tx": 0, "rx": 0, "refused": 0, "rx_dropped": 0}

    @property
    def connected(self) -> bool:
        return self._is_connected()

    @property
    def busy(self) -> bool:
        return self._tx_active

    def send(self, frame: bytes) -> Optional[int]:
        if not self._is_connected():
            self.stats["refused"] += 1
            self.log("TX refused: radio disconnected", "WARN")
            return None
        if self.link is None or not self.link.connected:
            self.stats["refused"] += 1
            self.log("TX refused: no radio channel (controller not reachable)", "WARN")
            return None
        self._seq += 1
        self.stats["tx"] += 1
        self.link.send_tx(self._seq, frame)
        return self._seq

    def handle_event(self, cmd: dict) -> bool:
        """Process a channel event from the hub. Returns False if the command is not a radio event."""
        c = cmd.get("cmd")
        if c == "tx_start":
            self._tx_active = True
            if self.on_tx_start:
                self.on_tx_start(int(cmd.get("tx_seq", 0)))
        elif c == "tx_done":
            self._tx_active = False
            if self.on_tx_done:
                self.on_tx_done(int(cmd.get("tx_seq", 0)))
        elif c == "rx":
            if not self._is_connected():
                self.stats["rx_dropped"] += 1
                self.log("RX lost: radio disconnected", "WARN")
                return True
            try:
                data = bytes.fromhex(cmd["data"])
                rssi, snr = float(cmd.get("rssi", -100)), float(cmd.get("snr", 0))
            except (KeyError, ValueError, TypeError) as exc:
                self.log(f"Bad rx event from channel: {exc}", "ERROR")
                return True
            self.stats["rx"] += 1
            if self.on_frame:
                self.on_frame(data, rssi, snr)
        else:
            return False
        return True
