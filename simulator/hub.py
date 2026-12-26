"""Controller hub: web control page + command relay for the node windows. Pure standard library.

Each node window is its own process. Nodes POST their status and log lines to /hub/report/<key> about
twice a second; the reply carries queued commands. This is also the place where the shared virtual
radio channel will live in Phase 2.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from communication.packet import PacketError, PacketType, parse
from core.geo import haversine_m
from .hub_pages import CONTROL
from .radio_channel import ChannelParams, RadioChannel

log = logging.getLogger("sim.hub")
ONLINE_S = 2.5
SCREENS = ("home", "map", "chat", "settings")
NODE_CMDS = {"toggle_radio", "toggle_gps", "toggle_charging", "demo_incoming", "demo_status",
             "restart", "reset", "set_battery", "set_screen", "toggle_wifi_range", "discord_test", "force_timeout", "set_gps_mode", "set_gps_speed", "set_position",
             "set_route", "toggle_gps_signal", "beacon_now", "clear_chat"}
GPS_MODES = ("stationary", "route", "heading")
KEYS = ("a", "b")
PARAMS = {"loss_pct": (0, 100), "extra_delay_ms": (0, 5000), "signal_quality": (0, 100)}
INJECTIONS = ("drop", "duplicate", "corrupt")


class Hub:
    def __init__(self, root: Path, python: str = sys.executable, scale: float = 1.0, clock=time.monotonic, seed=None) -> None:
        self.root, self.python, self.scale, self.clock = Path(root), python, scale, clock
        self.channel = RadioChannel(ChannelParams(), KEYS, clock, seed)
        self.packets: deque[dict] = deque(maxlen=400)
        self._by_tx: dict[int, dict] = {}
        self._by_msg: dict[tuple, list[dict]] = {}
        self._rev = 0
        self._pkt_id = 0
        self._stop_ticker = threading.Event()
        self.distance_known = False
        self.url = ""
        self.lock = threading.RLock()
        self.paused = False
        self.log: deque[dict] = deque(maxlen=600)
        self.nodes: dict[str, dict[str, Any]] = {k: {"status": {}, "seen": -1e9, "cmds": [], "proc": None} for k in KEYS}

    # ---- logging -------------------------------------------------------
    def _log(self, src: str, lvl: str, msg: str, ts: float | None = None) -> None:
        t = time.strftime("%H:%M:%S", time.localtime(ts if ts is not None else time.time()))
        self.log.append({"t": t, "src": src, "lvl": lvl, "msg": msg})

    # ---- node side -----------------------------------------------------
    def online(self, key: str) -> bool:
        return self.clock() - self.nodes[key]["seen"] < ONLINE_S

    def report(self, key: str, payload: dict) -> dict:
        """Called by a node: store its status and log lines, return queued commands."""
        with self.lock:
            n = self.nodes[key]
            was_online = self.online(key)
            n["status"] = payload.get("status") or {}
            n["seen"] = self.clock()
            for e in payload.get("log") or []:
                self._log(str(e.get("src", key.upper())), str(e.get("lvl", "INFO")), str(e.get("msg", "")), e.get("ts"))
            if not was_online:
                self._log("HUB", "INFO", f"Node {key.upper()} connected")
            for t in payload.get("tx") or []:
                self._submit(key, t)
            self._advance_locked()
            cmds, n["cmds"] = n["cmds"], []
            return {"commands": cmds, "paused": self.paused}

    # ---- shared radio channel -------------------------------------------
    def _addr_label(self, addr: int) -> str:
        for k in KEYS:
            if self.nodes[k]["status"].get("address") == addr:
                return k.upper()
        return "ALL" if addr == 0xFFFF else f"0x{addr:04X}"

    def _key_for_address(self, addr: int):
        for k in KEYS:
            if self.nodes[k]["status"].get("address") == addr:
                return k
        return None

    def _bump(self, rec: dict) -> None:
        self._rev += 1
        rec["rev"] = self._rev

    def _submit(self, key: str, t: dict) -> None:
        try:
            data = bytes.fromhex(str(t["data"]))
            seq = int(t["seq"])
            if not 0 < len(data) <= 255:
                raise ValueError("bad frame size")
        except (KeyError, ValueError, TypeError) as exc:
            self._log("HUB", "ERROR", f"Rejected tx from {key.upper()}: {exc}")
            return
        self._pkt_id += 1
        rec = {"id": self._pkt_id, "t": time.strftime("%H:%M:%S", time.localtime()) + f".{int(time.time() * 1000) % 1000:03d}",
               "src": key.upper(), "dst": "?", "type": "?", "msg_id": None, "size": len(data), "enc": "?", "airtime_ms": None,
               "retx": 0, "rssi": None, "snr": None, "ack": "", "result": "queued", "hex": data.hex(), "note": ""}
        try:
            pk = parse(data)
            rec.update(dst=self._addr_label(pk.dst), dst_addr=pk.dst, type=PacketType(pk.ptype).name, msg_id=pk.message_id,
                       enc="AES-256-GCM" if pk.version == 2 else f"v{pk.version}")
            mk = (key, pk.ptype, pk.message_id)
            prev = self._by_msg.setdefault(mk, [])
            rec["retx"] = len(prev)
            prev.append(rec)
            if pk.ptype == PacketType.TEXT:
                rec["ack"] = "pending"
            rec["note"] = "payload encrypted"  # the channel only ever sees ciphertext, like any eavesdropper
        except PacketError as exc:
            rec["note"] = f"unparseable: {exc}"
        tx = self.channel.submit(key, data, seq, self.clock())
        rec["tx_id"] = tx.tx_id
        self._by_tx[tx.tx_id] = rec
        self.packets.append(rec)
        self._bump(rec)
        if len(self._by_tx) > 600:
            self._by_tx.pop(next(iter(self._by_tx)))
        if len(self._by_msg) > 600:
            self._by_msg.pop(next(iter(self._by_msg)))

    def _push(self, key: str, cmd: dict) -> None:
        q = self.nodes[key]["cmds"]
        q.append(cmd)
        del q[:-500]

    def advance(self) -> None:
        with self.lock:
            self._advance_locked()

    def _update_distance(self) -> None:
        """Radio physics: node separation comes from their true (simulated) positions, not from GPS readings."""
        pos = []
        for k in KEYS:
            st = self.nodes[k]["status"]
            if self.online(k) and st.get("true_lat") is not None and st.get("true_lon") is not None:
                pos.append((st["true_lat"], st["true_lon"]))
        self.distance_known = len(pos) == 2
        if self.distance_known:
            self.channel.params.distance_m = max(1.0, haversine_m(*pos[0], *pos[1]))

    def _advance_locked(self) -> None:
        self._update_distance()
        for ev in self.channel.advance():
            rec = self._by_tx.get(ev.get("tx_id"))
            kind = ev["kind"]
            if kind == "tx_start":
                self._push(ev["src"], {"cmd": "tx_start", "tx_seq": ev["seq"]})
                if rec:
                    rec["result"], rec["airtime_ms"] = "on air", round(ev["airtime"] * 1000, 1)
                    self._bump(rec)
            elif kind == "tx_done":
                self._push(ev["src"], {"cmd": "tx_done", "tx_seq": ev["seq"]})
                if rec and rec["result"] == "on air":
                    rec["result"] = "transmitted"
                    self._bump(rec)
            elif kind == "drop" and rec:
                rec["result"] = f"lost \u2192 {ev['dst'].upper()}: {ev['reason']}"
                self._bump(rec)
            elif kind == "rx":
                dst = ev["dst"]
                if not self.online(dst):
                    if rec:
                        rec["result"] = f"lost: node {dst.upper()} window not open"
                        self._bump(rec)
                    continue
                self._push(dst, {"cmd": "rx", "data": ev["data"].hex(), "rssi": ev["rssi"], "snr": ev["snr"]})
                if rec:
                    if str(rec["dst"]).startswith("0x"):
                        rec["dst"] = dst.upper()  # the address could not be resolved when the packet was first seen
                    extra = " (corrupted)" if ev["corrupted"] else ""
                    if ev["dup"]:
                        rec["note"] = (rec["note"] + " " if rec["note"] else "") + "duplicate copy injected"
                    else:
                        rec["result"] = f"delivered \u2192 {dst.upper()}{extra}"
                        rec["rssi"], rec["snr"] = ev["rssi"], ev["snr"]
                    if rec["type"] == "ACK" and not ev["dup"] and not ev["corrupted"]:
                        # The payload is encrypted, so the channel can only infer what an ACK refers to:
                        # the oldest delivered, still unconfirmed TEXT sent by the ACK's recipient.
                        for t in self.packets:
                            if t["type"] == "TEXT" and t["src"].lower() == dst and t["ack"] == "pending" and t["result"].startswith("delivered"):
                                t["ack"] = "ACK seen (inferred)"
                                self._bump(t)
                                break
                    self._bump(rec)

    def merged_log(self, key: str) -> bytes:
        """All GPS-log CSV files of a node as one CSV (single header), oldest day first."""
        from storage.location_logger import COLUMNS
        folder = self.root / "data" / f"node_{key}" / "logs"
        files = sorted(folder.glob("*.csv")) if folder.is_dir() else []
        if not files:
            raise FileNotFoundError(f"no GPS log yet for node {key.upper()}")
        header, out = ",".join(COLUMNS), []
        for f in files:
            lines = f.read_text(encoding="utf-8").split("\n")
            if lines and lines[-1] != "":
                lines.pop()  # a half-written last line (the node may be flushing right now)
            if not lines or lines[0].strip() != header:
                with self.lock:
                    self._log("HUB", "ERROR", f"Skipping {f.name}: unexpected CSV header")
                continue
            body = [ln for ln in lines[1:] if ln]
            out += body
            if len(out) > 2_000_000:
                break
        return ("\n".join([header] + out) + "\n").encode("utf-8")

    def packets_since(self, rev: int) -> dict:
        with self.lock:
            return {"rev": self._rev, "packets": [p for p in self.packets if p["rev"] > rev]}

    def start_ticker(self) -> None:
        def loop() -> None:
            while not self._stop_ticker.is_set():
                self.advance()
                time.sleep(0.02)
        threading.Thread(target=loop, name="channel", daemon=True).start()

    # ---- controller side -----------------------------------------------
    def _queue(self, key: str, cmd: dict) -> None:
        if not self.online(key):
            raise ValueError(f"node {key.upper()} is offline (use Launch window)")
        q = self.nodes[key]["cmds"]
        if len(q) >= 50:
            raise ValueError(f"node {key.upper()} command queue is full")
        q.append(cmd)

    def action(self, d: dict) -> None:
        a, k = d.get("action"), d.get("node")
        with self.lock:
            if a == "pause":
                self.paused = not self.paused
                self._log("HUB", "INFO", "Simulation paused" if self.paused else "Simulation resumed")
            elif a == "reset_all":
                for key in KEYS:
                    if self.online(key):
                        self._queue(key, {"cmd": "reset"})
            elif a == "demo_share":
                st = {key: self.nodes[key]["status"] for key in KEYS}
                if not all(self.online(key) and st[key].get("gps") for key in KEYS):
                    raise ValueError("both nodes must be open and have a GPS fix")
                for me, other in (("a", "b"), ("b", "a")):
                    o = st[other]
                    self._queue(me, {"cmd": "demo_peer", "name": o["name"], "lat": o["lat"], "lon": o["lon"]})
            elif a == "demo_clear":
                for key in KEYS:
                    if self.online(key):
                        self._queue(key, {"cmd": "demo_clear"})
            elif a == "set_param":
                name = d.get("param")
                if name not in PARAMS:
                    raise ValueError(f"unknown channel parameter {name!r}")
                lo, hi = PARAMS[name]
                v = float(d.get("value"))
                if not lo <= v <= hi:
                    raise ValueError(f"{name} must be between {lo} and {hi}")
                setattr(self.channel.params, name, v)
                self._log("HUB", "INFO", f"Channel {name} = {v:g}")
            elif a == "inject":
                if d.get("kind") not in INJECTIONS:
                    raise ValueError(f"unknown injection {d.get('kind')!r}")
                self.channel.inject_next(d["kind"])
                self._log("HUB", "WARN", f"Fault injection armed: {d['kind']} next transmission")
            elif a == "replay":
                rec = next((r for r in self.packets if r["id"] == d.get("packet_id")), None)
                if rec is None:
                    raise ValueError(f"no captured packet #{d.get('packet_id')}")
                dst = self._key_for_address(rec.get("dst_addr")) or str(rec["dst"]).lower()
                if dst not in KEYS or not self.online(dst):
                    raise ValueError(f"cannot replay: destination {rec['dst']} is not an open node")
                self._push(dst, {"cmd": "rx", "data": rec["hex"], "rssi": -70.0, "snr": 8.0})
                self._log("HUB", "WARN", f"ATTACKER SIMULATION: replayed captured packet #{rec['id']} ({rec['type']}) to {rec['dst']}")
            elif a == "launch":
                self.launch(self._key(k))
            elif a in NODE_CMDS:
                key = self._key(k)
                cmd: dict[str, Any] = {"cmd": a}
                if a == "set_battery":
                    cmd["value"] = max(0.0, min(100.0, float(d.get("value"))))
                elif a == "set_gps_mode":
                    if d.get("mode") not in GPS_MODES:
                        raise ValueError(f"unknown GPS mode {d.get('mode')!r}")
                    cmd["mode"] = d["mode"]
                    if d.get("course") is not None:
                        cmd["course"] = float(d["course"]) % 360.0
                elif a == "set_gps_speed":
                    cmd["value"] = float(d.get("value"))
                    if not 0 <= cmd["value"] <= 200:
                        raise ValueError("speed must be 0-200 km/h")
                elif a == "set_position":
                    cmd["lat"], cmd["lon"] = float(d.get("lat")), float(d.get("lon"))
                    if not (-90 <= cmd["lat"] <= 90 and -180 <= cmd["lon"] <= 180):
                        raise ValueError("coordinate out of range")
                elif a == "set_route":
                    known = self.nodes[key]["status"].get("routes")
                    if not isinstance(d.get("name"), str) or (known is not None and d["name"] not in known):
                        raise ValueError(f"unknown route {d.get('name')!r}")
                    cmd["name"] = d["name"]
                elif a == "set_screen":
                    if d.get("screen") not in SCREENS:
                        raise ValueError(f"unknown screen {d.get('screen')!r}")
                    cmd["screen"] = d["screen"]
                self._queue(key, cmd)
            else:
                raise ValueError(f"unknown action {a!r}")

    @staticmethod
    def _key(k: Any) -> str:
        if k not in KEYS:
            raise ValueError(f"unknown node {k!r}")
        return k

    def launch(self, key: str) -> None:
        n = self.nodes[key]
        if self.online(key) or (n["proc"] is not None and n["proc"].poll() is None):
            raise ValueError(f"node {key.upper()} is already running")
        cmd = [self.python, str(self.root / "main.py"), "--node", key, "--hub", self.url, "--scale", str(self.scale)]
        n["proc"] = subprocess.Popen(cmd, cwd=str(self.root))
        self._log("HUB", "INFO", f"Launching Node {key.upper()} window (pid {n['proc'].pid})")

    def snapshot(self) -> dict:
        with self.lock:
            p = self.channel.params
            return {"paused": self.paused, "log": list(self.log)[-200:],
                    "channel": {"loss_pct": p.loss_pct, "extra_delay_ms": p.extra_delay_ms, "signal_quality": p.signal_quality,
                                "sf": p.sf, "bw_khz": p.bw_khz, "cr": p.cr, "distance_m": p.distance_m,
                                "distance_known": self.distance_known, **self.channel.status(self.clock())},
                    "nodes": {k: {"online": self.online(k), "status": self.nodes[k]["status"]} for k in KEYS}}

    def shutdown(self) -> None:
        for n in self.nodes.values():
            p = n["proc"]
            if p is not None and p.poll() is None:
                p.terminate()


def make_handler(hub: Hub):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args) -> None:
            log.debug(fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if path == "/":
                self._send(200, CONTROL.encode(), "text/html; charset=utf-8")
            elif path == "/api/state":
                self._json(hub.snapshot())
            elif path in ("/api/logs/a.csv", "/api/logs/b.csv"):
                try:
                    body = hub.merged_log(path[-5])
                except (FileNotFoundError, OSError) as exc:
                    return self._send(404, str(exc).encode(), "text/plain")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="node_{path[-5]}_gps_log.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/packets":
                try:
                    since = int(self.path.split("since=")[1].split("&")[0]) if "since=" in self.path else 0
                except ValueError:
                    since = 0
                self._json(hub.packets_since(since))
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            try:
                n = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(n) or b"{}")
                if self.path.startswith("/hub/report/") and self.path.rsplit("/", 1)[-1] in KEYS:
                    return self._json(hub.report(self.path.rsplit("/", 1)[-1], data))
                if self.path == "/api/action":
                    hub.action(data)
                    return self._json({"ok": True})
                self._json({"error": "not found"}, 404)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                with hub.lock:
                    hub._log("HUB", "ERROR", f"Rejected request: {exc}")
                self._json({"error": str(exc)}, 400)

    return Handler


def serve(root: Path, port: int = 8765, open_browser: bool = True, spawn: bool = True, scale: float = 1.0, seed=None) -> int:
    hub = Hub(root, scale=scale, seed=seed)
    hub.start_ticker()
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(hub))
    except OSError as exc:
        print(f"Cannot listen on 127.0.0.1:{port}: {exc}. Try --port 8800")
        return 1
    httpd.daemon_threads = True
    hub.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    print(f"Controller: {hub.url}/   (Ctrl+C to stop)")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        if spawn:
            for k in KEYS:
                hub.launch(k)
        if open_browser:
            import webbrowser
            webbrowser.open(hub.url + "/")
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        hub._stop_ticker.set()
        hub.shutdown()
        httpd.shutdown()
        httpd.server_close()
    return 0
