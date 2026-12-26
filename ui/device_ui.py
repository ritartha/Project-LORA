"""Root UI of one handheld: status bar, bottom navigation, screen switching, pointer routing."""
from __future__ import annotations

import pygame

from . import theme as T
from .components.widgets import battery, card, icon, signal_bars, text
from .screens.chat import ChatScreen
from .screens.home import HomeScreen
from .screens.map import MapScreen
from .screens.settings import SettingsScreen

NAV = (("home", "Home"), ("map", "Map"), ("chat", "Chat"), ("settings", "Settings"))


class DeviceUI:
    def __init__(self, state, events, tiles=None) -> None:
        self.tiles = tiles  # offline map provider (mapengine) or None
        self.state = state
        self.events = events
        self.screens = {"home": HomeScreen(self), "map": MapScreen(self),
                        "chat": ChatScreen(self), "settings": SettingsScreen(self)}
        self.current = "home"
        self._cap: str | None = None
        self._nav_press = -1
        self._t = 0.0
        self._bg = T.make_gradient()

    @property
    def screen(self):
        return self.screens[self.current]

    def navigate(self, name: str) -> None:
        if name == self.current or name not in self.screens:
            return
        self.screen.on_leave()
        self.current = name
        self.state.chat_visible = name == "chat"
        if name == "chat":
            self.state.mark_chat_read()
        self.screen.on_enter()

    def update(self, dt: float) -> None:
        self._t += dt
        self.screen.update(dt)

    # ---- drawing -------------------------------------------------------
    def draw(self, surf: pygame.Surface) -> None:
        surf.blit(self._bg, (0, 0))
        surf.set_clip(T.CONTENT)
        self.screen.draw(surf)
        surf.set_clip(None)
        self._status_bar(surf)
        self._nav(surf)

    def _status_bar(self, surf) -> None:
        s = self.state
        r = text(surf, s.name, (10, 11), 11, T.HIGHLIGHT, True, "midleft", maxw=90)
        r = text(surf, s.node_id, (r.right + 6, 11), 9, T.TEXT2, False, "midleft")
        icon(surf, "lock", (r.right + 11, 11), 10, T.ACCENT if s.crypto.ok else T.ERROR)  # red = nothing can be sent or accepted
        r = pygame.Rect(r.right + 11, 0, 8, 22)
        act = s.activity()
        if act:
            text(surf, act, (r.right + 4, 11), 9, T.WARN if act == "TX" else T.ACCENT, True, "midleft")
        x = T.W - 8
        col = T.ERROR if s.battery_pct < 10 else T.WARN if s.battery_low else T.TEXT
        r = text(surf, f"{s.battery_pct:.0f}%", (x, 11), 10, col, False, "midright")
        b = pygame.Rect(r.left - 3 - 18, 6, 18, 10)
        battery(surf, b, s.battery_pct, col, s.charging)
        x = b.left - 10
        gcol = T.ACCENT if s.gps_valid else T.ERROR
        r = text(surf, str(s.satellites) if s.gps_valid else "--", (x, 11), 10, gcol, False, "midright")
        icon(surf, "gps", (r.left - 8, 11), 11, gcol)
        bx = r.left - 8 - 6 - 18
        signal_bars(surf, bx, 6, s.signal_level(), T.ACCENT if s.radio_connected else T.ERROR)
        if s.wifi_enabled:
            icon(surf, "wifi", (bx - 12, 10), 11, T.ACCENT if s.wifi_connected else T.TEXT2)

    def _nav(self, surf) -> None:
        bar = pygame.Rect(8, T.NAV_Y + 2, T.W - 16, T.NAV_H - 6)
        card(surf, bar, T.CARD, 14, None)
        cw = bar.w // 4
        for i, (key, label) in enumerate(NAV):
            active = key == self.current
            cx = bar.x + i * cw + cw // 2
            if active:
                card(surf, pygame.Rect(cx - 27, bar.y + 3, 54, bar.h - 6), T.NAV_ACTIVE, 12, None)
            icon(surf, key, (cx, bar.y + 13), 15, T.ACCENT if active else T.HIGHLIGHT)
            text(surf, label, (cx, bar.y + 27), 9, T.HIGHLIGHT if active else T.TEXT2, False, "center")
            if key == "chat" and self.state.unread > 0:
                pygame.draw.circle(surf, T.ERROR, (cx + 13, bar.y + 7), 7)
                n = str(self.state.unread) if self.state.unread < 10 else "9+"
                text(surf, n, (cx + 13, bar.y + 7), 9, T.INK, True, "center")

    @staticmethod
    def _nav_index(x: float) -> int:
        return int((x - 8) // ((T.W - 16) // 4))

    # ---- pointer / keyboard -------------------------------------------
    def pointer_down(self, pos) -> None:
        if pos[1] >= T.NAV_Y:
            self._cap, self._nav_press = "nav", self._nav_index(pos[0])
        elif pos[1] >= T.STATUS_H:
            self._cap = "screen"
            self.screen.on_down(pos)
        else:
            self._cap = None

    def pointer_move(self, pos) -> None:
        if self._cap == "screen":
            self.screen.on_move(pos)

    def pointer_up(self, pos) -> None:
        if self._cap == "nav":
            idx = self._nav_index(pos[0])
            if idx == self._nav_press and pos[1] >= T.NAV_Y and 0 <= idx < len(NAV):
                self.navigate(NAV[idx][0])
        elif self._cap == "screen":
            self.screen.on_up(pos)
        self._cap = None

    def wheel(self, pos, dy: int) -> None:
        self.screen.on_wheel(pos, dy)

    def key_input(self, event) -> bool:
        return self.screen.key_input(event)
