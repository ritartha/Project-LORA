"""Location beacons: send our position periodically, track the peer's position from theirs.

Beacons are separate from text messages: one-shot LOCATION packets, never acknowledged or retransmitted.
No valid GPS fix means no beacon - invalid coordinates are never generated."""
from __future__ import annotations

import time
from typing import Callable, Optional

from .device_manager import DeviceState


class LocationManager:
    def __init__(self, state: DeviceState, protocol, clock: Callable[[], float] = time.monotonic) -> None:
        self.state, self.protocol, self.clock = state, protocol, clock
        self._armed: Optional[float] = None  # when a fix was first seen (start of the first-beacon delay)
        self._last: Optional[float] = None   # time of the last scheduled beacon
        self.sent = 0
        self.skipped_no_fix = 0
        protocol.on_location = self._on_location

    def poll(self) -> None:
        if not self.state.gps_valid:
            self._armed = None  # re-arm (with the short first delay) when a fix returns
            return
        now = self.clock()
        if self._armed is None:
            self._armed = now
        # due time is derived from the last send, so a changed interval applies immediately
        due = (self._last + self.state.beacon_interval_s) if self._last is not None else (self._armed + self.state.first_beacon_delay_s)
        if now >= due:
            self._last = now
            self.send_now()

    def shift(self, dt: float) -> None:
        """Simulation paused: push the schedule back so no beacon is 'owed' on resume."""
        if self._armed is not None:
            self._armed += dt
        if self._last is not None:
            self._last += dt

    def send_now(self) -> bool:
        f = self.state.gps.fix
        if not f.valid or f.utc is None:
            self.skipped_no_fix += 1
            self.state.log("Beacon not sent: no valid GPS fix", "WARN")
            return False
        if self.protocol.send_location(f.lat, f.lon, int(f.utc.timestamp()), f.satellites) is None:  # type: ignore[arg-type]
            return False
        self.sent += 1
        return True

    def _on_location(self, src: int, lat: float, lon: float, utc: int, sats: int, mid: int, rssi: float, snr: float) -> None:
        st = self.state
        if src != st.peer_address:
            st.log(f"Ignoring LOCATION from unknown address {src}", "WARN")
            return
        p = st.peer
        if p.pos_utc is not None and utc < p.pos_utc:
            st.log(f"Ignoring out-of-date position from peer (older than the one we have)", "WARN")
            return
        first = p.lat is None
        p.lat, p.lon, p.pos_utc, p.sats = lat, lon, utc, sats
        p.last_seen, p.rssi, p.snr = time.time(), rssi, snr
        st.peer_track.append((lat, lon))
        st.save_peer()
        if st.location_logger is not None:
            st.location_logger.log_peer(p.node_id, utc, lat, lon, sats, rssi, snr, mid)
        st.link_monitoring = True  # beacons now exist, so silence really means a lost link
        if first:
            st.log(f"First position from {p.name or p.node_id}: {lat:.5f}, {lon:.5f}")
