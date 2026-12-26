"""Settings: reference-style rows (toggle, checkbox, sliders). Locked rows have no controls."""
from __future__ import annotations

import math
import time

import pygame

from core.device_manager import BEACON_INTERVALS, GPS_INTERVALS, MAX_NAME, VERSION
from .. import theme as T
from ..components.keyboard import OnScreenKeyboard
from ..components.widgets import card, checkbox, chip, icon, input_field, slider, slider_index, text, toggle
from .base import Screen

ROW_H, SLIDER_H, GAP = 26, 40, 3


class SettingsScreen(Screen):
    def __init__(self, ui) -> None:
        super().__init__(ui)
        self.scroll = 0.0
        self.editing = False
        self.edit_text = ""
        self.kb = OnScreenKeyboard("Done")
        self._hits: list[tuple[pygame.Rect, object]] = []
        self._sliders: list[tuple[pygame.Rect, int, object]] = []
        self._active = None
        self._press = (0, 0)
        self._last = (0, 0)
        self._drag = False
        self._kbd = False
        self._armed_at = -10.0

    def on_leave(self) -> None:
        self.editing = False
        self._active = None

    # ---- rows ----------------------------------------------------------
    def _rows(self) -> list[dict]:
        s = self.state
        rd = s.radio

        def set_interval(i: int) -> None:
            if s.gps_interval_s != GPS_INTERVALS[i]:
                s.set_setting("gps_interval_s", GPS_INTERVALS[i])

        def set_brightness(i: int) -> None:
            if s.brightness != 10 * (i + 1):
                s.set_setting("brightness", 10 * (i + 1))

        def set_beacon(i: int) -> None:
            if s.beacon_interval_s != BEACON_INTERVALS[i]:
                s.set_setting("beacon_interval_s", BEACON_INTERVALS[i])

        bi = BEACON_INTERVALS.index(s.beacon_interval_s) if s.beacon_interval_s in BEACON_INTERVALS else 2
        gi = GPS_INTERVALS.index(s.gps_interval_s) if s.gps_interval_s in GPS_INTERVALS else 3
        return [
            dict(label="Node name", kind="text", value=s.name, tap=self._begin_edit),
            dict(label="Node ID", kind="locked", value=s.node_id),
            dict(label="GPS update interval", kind="slider", value=f"{s.gps_interval_s} s", idx=gi,
                 n=len(GPS_INTERVALS), set=set_interval),
            dict(label="GPS source", kind="info", value=s.gps_description()),
            dict(label="Location beacon", kind="slider", value=f"every {s.beacon_interval_s} s", idx=bi,
                 n=len(BEACON_INTERVALS), set=set_beacon),
            dict(label="Brightness", kind="slider", value=f"{s.brightness}%",
                 idx=max(0, min(9, round(s.brightness / 10) - 1)), n=10, set=set_brightness),
            dict(label="Sound notification", kind="toggle", on=s.sound, tap=lambda: s.set_setting("sound", not s.sound)),
            dict(label="Location logging", kind="check", on=s.location_logging,
                 tap=lambda: s.set_setting("location_logging", not s.location_logging)),
            dict(label="Wi-Fi", kind="toggle", on=s.wifi_enabled, tap=lambda: s.set_setting("wifi_enabled", not s.wifi_enabled)),
            dict(label="Wi-Fi status", kind="info", value=s.wifi_status()),
            dict(label="Discord alerts", kind="toggle", on=s.discord_enabled,
                 tap=lambda: s.set_setting("discord_enabled", not s.discord_enabled)),
            dict(label="Discord status", kind="info", value=s.discord_status()),
            dict(label="Encryption", kind="info", value=s.crypto.short(), bad=not s.crypto.ok),
            dict(label="Radio region", kind="locked", value=f"{rd['region']} \u00b7 {rd['freq_mhz']:.1f} MHz"),
            dict(label="Radio params", kind="locked", value=f"SF{rd['sf']} \u00b7 {rd['bw_khz']} kHz \u00b7 CR 4/{rd['cr']}"),
            dict(label="Map", kind="info", value=self.ui.tiles.summary() if self.ui.tiles else "no offline map"),
            dict(label="Storage", kind="info", value=s.storage_summary()),
            dict(label="Clear chat history", kind="action", value="Tap again to confirm" if time.monotonic() - self._armed_at < 3 else "Tap to clear", tap=self._clear_tap),
            dict(label="Software", kind="info", value=VERSION),
        ]

    def _clear_tap(self) -> None:
        now = time.monotonic()
        if now - self._armed_at < 3:  # second tap within 3 s confirms
            self._armed_at = -10.0
            self.state.clear_chat()
        else:
            self._armed_at = now

    def _begin_edit(self) -> None:
        self.editing = True
        self.edit_text = self.state.name
        self.kb.reset()

    # ---- drawing -------------------------------------------------------
    def draw(self, surf) -> None:
        if self.editing:
            self._draw_edit(surf)
            return
        rows = self._rows()
        heights = [SLIDER_H if r["kind"] == "slider" else ROW_H for r in rows]
        total = sum(h + GAP for h in heights) + 8
        self.scroll = max(0.0, min(max(0.0, total - T.CONTENT.h), self.scroll))
        self._hits, self._sliders = [], []
        y = T.CONTENT.y + 4 - self.scroll
        for row, h in zip(rows, heights):
            r = pygame.Rect(8, round(y), 296, h)
            y += h + GAP
            if r.bottom < T.CONTENT.top or r.top > T.CONTENT.bottom:
                continue
            card(surf, r, T.CARD, 10, None)
            kind = row["kind"]
            if kind == "slider":
                text(surf, row["label"], (r.x + 10, r.y + 6), 10, T.TEXT)
                text(surf, row["value"], (r.right - 10, r.y + 6), 10, T.ACCENT, True, "topright")
                tr = pygame.Rect(r.x + 10, r.bottom - 18, r.w - 20, 12)
                slider(surf, tr, row["idx"], row["n"])
                self._sliders.append((tr.inflate(0, 16), row["n"], row["set"]))
                continue
            text(surf, row["label"], (r.x + 10, r.centery), 11, T.TEXT, False, "midleft")
            if kind == "toggle":
                toggle(surf, pygame.Rect(r.right - 40, r.centery - 7, 30, 14), row["on"])
                self._hits.append((r, row["tap"]))
            elif kind == "check":
                checkbox(surf, pygame.Rect(r.right - 26, r.centery - 8, 16, 16), row["on"])
                self._hits.append((r, row["tap"]))
            else:
                right = r.right - 10
                if kind == "locked":
                    icon(surf, "lock", (r.right - 16, r.centery), 10, T.TEXT2)
                    right -= 14
                col = T.ERROR if row.get("bad") else (T.ACCENT if kind == "text" else (T.ERROR if kind == "action" else T.TEXT2))
                text(surf, row["value"], (right, r.centery), 10, col, False, "midright", maxw=160)
                if kind in ("text", "action"):
                    self._hits.append((r, row["tap"]))
        if total > T.CONTENT.h:
            th = max(16, T.CONTENT.h * T.CONTENT.h / total)
            ty = T.CONTENT.y + (T.CONTENT.h - th) * (self.scroll / (total - T.CONTENT.h))
            pygame.draw.rect(surf, T.ACCENT, (T.W - 4, round(ty), 2, round(th)), border_radius=1)

    def _draw_edit(self, surf) -> None:
        text(surf, "Node name", (12, 28), 12, T.HIGHLIGHT, True)
        text(surf, f"max {MAX_NAME} characters", (12, 44), 9, T.TEXT2)
        chip(surf, pygame.Rect(T.W - 70, 26, 60, 20), "Cancel", size=9)
        f = pygame.Rect(8, 62, T.W - 16, 30)
        input_field(surf, f, True)
        text(surf, self.edit_text, (f.x + 14, f.centery), 12, T.TEXT, False, "midleft")
        cx = f.x + 15 + T.font(12).size(self.edit_text)[0]
        if int(self.ui._t * 2) % 2 == 0:
            pygame.draw.line(surf, T.ACCENT, (cx, f.y + 7), (cx, f.bottom - 8))
        self.kb.set_rect(pygame.Rect(4, 106, T.W - 8, 90))
        self.kb.draw(surf)

    # ---- input ---------------------------------------------------------
    def _apply_slider(self, pos) -> None:
        rect, n, setter = self._active
        setter(slider_index(rect, pos[0], n))

    def on_down(self, pos) -> None:
        self._press = self._last = pos
        self._drag = False
        self._active = None
        if self.editing:
            self._kbd = bool(self.kb.rect and self.kb.rect.collidepoint(pos))
            if self._kbd:
                self.kb.on_down(pos)
            return
        for item in self._sliders:
            if item[0].collidepoint(pos):
                self._active = item
                self._apply_slider(pos)
                return

    def on_move(self, pos) -> None:
        if self._active:
            self._apply_slider(pos)
            return
        if self._kbd or self.editing:
            return
        if not self._drag and math.dist(pos, self._press) > 4:
            self._drag = True
        if self._drag:
            self.scroll -= pos[1] - self._last[1]
            self._last = pos

    def on_up(self, pos) -> None:
        if self._active:
            self._active = None
            return
        if self.editing:
            if self._kbd:
                act = self.kb.on_up(pos)
                self._kbd = False
                if act and act[0] == "char" and len(self.edit_text) < MAX_NAME:
                    self.edit_text += act[1]
                elif act and act[0] == "backspace":
                    self.edit_text = self.edit_text[:-1]
                elif act and act[0] == "enter":
                    if self.state.set_setting("name", self.edit_text):
                        self.editing = False
            elif pygame.Rect(T.W - 70, 26, 60, 20).collidepoint(pos):
                self.editing = False
            return
        if self._drag:
            return
        for rect, cb in reversed(self._hits):
            if rect.collidepoint(pos):
                cb()
                return

    def on_wheel(self, pos, dy: int) -> None:
        self.scroll -= dy * 24

    def key_input(self, event) -> bool:
        if not self.editing:
            return False
        if event.key == pygame.K_BACKSPACE:
            self.edit_text = self.edit_text[:-1]
        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            if self.state.set_setting("name", self.edit_text):
                self.editing = False
        elif event.key == pygame.K_ESCAPE:
            self.editing = False
        elif event.unicode and event.unicode.isprintable() and len(self.edit_text) < MAX_NAME:
            self.edit_text += event.unicode
        else:
            return False
        return True
