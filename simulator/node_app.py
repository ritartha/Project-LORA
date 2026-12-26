"""One handheld in its own native pygame window (320x240 at scale 1), linked to the web controller."""
from __future__ import annotations

import http.client
import json
import logging
import os
import queue
import threading
import time
import urllib.request
from pathlib import Path
from typing import Optional

import pygame

from core.event_manager import EventManager
from gps.gps_simulator import SimulatedGps
from ui import theme as T
from .node import VirtualNode

log = logging.getLogger("sim.node")
SCREENS = ("home", "map", "chat", "settings")


class HubLink:
    """Background thread: ships status + log lines to the hub, receives commands. Node works without it."""

    def __init__(self, url: str, key: str, events: EventManager) -> None:
        self.url, self.key = url.rstrip("/"), key
        self.status: dict = {}
        self.paused = False
        self.connected = False
        self.commands: queue.SimpleQueue = queue.SimpleQueue()
        self._out: queue.SimpleQueue = queue.SimpleQueue()
        self._tx: queue.SimpleQueue = queue.SimpleQueue()
        self._wake = threading.Event()
        events.subscribe(lambda e: self._out.put({"ts": e.ts, "src": e.source, "lvl": e.level, "msg": e.message}))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="hub-link", daemon=True)
        self._thread.start()

    def send_tx(self, seq: int, frame: bytes) -> None:
        """Hand a frame to the shared radio channel (via the hub)."""
        self._tx.put({"seq": seq, "data": frame.hex()})
        self._wake.set()

    def _run(self) -> None:
        pending: list[dict] = []
        pending_tx: list[dict] = []
        while not self._stop.is_set():
            while True:
                try:
                    pending.append(self._out.get_nowait())
                except queue.Empty:
                    break
            pending = pending[-300:]
            while True:
                try:
                    pending_tx.append(self._tx.get_nowait())
                except queue.Empty:
                    break
            body = json.dumps({"status": self.status, "log": pending, "tx": pending_tx}).encode()
            req = urllib.request.Request(f"{self.url}/hub/report/{self.key}", body, {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=1.5) as r:
                    data = json.loads(r.read())
                pending, pending_tx = [], []
                self.paused = bool(data.get("paused"))
                for c in data.get("commands", []):
                    self.commands.put(c)
                self.connected = True
            except (OSError, ValueError, http.client.HTTPException):
                self.connected = False
            self._wake.wait(0.15)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()


def build_status(node: VirtualNode) -> dict:
    s = node.state
    g = s.gps
    sim = isinstance(g, SimulatedGps)
    truth = g.true_position if sim else ((s.lat, s.lon) if s.gps_valid else (None, None))
    return dict(name=s.name, id=s.node_id, battery=s.battery_pct, voltage=s.voltage, charging=s.charging,
                radio=s.radio_connected, gps=s.gps_enabled, sats=s.satellites, lat=s.lat, lon=s.lon,
                screen=node.ui.current, peer_status=s.peer_status(), unread=s.unread, msgs=len(s.messages),
                brightness=s.brightness, gps_interval=s.gps_interval_s,
                wifi=s.wifi_status(), wifi_range=s.wifi_in_range, discord=s.discord_status(),
                address=s.address, activity=s.activity(), proto=dict(node.state.messenger.protocol.stats) if s.messenger else {},
                pending=len(s.messenger.protocol.pending) if s.messenger else 0,
                map=(node.tiles.summary() + (" \u00b7 DEMO GRID" if node.tiles.demo else "") + f" \u00b7 {node.tiles.stats['loaded']} loaded") if node.tiles and node.tiles.available else "no offline map",
                crypto=s.crypto.text(), crypto_ok=s.crypto.ok, auth_fail=(s.messenger.protocol.stats.get('rx_auth_fail', 0) if s.messenger else 0),
                replays=(s.messenger.protocol.stats.get('rx_replay', 0) if s.messenger else 0),
                storage=s.storage_summary(), log_rows=s.location_logger.rows_written if s.location_logger else 0,
                log_buffered=s.location_logger.rows_buffered if s.location_logger else 0, log_error=s.location_logger.last_error if s.location_logger else "",
                gps_source="simulated" if sim else "nmea", gps_mode=g.mode if sim else None, gps_speed=g.speed_kmh if sim else None,
                route=(g.route.name if (sim and g.route) else None), routes=sorted(node.routes), signal_lost=bool(sim and g.signal_lost),
                true_lat=truth[0], true_lon=truth[1], course=s.course_deg, fix_speed=s.speed_kmh,
                beacons_sent=s.messenger.location.sent if (s.messenger and s.messenger.location) else 0,
                peer_lat=s.peer.lat, peer_lon=s.peer.lon, peer_pos_age=(None if s.peer.pos_utc is None else max(0, int(time.time() - s.peer.pos_utc))))


def apply_command(node: VirtualNode, cmd: dict) -> None:
    c = cmd.get("cmd")
    try:
        if c == "toggle_radio":
            node.toggle_radio()
        elif c == "toggle_gps":
            node.toggle_gps()
        elif c == "toggle_charging":
            node.toggle_charging()
        elif c in ("rx", "tx_start", "tx_done"):
            node.handle_radio(cmd)
        elif c in ("set_gps_mode", "set_gps_speed", "set_position", "set_route", "toggle_gps_signal"):
            node.gps_command(cmd)
        elif c == "beacon_now":
            node.beacon_now()
        elif c == "clear_chat":
            node.clear_chat()
        elif c == "force_timeout":
            node.force_timeout()
        elif c == "toggle_wifi_range":
            node.toggle_wifi_range()
        elif c == "discord_test":
            node.discord_test()
        elif c == "demo_incoming":
            node.demo_incoming()
        elif c == "demo_status":
            node.state.demo_cycle_status()
        elif c == "restart":
            node.restart()
        elif c == "reset":
            node.reset()
        elif c == "set_battery":
            node.state.battery_pct = max(0.0, min(100.0, float(cmd["value"])))
        elif c == "set_screen" and cmd.get("screen") in SCREENS:
            node.ui.navigate(cmd["screen"])
        elif c == "demo_peer":
            node.state.demo_set_peer(str(cmd["name"]), float(cmd["lat"]), float(cmd["lon"]))
        elif c == "demo_clear":
            node.state.demo_clear_peer()
        else:
            node.state.log(f"Unknown command {cmd!r}", "ERROR")
    except (KeyError, ValueError, TypeError) as exc:
        node.state.log(f"Bad command {cmd!r}: {exc}", "ERROR")


def run_node(root: Path, key: str, hub_url: Optional[str], scale: float = 1.0, max_frames: Optional[int] = None) -> int:
    w, h = round(T.W * scale), round(T.H * scale)
    os.environ["SDL_VIDEO_WINDOW_POS"] = f"{60 + (0 if key == 'a' else w + 40)},120"
    pygame.init()
    events = EventManager()
    link = HubLink(hub_url, key, events) if hub_url else None
    node = VirtualNode(f"node_{key}", root, events, key.upper(), link)
    screen = pygame.display.set_mode((w, h))
    clock = pygame.time.Clock()
    dragging, frames, status_t, cap_t = False, 0, 0.0, 0.0
    paused = False

    def local(pos) -> tuple[float, float]:
        return pos[0] / scale, pos[1] / scale

    running = True
    while running:
        dt = min(clock.tick(60) / 1000.0, 0.1)
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                running = False
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                dragging = True
                node.pointer_down(local(ev.pos))
            elif ev.type == pygame.MOUSEMOTION and dragging:
                node.pointer_move(local(ev.pos))
            elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1 and dragging:
                dragging = False
                node.pointer_up(local(ev.pos))
            elif ev.type == pygame.MOUSEWHEEL:
                node.wheel(local(pygame.mouse.get_pos()), ev.y)
            elif ev.type == pygame.KEYDOWN:
                node.key_input(ev)
        if link:
            paused = link.paused
            while True:
                try:
                    apply_command(node, link.commands.get_nowait())
                except queue.Empty:
                    break
        node.freeze(dt) if paused else node.update(dt)

        frame = node.render()
        if scale == 1.0:
            screen.blit(frame, (0, 0))
        else:
            screen.blit(pygame.transform.smoothscale(frame, (w, h)), (0, 0))
        pygame.display.flip()

        now = time.monotonic()
        if link and now - status_t > 0.25:
            link.status, status_t = build_status(node), now
        if now - cap_t > 1.0:
            pygame.display.set_caption(f"Node {key.upper()} \u00b7 {node.state.name} \u00b7 {node.state.node_id}")
            cap_t = now
        frames += 1
        if max_frames is not None and frames >= max_frames:
            running = False
    node.close()
    if link:
        link.stop()
    pygame.quit()
    return 0
