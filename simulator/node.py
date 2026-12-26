"""One virtual handheld: independent state, storage folder, UI and 320x240 display."""
from __future__ import annotations

import io
import json
import os
import shutil
import time
from pathlib import Path

import pygame

from core.device_manager import DeviceState
from core.event_manager import EventManager
from communication.keystore import KeysetError, find_keyset_path, load_keyset
from core.message_manager import build_messenger
from gps.gps_simulator import SimulatedGps, load_routes
from gps.nmea_parser import FileNmeaReader, NmeaGps, SerialNmeaReader
from mapengine.tile_provider import open_provider
from storage.chat_storage import ChatStorage
from storage.database import DatabaseError
from storage.filesystem import LocalFileSystem
from storage.location_logger import LocationLogger
from core.notifier import DRY_RUN, DiscordNotifier, default_post, load_webhook, make_dry_run_post
from ui import theme as T
from ui.components.widgets import text
from ui.device_ui import DeviceUI
from ui.display import Display

DEMO_TEXTS = ("On my way to the ridge.", "Copy that. Holding position.", "Signal weak near the river.",
              "Battery getting low, heading back.", "Can you see me on the map?")


def decode_tile(data: bytes) -> pygame.Surface:
    """PNG/JPEG bytes -> display-format surface. Raises (and is reported) for corrupt or wrongly sized tiles."""
    surf = pygame.image.load(io.BytesIO(data))
    if surf.get_size() != (256, 256):
        raise ValueError(f"tile is {surf.get_width()}x{surf.get_height()}, expected 256x256")
    try:
        return surf.convert()
    except pygame.error:  # no display yet (headless tests)
        return surf


class VirtualNode:
    def __init__(self, key: str, root: Path, events: EventManager, tag: str, link=None) -> None:
        self.key, self.tag, self.events, self.link = key, tag, events, link
        self.template = root / "config" / f"{key}.json"
        self.data_dir = root / "data" / key
        self.config_path = self.data_dir / "config.json"
        self.display = Display()
        self._demo_i = 0
        self._gps_reader = None
        self.routes: dict = {}
        self.tiles = None
        self.restart()

    # ---- lifecycle -----------------------------------------------------
    def _load_state(self) -> DeviceState:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.routes = load_routes(self.template.parent / "routes.json")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.routes = {}
            self.events.log(self.tag, f"Could not load routes.json: {exc}", "ERROR")
        if not self.config_path.exists():
            shutil.copyfile(self.template, self.config_path)
        try:
            cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
            return DeviceState(cfg, self.config_path, self.events, self.tag, routes=self.routes)
        except (OSError, ValueError, KeyError) as exc:
            self.events.log(self.tag, f"Bad config ({exc}); restoring defaults", "ERROR")
            shutil.copyfile(self.template, self.config_path)
            cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
            return DeviceState(cfg, self.config_path, self.events, self.tag, routes=self.routes)

    def _attach_notifier(self) -> None:
        st = self.state
        url = load_webhook(self.data_dir, self.key[-1])
        post = default_post
        if os.environ.get("LORA_DISCORD_DRYRUN") == "1":
            url, post = url or DRY_RUN, make_dry_run_post(st.log)
        st.notifier = DiscordNotifier(url, st.discord_categories, lambda: st.discord_enabled, lambda: st.wifi_connected,
                                      lambda: f"{st.name} ({st.node_id})", post, st.log)
        st.notifier.start()
        if st.discord_enabled and not url:
            st.log("Discord alerts are on but no webhook is configured (see README: Wi-Fi & Discord)", "WARN")

    def _attach_gps(self) -> None:
        """Optionally replace the simulated receiver by a real NMEA serial port or a recorded NMEA log."""
        if self._gps_reader is not None:
            self._gps_reader.stop()
            self._gps_reader = None
        g = self.state._cfg.get("gps", {})
        src = g.get("source", "simulated")
        if src == "nmea_serial" and g.get("port"):
            gps = NmeaGps(str(g["port"]))
            self._gps_reader = SerialNmeaReader(gps, str(g["port"]), int(g.get("baud", 9600)))
        elif src == "nmea_file" and g.get("file"):
            gps = NmeaGps(Path(str(g["file"])).name)
            self._gps_reader = FileNmeaReader(gps, self.template.parent.parent / str(g["file"]), float(g.get("delay_s", 0.2)))
        else:
            if src != "simulated":
                self.state.log(f"GPS source {src!r} needs a port/file setting; using the simulator", "ERROR")
            return
        self._gps_reader.start()
        self.state.set_gps_source(gps)
        self.state.log(f"GPS source: {gps.describe()}")

    def gps_command(self, cmd: dict) -> None:
        g, c = self.state.gps, cmd.get("cmd")
        if not isinstance(g, SimulatedGps):
            self.state.log(f"{c}: GPS controls only apply to the simulated receiver", "WARN")
            return
        if c == "set_gps_mode":
            if cmd["mode"] == "route":
                route = g.route or next(iter(self.routes.values()), None)
                if route is None:
                    raise ValueError("no routes available")
                g.set_route(route, start_at_first=g.route is None)
            else:
                g.set_mode(cmd["mode"], cmd.get("course"))
        elif c == "set_gps_speed":
            g.speed_kmh = float(cmd["value"])
        elif c == "set_position":
            g.set_position(float(cmd["lat"]), float(cmd["lon"]))
        elif c == "set_route":
            g.set_route(self.routes[cmd["name"]])
        elif c == "toggle_gps_signal":
            g.set_signal_lost(not g.signal_lost)
        self.state.log(f"GPS: {g.describe()} \u00b7 {g.speed_kmh:.0f} km/h" + (" \u00b7 SIGNAL LOST" if g.signal_lost else ""))

    def beacon_now(self) -> None:
        if self.state.messenger and self.state.messenger.location:
            self.state.messenger.location.send_now()

    def _attach_storage(self) -> None:
        """Chat history (SQLite) and GPS log (CSV) in this node's own data folder. Failure never stops the node."""
        st, cfg = self.state, self.state._cfg.get("storage", {})
        try:
            chat = ChatStorage(self.data_dir / "chat.db", st.log, max_messages=int(cfg.get("max_messages", 2000)))
            logger = LocationLogger(LocalFileSystem(self.data_dir), st.node_id, own_interval_s=float(cfg.get("gps_log_interval_s", 10)),
                                    flush_interval_s=float(cfg.get("flush_interval_s", 30)), enabled=lambda: st.location_logging, log=st.log)
            st.attach_storage(chat, logger)
        except (DatabaseError, OSError) as exc:
            st.storage = st.location_logger = None
            st.log(f"Storage unavailable ({exc}); running from RAM only - nothing will be saved", "ERROR")

    def _close_storage(self) -> None:
        st = getattr(self, "state", None)
        if st is None:
            return
        if st.location_logger is not None:
            st.location_logger.close()  # write out buffered GPS rows
        if st.storage is not None:
            st.storage.close()

    def _attach_messenger(self) -> None:
        keyset, err = None, ""
        path = find_keyset_path(self.template.parent.parent, self.data_dir)
        if path is not None:
            try:
                keyset = load_keyset(path)
            except KeysetError as exc:
                err = str(exc)
        build_messenger(self.state, self.link, self.data_dir, keyset=keyset, keyset_error=err)

    def restart(self) -> None:
        old = getattr(self, "state", None)
        if old is not None and old.notifier is not None:
            old.notifier.stop()
        self._close_storage()
        self.state = self._load_state()
        self._attach_gps()
        self._attach_notifier()
        self._attach_storage()
        self._attach_messenger()
        if self.tiles is None:  # the offline map is opened once per window, not on every restart
            root = self.template.parent.parent
            paths = self.state._cfg.get("map", {}).get("paths") or ["maps/desktop/odisha.mbtiles", "maps/desktop/demo.mbtiles"]
            self.tiles = open_provider([root / p for p in paths], decode_tile, lambda m, l="INFO": self.events.log(self.tag, m, l))
        self.ui = DeviceUI(self.state, self.events, self.tiles)
        self.boot_until = time.monotonic() + 0.8
        self.events.log(self.tag, f"Node {self.state.node_id} ({self.state.name}) booted")
        self.state.emit("boot", f"{self.state.name} ({self.state.node_id}) started", "boot")

    def reset(self) -> None:
        """Factory reset: restore the config template, then restart."""
        shutil.copyfile(self.template, self.config_path)
        self.events.log(self.tag, "Factory reset", "WARN")
        self.restart()

    def update(self, dt: float) -> None:
        self.state.tick(dt)
        self.ui.update(dt)
        if self.state.messenger:
            self.state.messenger.poll()

    def close(self) -> None:
        if self.tiles is not None:
            self.tiles.close()
        if self._gps_reader is not None:
            self._gps_reader.stop()
        if self.state.notifier is not None:
            self.state.notifier.stop()
        self._close_storage()

    def clear_chat(self) -> None:
        self.state.clear_chat()

    def freeze(self, dt: float) -> None:
        """Called instead of update() while the simulation is paused."""
        self.ui.update(dt)
        if self.state.messenger:
            self.state.messenger.freeze(dt)

    def handle_radio(self, cmd: dict) -> None:
        if self.state.messenger:
            self.state.messenger.handle_radio_event(cmd)

    def force_timeout(self) -> None:
        if self.state.messenger:
            self.state.messenger.force_timeout()

    def render(self) -> pygame.Surface:
        surf = self.display.surface
        if time.monotonic() < self.boot_until:
            surf.fill(T.CARD)
            text(surf, self.state.name, (T.W // 2, T.H // 2 - 8), 20, T.HIGHLIGHT, True, "center")
            text(surf, "starting\u2026", (T.W // 2, T.H // 2 + 16), 10, T.TEXT2, False, "center")
            return surf
        self.ui.draw(surf)
        return self.display.present(self.state.brightness)

    # ---- pointer / keyboard passthrough --------------------------------
    def pointer_down(self, pos) -> None: self.ui.pointer_down(pos)
    def pointer_move(self, pos) -> None: self.ui.pointer_move(pos)
    def pointer_up(self, pos) -> None: self.ui.pointer_up(pos)
    def wheel(self, pos, dy: int) -> None: self.ui.wheel(pos, dy)
    def key_input(self, event) -> bool: return self.ui.key_input(event)

    # ---- developer controls -------------------------------------------
    def toggle_radio(self) -> None:
        self.state.radio_connected = not self.state.radio_connected
        self.state.log(f"Radio {'connected' if self.state.radio_connected else 'DISCONNECTED'}")

    def toggle_gps(self) -> None:
        self.state.gps_enabled = not self.state.gps_enabled
        self.state.log(f"GPS {'enabled' if self.state.gps_enabled else 'DISABLED (no fix)'}")

    def toggle_charging(self) -> None:
        self.state.charging = not self.state.charging
        self.state.log(f"Charging {'on' if self.state.charging else 'off'}")

    def toggle_wifi_range(self) -> None:
        self.state.wifi_in_range = not self.state.wifi_in_range
        self.state.log(f"Wi-Fi network {'IN RANGE' if self.state.wifi_in_range else 'OUT OF RANGE'}")

    def discord_test(self) -> None:
        n = self.state.notifier
        self.state.log("Discord test: " + (n.send_test() if n else "notifier unavailable"))

    def demo_incoming(self) -> None:
        sender = self.state.peer.name or self.state.peer.node_id
        self.state.log("DEMO: injected an incoming message (not a radio packet)", "WARN")
        self.state.add_incoming(DEMO_TEXTS[self._demo_i % len(DEMO_TEXTS)], sender)
        self._demo_i += 1
