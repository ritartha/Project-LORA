"""Per-node application state: identity, settings, GPS/battery/radio status, peer, chat.

No pygame and no radio code here. Phase 1 has no transport, so outgoing messages stay
"queued" - they are never reported as delivered unless a developer demo button says so.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from communication.packet import MAX_TEXT_BYTES, MAX_TEXT_CHARS
from .event_manager import EventManager
from .notifier import DEFAULT_CATEGORIES
from gps.gps_interface import NO_FIX, GpsFix, GpsSource
from gps.gps_simulator import Route, SimulatedGps
from .geo import bearing_deg, haversine_m

VERSION = "0.6.0 (Phase 6)"
MAX_TEXT = MAX_TEXT_CHARS
MAX_NAME = 16
GPS_INTERVALS = (1, 2, 5, 10, 30, 60)
BEACON_INTERVALS = (15, 30, 60, 120, 300)
TRACK_POINTS = 300


@dataclass
class ChatMessage:
    msg_id: int
    direction: str  # "out" | "in"
    sender: str
    text: str
    ts: datetime
    status: str  # out: queued/sending/delivered/failed   in: received
    retries: int = 0
    rssi: Optional[float] = None
    snr: Optional[float] = None


@dataclass
class PeerInfo:
    node_id: str
    name: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    last_seen: Optional[float] = None  # time.time() of the last valid packet of any kind
    pos_utc: Optional[int] = None  # UTC epoch seconds of the last accepted position
    sats: Optional[int] = None
    rssi: Optional[float] = None
    snr: Optional[float] = None


@dataclass
class CryptoStatus:
    ok: bool = False
    key_id: str = ""
    dev: bool = False
    cipher: str = ""
    problem: str = "no messenger attached"

    def short(self) -> str:
        return ("AES-GCM \u00b7 " + self.key_id + (" \u00b7 DEV" if self.dev else "")) if self.ok else "OFF \u00b7 " + self.problem

    def text(self) -> str:
        if not self.ok:
            return "OFF - " + self.problem
        return f"{self.cipher} \u00b7 key {self.key_id}" + (" \u00b7 DEV KEY" if self.dev else "")


class DeviceState:
    def __init__(self, cfg: dict[str, Any], config_path: Optional[Path], events: EventManager, tag: str = "?",
                 routes: Optional[dict[str, Route]] = None, utc_clock: Optional[Callable[[], datetime]] = None) -> None:
        self.config_path = Path(config_path) if config_path else None
        self.events = events
        self.tag = tag
        self._cfg = dict(cfg)

        # identity: node_id is read-only after initialisation (no setter exists)
        self.node_id: str = str(cfg["node_id"])
        self.name: str = str(cfg["name"])[:MAX_NAME]
        digits = "".join(ch for ch in self.node_id if ch.isdigit())
        self.address: int = int(cfg.get("address", int(digits) if digits else 1))
        self.peer_address: int = int(cfg.get("peer_address", 2 if self.address == 1 else 1))
        self.protocol_cfg: dict[str, Any] = dict(cfg.get("protocol", {}))

        # persisted settings
        self.gps_interval_s: int = int(cfg.get("gps_interval_s", 10))
        self.brightness: int = int(cfg.get("brightness", 100))
        self.sound: bool = bool(cfg.get("sound", True))
        self.location_logging: bool = bool(cfg.get("location_logging", True))

        # radio configuration (display only - never user-editable)
        self.radio: dict[str, Any] = dict(cfg["radio"])

        # GPS: simulated receiver by default (a node can swap in an NMEA source via set_gps_source)
        g = cfg["gps"]
        self.lat: float = float(g["start_lat"])  # last known good position (map centre when there is no fix)
        self.lon: float = float(g["start_lon"])
        route = (routes or {}).get(g.get("route", "")) if g.get("mode") == "route" else None
        mode = "route" if route else ("heading" if g.get("mode") == "heading" else "stationary")
        self._gps_note = "" if (route or g.get("mode") != "route") else f"route {g.get('route')!r} not found; stationary"
        self.gps: GpsSource = SimulatedGps(
            self.lat, self.lon, altitude_m=float(g.get("altitude_m", 0.0)), satellites=int(g.get("satellites", 8)),
            hdop=float(g.get("hdop", 1.2)), speed_kmh=float(g.get("speed_kmh", 0.0)), mode=mode, route=route,
            course_deg=float(g.get("course_deg", 90.0)), interval_s=float(self.gps_interval_s), ttff_s=float(g.get("ttff_s", 2.0)),
            reacquire_s=float(g.get("reacquire_s", 1.0)), noise_m=float(g.get("noise_m", 1.0)), seed=g.get("seed"), utc_clock=utc_clock)
        self.track: deque[tuple[float, float]] = deque(maxlen=TRACK_POINTS)
        self.peer_track: deque[tuple[float, float]] = deque(maxlen=TRACK_POINTS)
        loc = cfg.get("location", {})
        self.beacon_interval_s: int = int(loc.get("beacon_interval_s", 60))
        self.first_beacon_delay_s: float = float(loc.get("first_beacon_delay_s", 5))
        self._sync_gps()
        if self._gps_note:
            self.log(self._gps_note, "WARN")

        # battery
        b = cfg["battery"]
        self.battery_pct: float = float(b["start_pct"])
        self.drain_per_min: float = float(b.get("drain_pct_per_min", 0.3))
        self.tx_extra_drain_per_min: float = float(b.get("tx_extra_drain_pct_per_min", 3.0))
        self.charge_per_min: float = float(b.get("charge_pct_per_min", 2.0))
        self.charging: bool = False

        # Wi-Fi / Discord (optional extras; LoRa stays the primary link)
        w, dc = cfg.get("wifi", {}), cfg.get("discord", {})
        self.wifi_enabled: bool = bool(w.get("enabled", True))
        self.wifi_ssid: str = str(w.get("ssid", "SimNet"))
        self.wifi_in_range: bool = bool(w.get("in_range", True))  # simulated environment, not persisted
        self.discord_enabled: bool = bool(dc.get("enabled", False))
        self.discord_categories: dict[str, bool] = {**DEFAULT_CATEGORIES, **dc.get("categories", {})}
        self.notifier = None  # DiscordNotifier, attached by the node
        self._alerted: set[str] = set()
        self._last_peer_status = "Never seen"

        # radio link state
        self.radio_connected: bool = True
        self.peer = PeerInfo(node_id=str(cfg.get("peer_id", "?")), name=cfg.get("peer_name"))
        self.crypto = CryptoStatus()
        self.messenger = None  # MessageManager, attached by the node (None = standalone UI, messages stay queued)
        self.rx_until = 0.0
        self.link_monitoring = False  # peer-lost alerts need location beacons (Phase 3); idle silence is not a lost link

        # chat
        self.messages: list[ChatMessage] = []
        self.unread: int = 0
        self.chat_visible: bool = False
        self._next_id: int = 1
        self.storage = None          # storage.ChatStorage (attach_storage)
        self.location_logger = None  # storage.LocationLogger
        self.history_limit = int(cfg.get("storage", {}).get("history_messages", 200))

    # ---- logging -------------------------------------------------------
    def log(self, message: str, level: str = "INFO") -> None:
        self.events.log(self.tag, message, level)

    # ---- derived status ------------------------------------------------
    @property
    def gps_enabled(self) -> bool:
        return self.gps.enabled

    @gps_enabled.setter
    def gps_enabled(self, on: bool) -> None:
        self.gps.enabled = bool(on)

    @property
    def fix(self) -> GpsFix:
        return self.gps.fix

    @property
    def gps_valid(self) -> bool:
        return self.gps.fix.valid

    @property
    def satellites(self) -> int:
        return self.gps.fix.satellites

    @property
    def hdop(self) -> Optional[float]:
        return self.gps.fix.hdop

    @property
    def altitude_m(self) -> Optional[float]:
        return self.gps.fix.altitude_m

    @property
    def speed_kmh(self) -> float:
        return self.gps.fix.speed_kmh

    @property
    def course_deg(self) -> Optional[float]:
        return self.gps.fix.course_deg

    @property
    def peer_timeout_s(self) -> float:
        return 2.5 * self.beacon_interval_s  # lost after 2.5 missed beacons

    def gps_description(self) -> str:
        return self.gps.describe()

    def set_gps_source(self, source: GpsSource) -> None:
        self.gps = source
        self.gps_enabled = True
        self._sync_gps()

    def _sync_gps(self) -> None:
        """Copy the receiver's fix into last-known position and the breadcrumb track."""
        f = self.gps.fix
        if not f.valid:
            return
        self.lat, self.lon = f.lat, f.lon  # type: ignore[assignment]
        if not self.track or haversine_m(self.track[-1][0], self.track[-1][1], f.lat, f.lon) >= 5.0:  # type: ignore[arg-type]
            self.track.append((f.lat, f.lon))  # type: ignore[arg-type]

    @property
    def voltage(self) -> float:
        v = 3.30 + 0.90 * max(0.0, min(100.0, self.battery_pct)) / 100.0
        return v + (0.10 if self.charging else 0.0)

    @property
    def wifi_connected(self) -> bool:
        return self.wifi_enabled and self.wifi_in_range

    def wifi_status(self) -> str:
        if not self.wifi_enabled:
            return "Off"
        return f"{self.wifi_ssid} \u00b7 connected" if self.wifi_in_range else "Searching\u2026"

    def discord_status(self) -> str:
        return self.notifier.status_text() if self.notifier is not None else "unavailable"

    def emit(self, category: str, text: str, key=None, cooldown_s: float = 0.0, force: bool = False) -> bool:
        """Offer an important event to the Discord notifier (it applies opt-in, category and rate rules)."""
        return self.notifier.enqueue(category, text, key, cooldown_s, force) if self.notifier is not None else False

    @property
    def battery_low(self) -> bool:
        return self.battery_pct < 20.0

    @property
    def radio_tx_active(self) -> bool:
        return bool(self.messenger and self.messenger.radio.busy)

    def activity(self) -> Optional[str]:
        if self.radio_tx_active:
            return "TX"
        return "RX" if time.monotonic() < self.rx_until else None

    def peer_age_s(self) -> Optional[float]:
        return None if self.peer.last_seen is None else max(0.0, time.time() - self.peer.last_seen)

    def peer_status(self) -> str:
        if not self.radio_connected:
            return "Radio off"
        age = self.peer_age_s()
        if age is None:
            return "Never seen"
        return "Online" if age <= self.peer_timeout_s else "Lost"

    def peer_position_known(self) -> bool:
        return self.peer.lat is not None and self.peer.lon is not None

    def distance_m(self) -> Optional[float]:
        if not (self.gps_valid and self.peer_position_known()):
            return None
        return haversine_m(self.lat, self.lon, self.peer.lat, self.peer.lon)  # type: ignore[arg-type]

    def bearing(self) -> Optional[float]:
        if not (self.gps_valid and self.peer_position_known()):
            return None
        return bearing_deg(self.lat, self.lon, self.peer.lat, self.peer.lon)  # type: ignore[arg-type]

    def signal_level(self) -> int:
        """0..4 bars from the last peer RSSI; 0 if radio is off or the peer is not online."""
        if self.peer_status() != "Online" or self.peer.rssi is None:
            return 0
        r = self.peer.rssi
        return 4 if r > -80 else 3 if r > -95 else 2 if r > -108 else 1 if r > -118 else 0

    # ---- chat ----------------------------------------------------------
    # ---- persistence -----------------------------------------------------
    def attach_storage(self, storage, location_logger=None) -> None:
        """Load saved chat history, unread count and the last known peer; from now on changes are written through."""
        self.storage, self.location_logger = storage, location_logger
        rows = storage.load_recent(self.history_limit)
        self.messages = [ChatMessage(r["msg_id"], r["direction"], r["sender"], r["text"], datetime.fromtimestamp(r["ts"]), r["status"],
                                     r["retries"], r["rssi"], r["snr"]) for r in rows]
        self.unread = storage.unread_count()
        saved = storage.load_peer(self.peer_address)
        if saved:
            p = self.peer
            p.name = p.name or saved["name"]
            p.lat, p.lon, p.pos_utc, p.sats = saved["lat"], saved["lon"], saved["pos_utc"], saved["sats"]
            p.last_seen, p.rssi, p.snr = saved["last_seen"], saved["rssi"], saved["snr"]
        self._last_peer_status = self.peer_status()  # a restored peer must not look like a fresh "peer is online" event
        self.log(f"Storage: restored {len(self.messages)} message(s), {self.unread} unread" + (", last peer position" if saved and saved["lat"] is not None else ""))

    def save_peer(self) -> None:
        if self.storage is not None:
            p = self.peer
            self.storage.save_peer(self.peer_address, p.name, p.lat, p.lon, p.pos_utc, p.sats, p.last_seen, p.rssi, p.snr)

    def set_message_status(self, msg: ChatMessage, status: str, retries: Optional[int] = None) -> None:
        msg.status = status
        if retries is not None:
            msg.retries = retries
        if self.storage is not None and msg.direction == "out":
            self.storage.set_status(msg.msg_id, status, msg.retries)

    def renumber_message(self, msg: ChatMessage, new_id: int, frame: Optional[bytes]) -> None:
        """A failed message is re-sent as a new packet (its old id fell out of the receiver's replay window)."""
        old, msg.msg_id, msg.status, msg.retries = msg.msg_id, new_id, "sending", 0
        if self.storage is not None:
            self.storage.renumber_out(old, new_id, frame)

    def mark_chat_read(self) -> None:
        self.unread = 0
        if self.storage is not None:
            self.storage.mark_all_read()

    def clear_chat(self) -> None:
        self.messages.clear()
        self.unread = 0
        if self.storage is not None:
            self.storage.clear_messages()
        self.log("Chat history cleared", "WARN")

    def storage_summary(self) -> str:
        if self.storage is None:
            return "RAM only"
        n = self.location_logger
        logs = f" \u00b7 {len(n.files())} log file(s) {n.usage_bytes() / 1024:.0f} KB" if n is not None else ""
        return f"chat {self.storage.size_bytes() / 1024:.0f} KB \u00b7 {self.storage.count()} msgs" + logs

    def add_outgoing(self, text: str, msg_id: Optional[int] = None, status: str = "queued", frame: Optional[bytes] = None) -> Optional[ChatMessage]:
        text = text.strip()
        if not text:
            return None
        if len(text) > MAX_TEXT:
            raise ValueError(f"message longer than {MAX_TEXT} characters")
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ValueError(f"message too long for one LoRa frame (max {MAX_TEXT_BYTES} bytes)")
        if msg_id is None:
            msg_id, self._next_id = self._next_id, self._next_id + 1
        m = ChatMessage(msg_id, "out", self.name, text, datetime.now(), status)
        self.messages.append(m)
        if self.storage is not None:
            self.storage.add("out", msg_id, self.peer_address, self.name, text, m.ts.timestamp(), status, frame=frame)
        if status == "queued":
            self.log(f"TX queued #{m.msg_id}: {text!r} (no transport attached)", "WARN")
        return m

    def add_incoming(self, text: str, sender: str, msg_id: Optional[int] = None, rssi: Optional[float] = None, snr: Optional[float] = None) -> ChatMessage:
        if msg_id is None:
            msg_id, self._next_id = self._next_id, self._next_id + 1
        m = ChatMessage(msg_id, "in", sender, text[:MAX_TEXT], datetime.now(), "received", 0, rssi, snr)
        self.messages.append(m)
        if self.storage is not None:
            self.storage.add("in", msg_id, self.peer_address, sender, m.text, m.ts.timestamp(), "received", rssi=rssi, snr=snr, read=self.chat_visible)
        if not self.chat_visible:
            self.unread += 1
        self.log(f"RX from {sender}: {m.text!r}")
        self.emit("message", f"{sender}: {m.text}")
        return m

    def send_text(self, text: str) -> Optional[ChatMessage]:
        """Send through the messenger (LoRa) if attached; otherwise the message just stays queued."""
        if self.messenger is None:
            return self.add_outgoing(text)
        return self.messenger.send_text(text)

    def retry(self, msg: ChatMessage) -> None:
        if msg.direction != "out" or msg.status != "failed":
            return
        if self.messenger is not None:
            self.messenger.retry(msg)
        else:
            self.set_message_status(msg, "queued")
            self.log(f"Retry requested for #{msg.msg_id} (no transport attached)", "WARN")

    # ---- settings ------------------------------------------------------
    def set_setting(self, key: str, value: Any) -> bool:
        if key == "name":
            value = str(value).strip()[:MAX_NAME]
            if not value:
                return False
            self.name = value
        elif key == "gps_interval_s":
            if value not in GPS_INTERVALS:
                return False
            self.gps_interval_s = int(value)
            if isinstance(self.gps, SimulatedGps):
                self.gps.interval_s = float(value)
        elif key == "brightness":
            self.brightness = max(10, min(100, int(value)))
        elif key == "sound":
            self.sound = bool(value)
        elif key == "location_logging":
            self.location_logging = bool(value)
        elif key == "beacon_interval_s":
            if value not in BEACON_INTERVALS:
                return False
            self.beacon_interval_s = int(value)
        elif key == "wifi_enabled":
            self.wifi_enabled = bool(value)
        elif key == "discord_enabled":
            self.discord_enabled = bool(value)
        else:
            self.log(f"Rejected change of unknown/locked setting {key!r}", "ERROR")
            return False
        self.log(f"Setting {key} = {getattr(self, key)!r}")
        self.save_config()
        return True

    def save_config(self) -> None:
        if self.config_path is None:
            return
        data = dict(self._cfg)
        data.update(name=self.name, gps_interval_s=self.gps_interval_s, brightness=self.brightness,
                    sound=self.sound, location_logging=self.location_logging)
        data["location"] = dict(self._cfg.get("location", {}), beacon_interval_s=self.beacon_interval_s)
        data["wifi"] = dict(self._cfg.get("wifi", {}), enabled=self.wifi_enabled)
        data["discord"] = dict(self._cfg.get("discord", {}), enabled=self.discord_enabled, categories=self.discord_categories)
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.config_path.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, self.config_path)
        except OSError as exc:
            self.log(f"Could not save config: {exc}", "ERROR")

    # ---- simulation ----------------------------------------------------
    def tick(self, dt: float) -> None:
        self.gps.update(dt)
        self._sync_gps()
        if self.location_logger is not None:
            self.location_logger.tick(dt, self.gps.fix, "gps_sim" if isinstance(self.gps, SimulatedGps) else "gps_nmea")
        rate = self.charge_per_min if self.charging else -(self.drain_per_min + (self.tx_extra_drain_per_min if self.radio_tx_active else 0.0))
        self.battery_pct = max(0.0, min(100.0, self.battery_pct + rate * dt / 60.0))
        self._check_alerts()

    def _check_alerts(self) -> None:
        p = self.battery_pct
        if p >= 25:
            self._alerted.clear()
        if not self.charging:
            if p < 10 and "b10" not in self._alerted:
                self._alerted.update({"b10", "b20"})
                self.emit("low_battery", f"\U0001F6A8 {self.name}: battery critical ({p:.0f}%)", "b10", 300)
            elif p < 20 and "b20" not in self._alerted:
                self._alerted.add("b20")
                self.emit("low_battery", f"\U0001FAAB {self.name}: battery low ({p:.0f}%)", "b20", 300)
        st, prev = self.peer_status(), self._last_peer_status
        label = self.peer.name or self.peer.node_id
        if self.link_monitoring and prev == "Online" and st == "Lost":
            self.emit("peer", f"\u26A0\uFE0F {self.name}: lost contact with {label}", "peer_lost", 300)
        elif prev in ("Lost", "Never seen") and st == "Online":
            self.emit("peer", f"\u2705 {self.name}: {label} is online", "peer_up", 60)
        self._last_peer_status = st

    # ---- developer demo helpers (Phase 1 only, clearly labelled in the console) ----
    def demo_set_peer(self, name: str, lat: float, lon: float) -> None:
        p = self.peer
        p.name, p.lat, p.lon = name, float(lat), float(lon)
        p.last_seen, p.rssi, p.snr = time.time(), -92.0, 7.5
        self.log(f"DEMO: injected peer position from {name} (not a radio packet)", "WARN")

    def demo_share_position(self, other: "DeviceState") -> bool:
        if not other.gps_valid:
            self.log("DEMO: other node has no GPS fix, nothing to share", "WARN")
            return False
        self.demo_set_peer(other.name, other.lat, other.lon)
        return True

    def demo_clear_peer(self) -> None:
        self.peer = PeerInfo(node_id=self.peer.node_id)
        self.peer_track.clear()
        self.log("DEMO: peer info cleared", "WARN")

    def demo_cycle_status(self) -> None:
        outs = [m for m in self.messages if m.direction == "out"]
        if not outs:
            self.log("DEMO: no outgoing message to change", "WARN")
            return
        order = ["queued", "sending", "delivered", "failed"]
        m = outs[-1]
        self.set_message_status(m, order[(order.index(m.status) + 1) % len(order)])
        self.log(f"DEMO: #{m.msg_id} status forced to {m.status} (not a real ACK)", "WARN")
