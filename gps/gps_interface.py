"""GPS abstraction shared by the simulator and real NMEA receivers (NEO-M8N on the ESP32)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class GpsFix:
    """A position report. When `valid` is False no coordinates are provided at all."""
    valid: bool = False
    lat: Optional[float] = None
    lon: Optional[float] = None
    altitude_m: Optional[float] = None
    speed_kmh: float = 0.0
    course_deg: Optional[float] = None
    satellites: int = 0
    hdop: Optional[float] = None
    utc: Optional[datetime] = None  # timezone-aware UTC


NO_FIX = GpsFix()


class GpsSource(ABC):
    name = "gps"
    enabled: bool = True

    @property
    @abstractmethod
    def fix(self) -> GpsFix: ...

    @abstractmethod
    def update(self, dt: float) -> None:
        """Advance time (simulator) or age the data (receiver)."""

    def describe(self) -> str:
        return self.name
