"""NMEA 0183 parsing (GGA, RMC, GSA, VTG) with checksum validation, modelled on TinyGPS++ behaviour,
plus an NmeaGps source and optional serial / file-replay readers. Standard library only (pyserial optional)."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .gps_interface import NO_FIX, GpsFix, GpsSource

KNOT_KMH = 1.852


def checksum_ok(sentence: str) -> bool:
    s = sentence.strip()
    if not s.startswith("$") or "*" not in s:
        return False
    body, _, cs = s[1:].partition("*")
    try:
        want = int(cs[:2], 16)
    except ValueError:
        return False
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    return calc == want


def _coord(value: str, hemi: str, deg_digits: int) -> Optional[float]:
    if not value or hemi not in ("N", "S", "E", "W") or len(value) <= deg_digits:
        return None
    try:
        deg, minutes = int(value[:deg_digits]), float(value[deg_digits:])
    except ValueError:
        return None
    if minutes >= 60:
        return None
    out = deg + minutes / 60.0
    out = -out if hemi in ("S", "W") else out
    limit = 90 if deg_digits == 2 else 180
    return out if abs(out) <= limit else None


def _f(s: str) -> Optional[float]:
    try:
        return float(s) if s != "" else None
    except ValueError:
        return None


class NmeaParser:
    def __init__(self, max_age_s: float = 3.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.max_age_s, self.clock = max_age_s, clock
        self.sentences_ok = self.sentences_bad = 0
        self._lat = self._lon = None
        self._pos_valid = False
        self._pos_time = -1e9
        self._alt = self._hdop = self._course = None
        self._sats = 0
        self._speed_kmh = 0.0
        self._utc_time = None  # (h, m, s)
        self._utc_date = None  # (y, m, d)

    def feed(self, line: str) -> Optional[str]:
        """Apply one sentence. Returns its type (GGA/RMC/GSA/VTG) or None if invalid/ignored."""
        line = line.strip()
        if not checksum_ok(line):
            if line:
                self.sentences_bad += 1
            return None
        f = line[1:].partition("*")[0].split(",")
        kind = f[0][2:] if len(f[0]) >= 5 else ""
        handler = {"GGA": self._gga, "RMC": self._rmc, "GSA": self._gsa, "VTG": self._vtg}.get(kind)
        if handler is None:
            return None
        handler(f)
        self.sentences_ok += 1
        return kind

    def _time(self, s: str) -> None:
        if len(s) >= 6 and s[:6].isdigit():
            self._utc_time = (int(s[0:2]), int(s[2:4]), int(float(s[4:])))

    def _position(self, lat_s, ns, lon_s, ew, valid: bool) -> None:
        lat, lon = _coord(lat_s, ns, 2), _coord(lon_s, ew, 3)
        if valid and lat is not None and lon is not None:
            self._lat, self._lon, self._pos_valid, self._pos_time = lat, lon, True, self.clock()
        elif not valid:
            self._pos_valid = False

    def _gga(self, f: list[str]) -> None:
        if len(f) < 10:
            return
        self._time(f[1])
        quality = int(f[6]) if f[6].isdigit() else 0
        self._position(f[2], f[3], f[4], f[5], quality > 0)
        self._sats = int(f[7]) if f[7].isdigit() else 0
        self._hdop = _f(f[8]) if _f(f[8]) is not None else self._hdop
        self._alt = _f(f[9]) if _f(f[9]) is not None else self._alt

    def _rmc(self, f: list[str]) -> None:
        if len(f) < 10:
            return
        self._time(f[1])
        self._position(f[3], f[4], f[5], f[6], f[2] == "A")
        sp, co = _f(f[7]), _f(f[8])
        if f[2] == "A":
            self._speed_kmh = (sp or 0.0) * KNOT_KMH
            self._course = co
        if len(f[9]) == 6 and f[9].isdigit():
            yy = int(f[9][4:6])
            self._utc_date = ((1900 if yy >= 80 else 2000) + yy, int(f[9][2:4]), int(f[9][0:2]))  # GPS epoch pivot: 80..99 -> 19xx

    def _gsa(self, f: list[str]) -> None:
        if len(f) >= 17 and _f(f[16]) is not None:
            self._hdop = _f(f[16])

    def _vtg(self, f: list[str]) -> None:
        if len(f) >= 8 and _f(f[7]) is not None:
            self._speed_kmh = _f(f[7])  # type: ignore[assignment]

    @property
    def fix(self) -> GpsFix:
        if not self._pos_valid or self.clock() - self._pos_time > self.max_age_s:
            return NO_FIX
        utc = None
        if self._utc_time:
            try:
                y, mo, d = self._utc_date or datetime.now(timezone.utc).timetuple()[:3]
                utc = datetime(y, mo, d, *self._utc_time, tzinfo=timezone.utc)
            except ValueError:
                utc = None
        return GpsFix(True, self._lat, self._lon, self._alt, self._speed_kmh, self._course, self._sats, self._hdop, utc)


class NmeaGps(GpsSource):
    name = "NMEA"

    def __init__(self, source_label: str = "NMEA", max_age_s: float = 3.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.parser = NmeaParser(max_age_s, clock)
        self.source_label = source_label
        self.enabled = True
        self.error = ""

    @property
    def fix(self) -> GpsFix:
        return self.parser.fix if self.enabled else NO_FIX

    def feed(self, line: str) -> Optional[str]:
        return self.parser.feed(line)

    def update(self, dt: float) -> None:
        pass  # fix age is evaluated on access

    def describe(self) -> str:
        return f"NMEA \u00b7 {self.source_label}" + (f" ({self.error})" if self.error else "")


class _Reader(threading.Thread):
    def __init__(self, gps: NmeaGps) -> None:
        super().__init__(daemon=True, name="nmea-reader")
        self.gps, self._stop_ev = gps, threading.Event()

    def stop(self) -> None:
        self._stop_ev.set()


class SerialNmeaReader(_Reader):
    """Reads a real receiver (e.g. NEO-M8N on a USB-serial adapter). Needs `pip install pyserial`."""

    def __init__(self, gps: NmeaGps, port: str, baud: int = 9600) -> None:
        super().__init__(gps)
        self.port, self.baud = port, baud

    def run(self) -> None:
        try:
            import serial  # type: ignore
        except ImportError:
            self.gps.error = "pyserial not installed"
            return
        try:
            with serial.Serial(self.port, self.baud, timeout=1) as ser:
                while not self._stop_ev.is_set():
                    raw = ser.readline()
                    if raw:
                        self.gps.feed(raw.decode("ascii", "ignore"))
        except (OSError, ValueError, serial.SerialException) as exc:
            self.gps.error = f"{self.port}: {exc}"[:60]


class FileNmeaReader(_Reader):
    """Replays a recorded NMEA log (one sentence per line) for development without a receiver."""

    def __init__(self, gps: NmeaGps, path: Path, delay_s: float = 0.2, loop: bool = True) -> None:
        super().__init__(gps)
        self.path, self.delay_s, self.loop = Path(path), delay_s, loop

    def run(self) -> None:
        try:
            lines = self.path.read_text(encoding="ascii", errors="ignore").splitlines()
        except OSError as exc:
            self.gps.error = f"{self.path.name}: {exc.strerror}"
            return
        while not self._stop_ev.is_set():
            for line in lines:
                if self._stop_ev.wait(self.delay_s):
                    return
                self.gps.feed(line)
            if not self.loop:
                return
