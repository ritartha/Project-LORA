"""Map screen. Phase 1: real Web Mercator projection, pan/zoom, markers over a placeholder tile grid.
Offline MBTiles rendering arrives in Phase 4; missing tiles are shown as such (no online fallback)."""
from __future__ import annotations

import math

import pygame

from mapengine.tile_provider import MISSING
from core.geo import (TILE_SIZE, compass_point, format_distance, latlon_to_world_px, world_px_to_latlon,
                      world_size)
from .. import theme as T
from ..components.widgets import age_text, card, chip, icon, tag, text
from .base import Screen

MIN_Z, MAX_Z = 5, 13
AREA = T.CONTENT
RECTS = {
    "zoom_in": pygame.Rect(286, 28, 28, 26),
    "zoom_out": pygame.Rect(286, 58, 28, 26),
    "me": pygame.Rect(6, 168, 56, 24),
    "peer": pygame.Rect(66, 168, 56, 24),
    "both": pygame.Rect(126, 168, 56, 24),
}


class MapScreen(Screen):
    def __init__(self, ui) -> None:
        super().__init__(ui)
        self.zoom = max(self.minz, min(self.maxz, 9))
        self.cx, self.cy = latlon_to_world_px(self.state.lat, self.state.lon, self.zoom)
        self.follow: str | None = "me"
        self._t = 0.0
        self._press = None
        self._btn: str | None = None
        self._drag = False
        self._last = (0, 0)

    # ---- view helpers --------------------------------------------------
    @property
    def minz(self) -> int:
        return self.ui.tiles.minzoom if self.ui.tiles else MIN_Z

    @property
    def maxz(self) -> int:
        return self.ui.tiles.maxzoom if self.ui.tiles else MAX_Z

    def _clamp(self) -> None:
        n = world_size(self.zoom)
        self.cx = max(0.0, min(float(n), self.cx))
        self.cy = max(0.0, min(float(n), self.cy))

    def set_zoom(self, z: int) -> None:
        z = max(self.minz, min(self.maxz, z))
        if z == self.zoom:
            return
        lat, lon = world_px_to_latlon(self.cx, self.cy, self.zoom)
        self.zoom = z
        self.cx, self.cy = latlon_to_world_px(lat, lon, z)

    def center_on(self, lat: float, lon: float) -> None:
        self.cx, self.cy = latlon_to_world_px(lat, lon, self.zoom)

    def center_both(self, quiet: bool = False) -> None:
        s = self.state
        if not (s.gps_valid and s.peer_position_known()):
            if not quiet:
                s.log("Map: cannot centre on both (own fix or peer position missing)", "WARN")
            return
        z = self.maxz
        for z in range(self.maxz, self.minz - 1, -1):
            x1, y1 = latlon_to_world_px(s.lat, s.lon, z)
            x2, y2 = latlon_to_world_px(s.peer.lat, s.peer.lon, z)
            if abs(x1 - x2) <= T.W - 110 and abs(y1 - y2) <= AREA.h - 90:
                break
        self.zoom = z
        self.cx, self.cy = (x1 + x2) / 2, (y1 + y2) / 2

    def _to_screen(self, lat: float, lon: float) -> tuple[float, float]:
        x, y = latlon_to_world_px(lat, lon, self.zoom)
        return x - self.cx + T.W / 2, y - self.cy + AREA.centery

    def update(self, dt: float) -> None:
        s = self.state
        if self.follow == "me" and s.gps_valid:
            self.center_on(s.lat, s.lon)
        elif self.follow == "peer" and s.peer_position_known():
            self.center_on(s.peer.lat, s.peer.lon)
        elif self.follow == "both":
            self._t += dt
            if self._t >= 1.0:
                self._t = 0.0
                self.center_both(quiet=True)

    # ---- drawing -------------------------------------------------------
    def _track(self, surf, pts, color) -> None:
        if len(pts) >= 2:
            pygame.draw.lines(surf, color, False, [self._to_screen(la, lo) for la, lo in pts], 2)

    def draw(self, surf) -> None:
        s = self.state
        n = 1 << self.zoom
        left, top = self.cx - T.W / 2, self.cy - AREA.h / 2
        tx0, tx1 = math.floor(left / TILE_SIZE), math.floor((left + T.W) / TILE_SIZE)
        ty0, ty1 = math.floor(top / TILE_SIZE), math.floor((top + AREA.h) / TILE_SIZE)
        tiles = self.ui.tiles
        have_map = bool(tiles and tiles.available)
        cells = [(tx, ty) for tx in range(tx0, tx1 + 1) for ty in range(ty0, ty1 + 1) if 0 <= tx < n and 0 <= ty < n]
        if have_map:
            tiles.begin_frame([(self.zoom, tx, ty) for tx, ty in cells])
            tiles.pump(2)  # decode at most 2 finished tiles per frame; file reads happen on a background thread
        for tx, ty in cells:
            r = pygame.Rect(round(tx * TILE_SIZE - left), round(ty * TILE_SIZE - top) + AREA.y, TILE_SIZE, TILE_SIZE)
            t = tiles.get(self.zoom, tx, ty) if have_map else MISSING
            if have_map and t is not None and t is not MISSING:
                surf.blit(t, r.topleft)
                continue
            pygame.draw.rect(surf, T.MAP_MISSING, r)
            pygame.draw.rect(surf, T.MAP_GRID, r, 1)
            if t is None:
                text(surf, "loading\u2026", r.center, 9, T.TEXT2, False, "center")
            else:  # no map at all, or this tile is not in the offline map
                pygame.draw.line(surf, T.MAP_GRID, r.topleft, r.bottomright)
                pygame.draw.line(surf, T.MAP_GRID, r.topright, r.bottomleft)
                text(surf, f"{self.zoom}/{tx}/{ty}" if not have_map else "no tile", r.center, 9, T.TEXT2, False, "center")

        # breadcrumb tracks, link line + markers
        self._track(surf, s.peer_track, (0x8A, 0x7A, 0x4A))
        self._track(surf, s.track, (0x7F, 0xA0, 0x82))
        me = self._to_screen(s.lat, s.lon) if s.gps_valid else None
        pe = self._to_screen(s.peer.lat, s.peer.lon) if s.peer_position_known() else None
        if me and pe:
            pygame.draw.line(surf, T.ACCENT, me, pe, 1)
        online = s.peer_status() == "Online"
        if pe:
            col = T.WARN if online else T.TEXT2
            x, y = pe
            pygame.draw.polygon(surf, col, [(x, y - 8), (x + 8, y), (x, y + 8), (x - 8, y)])
            pygame.draw.polygon(surf, T.CARD, [(x, y - 8), (x + 8, y), (x, y + 8), (x - 8, y)], 2)
            self._label(surf, s.peer.name or s.peer.node_id, (x, y + 18))
        if me:
            pygame.draw.circle(surf, T.ACCENT, me, 6)
            pygame.draw.circle(surf, T.HIGHLIGHT, me, 8, 2)
            self._label(surf, s.name, (me[0], me[1] + 18))

        # info card
        card(surf, pygame.Rect(6, 26, 150, 34), T.CARD, 10, None)
        d, b = s.distance_m(), s.bearing()
        head = f"{format_distance(d)} \u00b7 {b:.0f}\u00b0 {compass_point(b)}" if d is not None else "No peer distance"
        text(surf, head, (12, 30), 11, T.HIGHLIGHT, True, maxw=138)
        sub = f"Peer seen {age_text(s.peer_age_s())}" if s.peer.last_seen else "Peer not seen yet"
        if s.gps_valid:
            sub += f" \u00b7 {s.speed_kmh:.0f} km/h"
        text(surf, sub, (12, 46), 9, T.TEXT2, maxw=138)

        # banner
        if not have_map:
            tag(surf, (T.W // 2, 148), "No offline map - see docs/MAPS.md", "warn", "midtop")
        elif tiles.attribution:
            tag(surf, (T.W - 4, AREA.bottom - 4), tiles.attribution, "warn" if tiles.demo else "dark", "bottomright", 8)

        # controls
        for name, ic in (("zoom_in", "plus"), ("zoom_out", "minus")):
            ok = self.zoom < self.maxz if name == "zoom_in" else self.zoom > self.minz
            r = RECTS[name]
            pygame.draw.circle(surf, T.CARD2 if ok else T.CARD, r.center, 13)
            icon(surf, ic, r.center, 14, T.HIGHLIGHT if ok else T.BORDER)
        text(surf, f"z{self.zoom}", (300, 90), 9, T.HIGHLIGHT, False, "center")
        chip(surf, RECTS["me"], "Me", active=self.follow == "me", icon_name="gps", enabled=s.gps_valid)
        chip(surf, RECTS["peer"], "Peer", active=self.follow == "peer", enabled=s.peer_position_known())
        chip(surf, RECTS["both"], "Both", active=self.follow == "both", enabled=s.gps_valid and s.peer_position_known())

    @staticmethod
    def _label(surf, s: str, pos) -> None:
        f = T.font(9, True)
        w = f.size(s)[0] + 8
        r = pygame.Rect(0, 0, w, 13)
        r.center = (int(pos[0]), int(pos[1]))
        pygame.draw.rect(surf, T.CARD, r, border_radius=5)
        text(surf, s, r.center, 9, T.HIGHLIGHT, True, "center")

    # ---- input ---------------------------------------------------------
    def _hit(self, pos) -> str | None:
        for k, r in RECTS.items():
            if r.collidepoint(pos):
                return k
        return None

    def on_down(self, pos) -> None:
        self._press, self._last, self._drag = pos, pos, False
        self._btn = self._hit(pos)

    def on_move(self, pos) -> None:
        if self._btn:
            return
        if not self._drag and math.dist(pos, self._press) > 4:
            self._drag = True
        if self._drag:
            self.follow = None  # panning by hand stops following
            self.cx -= pos[0] - self._last[0]
            self.cy -= pos[1] - self._last[1]
            self._clamp()
            self._last = pos

    def on_up(self, pos) -> None:
        if self._btn and self._btn == self._hit(pos):
            self._do(self._btn)
        self._btn = None

    def on_wheel(self, pos, dy: int) -> None:
        if self.follow == "both":
            self.follow = None
        self.set_zoom(self.zoom + (1 if dy > 0 else -1))

    def _do(self, name: str) -> None:
        s = self.state
        if name in ("zoom_in", "zoom_out"):
            if self.follow == "both":
                self.follow = None  # manual zoom overrides auto-fit
            self.set_zoom(self.zoom + (1 if name == "zoom_in" else -1))
        elif name == "me":
            self.follow = "me"
            self.center_on(s.lat, s.lon)
        elif name == "peer":
            if s.peer_position_known():
                self.follow = "peer"
                self.center_on(s.peer.lat, s.peer.lon)
            else:
                s.log("Map: no peer position to centre on", "WARN")
        elif name == "both":
            self.follow = "both"
            self.center_both()
