"""GPS track log (CSV, one file per UTC day: logs/YYYY-MM-DD.csv).

Rules: own position every `own_interval_s` (10 s) while the fix is valid - nothing is written for an invalid fix;
a peer position whenever a valid LOCATION packet arrives; unavailable fields stay blank. Rows are buffered and
written in batches (`flush_interval_s`) to spare the SD card; a failed write keeps the rows and retries."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Callable, Optional

from .filesystem import FileSystem

COLUMNS = ("utc_time", "node_id", "source", "latitude", "longitude", "altitude_m", "speed_kmh", "satellites", "hdop",
           "rssi_dbm", "snr_db", "message_id")


def fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(v, nd: int) -> str:
    return "" if v is None else f"{v:.{nd}f}"


class LocationLogger:
    def __init__(self, fs: FileSystem, node_id: str, *, folder: str = "logs", own_interval_s: float = 10.0, flush_interval_s: float = 30.0,
                 max_buffer: int = 500, enabled: Callable[[], bool] = lambda: True, log: Callable[[str, str], None] = lambda m, l="INFO": None) -> None:
        self.fs, self.node_id, self.folder = fs, node_id, folder
        self.own_interval_s, self.flush_interval_s, self.max_buffer = own_interval_s, flush_interval_s, max_buffer
        self.enabled, self.log = enabled, log
        self._buf: list[tuple[str, list[str]]] = []  # (YYYY-MM-DD, row)
        self._own_acc = own_interval_s   # log the first valid fix right away
        self._flush_acc = 0.0
        self.rows_written = self.dropped = 0
        self.last_error = ""
        self._failing = False

    @property
    def rows_buffered(self) -> int:
        return len(self._buf)

    # ---- producers -------------------------------------------------------
    def tick(self, dt: float, fix, source: str = "gps") -> None:
        """Call every simulation step with the receiver's current fix."""
        self._own_acc += dt
        self._flush_acc += dt
        if self._own_acc >= self.own_interval_s and fix.valid and fix.utc is not None and self.enabled():
            self._own_acc = 0.0
            self._add(fix.utc, self.node_id, source, fix.lat, fix.lon, fix.altitude_m, fix.speed_kmh, fix.satellites, fix.hdop, None, None, None)
        if self._flush_acc >= self.flush_interval_s:
            self.flush()

    def log_peer(self, node_id: str, utc_epoch: int, lat: float, lon: float, sats: Optional[int], rssi: Optional[float],
                 snr: Optional[float], message_id: Optional[int]) -> None:
        if not self.enabled():
            return
        self._add(datetime.fromtimestamp(utc_epoch, timezone.utc), node_id, "lora", lat, lon, None, None, sats, None, rssi, snr, message_id)

    def _add(self, utc: datetime, node_id, source, lat, lon, alt, speed, sats, hdop, rssi, snr, mid) -> None:
        row = [fmt_utc(utc), node_id, source, _num(lat, 7), _num(lon, 7), _num(alt, 1), _num(speed, 1),
               "" if sats is None else str(int(sats)), _num(hdop, 1), _num(rssi, 1), _num(snr, 1), "" if mid is None else str(int(mid))]
        self._buf.append((utc.astimezone(timezone.utc).strftime("%Y-%m-%d"), row))
        if len(self._buf) > self.max_buffer:
            del self._buf[0]
            self.dropped += 1
            if self.dropped == 1:
                self.log("GPS log buffer full (storage not writable?) - dropping the oldest rows", "ERROR")

    # ---- writing ---------------------------------------------------------
    def flush(self) -> bool:
        self._flush_acc = 0.0
        if not self._buf:
            return True
        by_day: dict[str, list[list[str]]] = {}
        for day, row in self._buf:
            by_day.setdefault(day, []).append(row)
        written: set[str] = set()
        try:
            for day, rows in sorted(by_day.items()):
                rel = f"{self.folder}/{day}.csv"
                out = io.StringIO()
                w = csv.writer(out, lineterminator="\n")
                if not self.fs.exists(rel) or self.fs.size(rel) == 0:
                    w.writerow(COLUMNS)
                w.writerows(rows)
                self.fs.append_text(rel, out.getvalue())
                written.add(day)
                self.rows_written += len(rows)
        except OSError as exc:
            self.last_error = str(exc)[:80]
            self._buf = [(d, r) for d, r in self._buf if d not in written]  # keep only what was not written
            if not self._failing:
                self._failing = True
                self.log(f"GPS log write failed ({exc}); keeping {len(self._buf)} rows in memory and retrying", "ERROR")
            return False
        self._buf.clear()
        if self._failing:
            self._failing = False
            self.log("GPS log writing recovered", "INFO")
        self.last_error = ""
        return True

    def close(self) -> None:
        self.flush()

    # ---- information -------------------------------------------------------
    def files(self) -> list[str]:
        return [n for n in self.fs.listdir(self.folder) if n.endswith(".csv")]

    def usage_bytes(self) -> int:
        return sum(self.fs.size(f"{self.folder}/{n}") for n in self.files())
