"""Transport abstraction. The protocol only talks to this interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, Optional


class RadioInterface(ABC):
    on_frame: Optional[Callable[[bytes, float, float], None]] = None  # (frame, rssi_dbm, snr_db)
    on_tx_done: Optional[Callable[[int], None]] = None  # (tx_id returned by send)

    @property
    @abstractmethod
    def connected(self) -> bool: ...

    @property
    @abstractmethod
    def busy(self) -> bool:
        """True while this radio is transmitting."""

    @abstractmethod
    def send(self, frame: bytes) -> Optional[int]:
        """Queue a frame for transmission. Returns a tx id, or None if it was refused."""


class SX1262Transport(RadioInterface):
    """Future hardware transport (ESP32 + E22-900M22S). Intentionally not implemented in this milestone.

    Mapping notes: send() -> SX1262 SetTx after channel-activity detection; on_frame <- RxDone IRQ with
    packet RSSI/SNR; on_tx_done <- TxDone IRQ; busy <- radio state machine. Config: SF9, BW125, CR4/5."""

    connected = False
    busy = False

    def send(self, frame: bytes) -> Optional[int]:
        raise NotImplementedError("SX1262 hardware access is not part of the desktop simulator")
