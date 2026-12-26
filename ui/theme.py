"""Visual theme: palette, fixed 320x240 geometry, cached fonts."""
from __future__ import annotations

from functools import lru_cache

import pygame


def _hex(h: str) -> tuple[int, int, int]:
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


BG = _hex("555F55")
CARD = _hex("242A27")
CARD2 = _hex("343D36")
ACCENT = _hex("A9C5A9")
HIGHLIGHT = _hex("DCE5D8")
TEXT = _hex("F0F2ED")
TEXT2 = _hex("AAB3AA")
WARN = _hex("D6B76B")
ERROR = _hex("C77D75")
BORDER = _hex("343A36")
MAP_MISSING = _hex("2E352F")
MAP_GRID = _hex("424D45")
INK = _hex("1B221E")  # dark text on light accent fills
BG_TOP = _hex("5E685F")
BG_BOT = _hex("3E463F")
BADGE = _hex("8AA88B")  # sage circle behind icons
SAGE_MID = _hex("627A64")  # secondary button / sage tag
SAGE_LINE = _hex("809882")
OUTLINE = _hex("939E94")
TAG_DARK = _hex("3A403B")
AMBER = _hex("D9B25F")
NAV_ACTIVE = _hex("1B1F1C")

# Fixed logical display geometry (ILI9341 320x240)
W, H = 320, 240
STATUS_H = 22
NAV_H = 42
NAV_Y = H - NAV_H
CONTENT = pygame.Rect(0, STATUS_H, W, NAV_Y - STATUS_H)

_FONTS = "segoeui,tahoma,arial,helvetica,dejavusans"


@lru_cache(maxsize=None)
def font(size: int, bold: bool = False) -> pygame.font.Font:
    return pygame.font.SysFont(_FONTS, size, bold=bold)


@lru_cache(maxsize=None)
def mono(size: int) -> pygame.font.Font:
    return pygame.font.SysFont("consolas,couriernew,dejavusansmono,monospace", size)


def make_gradient(w: int = W, h: int = H) -> pygame.Surface:
    """Vertical olive gradient used as the device background."""
    surf = pygame.Surface((w, h))
    for y in range(h):
        t = y / max(1, h - 1)
        col = tuple(int(BG_TOP[i] + (BG_BOT[i] - BG_TOP[i]) * t) for i in range(3))
        pygame.draw.line(surf, col, (0, y), (w, y))
    return surf
