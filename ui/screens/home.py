"""Home: peer card, device-status card, last message and shortcuts (reference card styling)."""
from __future__ import annotations

import pygame

from core.geo import compass_point, format_distance
from .. import theme as T
from ..components.widgets import age_text, badge, card, icon, tag, text, wrap_text
from .base import Screen

TAG_KIND = {"Online": "sage", "Lost": "warn", "Never seen": "dark", "Radio off": "err"}


class HomeScreen(Screen):
    def __init__(self, ui) -> None:
        super().__init__(ui)
        self._hits: list[tuple[pygame.Rect, str]] = []

    def draw(self, surf) -> None:
        s = self.state
        self._hits = []
        status = s.peer_status()

        # --- peer card ---
        r = pygame.Rect(8, 26, 304, 48)
        card(surf, r, border=None)
        self._hits.append((r, "map"))
        av = pygame.Rect(14, 32, 36, 36)
        card(surf, av, T.CARD2, 10, None)
        icon(surf, "map", av.center, 18, T.ACCENT)
        text(surf, s.peer.name or s.peer.node_id, (58, 31), 12, T.TEXT, True, maxw=120)
        if s.peer_position_known():
            pos = f"{s.peer.lat:.4f}, {s.peer.lon:.4f}"
            if status != "Online":
                pos += " (last)"
        else:
            pos = "No position received"
        text(surf, pos, (58, 46), 9, T.TEXT2, maxw=150)
        tag(surf, (58, 57), status, TAG_KIND.get(status, "dark"))
        d, b = s.distance_m(), s.bearing()
        text(surf, format_distance(d) if d is not None else "--", (304, 40), 15, T.HIGHLIGHT, True, "midright")
        text(surf, f"{b:.0f}\u00b0 {compass_point(b)}" if b is not None else "no bearing", (304, 58), 9, T.TEXT2, False, "midright")

        # --- device status card ---
        r = pygame.Rect(8, 78, 304, 64)
        card(surf, r, border=None)
        text(surf, "Device status", (16, 82), 9, T.TEXT2)
        if s.gps_valid:
            gps = (f"Fix \u00b7 {s.satellites} sats", T.TEXT2)
        else:
            gps = ("No fix", T.ERROR)
        bcol = T.ERROR if s.battery_pct < 10 else T.WARN if s.battery_low else T.TEXT2
        batt = ("Charging" if s.charging else f"{s.battery_pct:.0f}% \u00b7 {s.voltage:.1f}V", bcol)
        if not s.radio_connected:
            sig = ("Offline", T.ERROR)
        elif s.peer.rssi is not None and status == "Online":
            sig = (f"{s.peer.rssi:.0f} dBm", T.TEXT2)
        else:
            sig = ("-- dBm", T.TEXT2)
        seen = (age_text(s.peer_age_s()) if s.peer.last_seen is not None else "never", T.TEXT2)
        cols = (("gps", "GPS", gps), ("battery", "Battery", batt), ("signal", "Signal", sig), ("clock", "Peer seen", seen))
        for i, (ic, label, (val, col)) in enumerate(cols):
            cx = 8 + 38 + 76 * i
            if i:
                pygame.draw.line(surf, (0x3A, 0x40, 0x3B), (8 + 76 * i, 96), (8 + 76 * i, 134))
            badge(surf, (cx, 106), 11, ic)
            text(surf, label, (cx, 125), 9, T.TEXT, True, "center", maxw=72)
            text(surf, val, (cx, 136), 9, col, False, "center", maxw=72)

        # --- last message (tap to open chat) ---
        r = pygame.Rect(8, 146, 304, 46)
        card(surf, r, border=None)
        self._hits.append((r, "chat"))
        last = next((m for m in reversed(s.messages) if m.direction == "in"), None)
        if last:
            text(surf, f"{last.sender} \u00b7 {last.ts.strftime('%H:%M')}", (16, 150), 9, T.ACCENT)
            lines = wrap_text(last.text, T.font(10), 284)
            if len(lines) > 2:
                lines = [lines[0], lines[1] + "\u2026"]
            for i, line in enumerate(lines):
                text(surf, line, (16, 163 + i * 12), 10, T.TEXT, maxw=284)
        else:
            text(surf, "Last message", (16, 150), 9, T.ACCENT)
            text(surf, "No messages received", (16, 163), 10, T.TEXT2)

    def on_up(self, pos) -> None:
        for rect, target in reversed(self._hits):
            if rect.collidepoint(pos):
                self.ui.navigate(target)
                return
