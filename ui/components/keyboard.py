"""On-screen keyboard: pointer-only (mouse now, touch later). Activates a key on release."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pygame

from .. import theme as T
from .widgets import card, text

LETTER_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
SYM_ROWS = ("1234567890", "-/:;()$&@", "%*_!?'\"")


@dataclass
class Key:
    label: str
    action: tuple
    rect: pygame.Rect
    kind: str  # char | mod | space | enter


class OnScreenKeyboard:
    """Returns actions from on_up(): ('char', c) | ('backspace',) | ('enter',) or None."""

    def __init__(self, enter_label: str = "Send", gap: int = 3) -> None:
        self.enter_label = enter_label
        self.gap = gap
        self.rect: Optional[pygame.Rect] = None
        self.keys: list[Key] = []
        self.symbols = False
        self.shift = False
        self.pressed: Optional[Key] = None

    def set_rect(self, rect: pygame.Rect) -> None:
        rect = pygame.Rect(rect)
        if self.rect is not None and rect == self.rect:
            return
        self.rect = rect
        self._build()

    def reset(self) -> None:
        self.symbols = self.shift = False
        self.pressed = None
        if self.rect is not None:
            self._build()

    def _spec(self) -> list[list[tuple[str, tuple, float, str]]]:
        def chars(s: str):
            return [(c, ("char", c), 1.0, "char") for c in s]

        back = ("Del", ("backspace",), 1.5, "mod")
        rows = []
        if not self.symbols:
            rows += [chars(LETTER_ROWS[0]), chars(LETTER_ROWS[1]),
                     [("Shift", ("shift",), 1.5, "mod")] + chars(LETTER_ROWS[2]) + [back]]
        else:
            rows += [chars(SYM_ROWS[0]), chars(SYM_ROWS[1]),
                     [("+", ("char", "+"), 1.5, "char")] + chars(SYM_ROWS[2]) + [back]]
        rows.append([("ABC" if self.symbols else "?123", ("symbols",), 1.5, "mod"),
                     (",", ("char", ","), 1.0, "char"),
                     ("", ("char", " "), 4.5, "space"),
                     (".", ("char", "."), 1.0, "char"),
                     (self.enter_label, ("enter",), 2.0, "enter")])
        return rows

    def _build(self) -> None:
        assert self.rect is not None
        r, g = self.rect, self.gap
        rows = self._spec()
        row_h = (r.h - g * (len(rows) - 1)) / len(rows)
        unit = (r.w - 9 * g) / 10
        self.keys = []
        for ri, row in enumerate(rows):
            widths = [wt * unit + (wt - 1) * g for _, _, wt, _ in row]
            total = sum(widths) + g * (len(row) - 1)
            x = r.x + (r.w - total) / 2
            y = r.y + ri * (row_h + g)
            for (label, action, _, kind), w in zip(row, widths):
                self.keys.append(Key(label, action, pygame.Rect(round(x), round(y), round(w), round(row_h)), kind))
                x += w + g

    def _hit(self, pos) -> Optional[Key]:
        for k in self.keys:
            if k.rect.collidepoint(pos):
                return k
        return None

    def on_down(self, pos) -> None:
        self.pressed = self._hit(pos)

    def on_up(self, pos) -> Optional[tuple]:
        k, p = self._hit(pos), self.pressed
        self.pressed = None
        if k is None or k is not p:
            return None
        a = k.action[0]
        if a == "char":
            c = k.action[1]
            if self.shift and c.isalpha():
                c = c.upper()
                self.shift = False
            return ("char", c)
        if a == "shift":
            self.shift = not self.shift
            return None
        if a == "symbols":
            self.symbols = not self.symbols
            self.shift = False
            self._build()
            return None
        return k.action  # backspace / enter

    def draw(self, surf: pygame.Surface) -> None:
        for k in self.keys:
            is_press = k is self.pressed
            if is_press:
                fill, fg = T.HIGHLIGHT, T.INK
            elif k.kind == "enter":
                fill, fg = T.ACCENT, T.INK
            elif k.action == ("shift",) and self.shift:
                fill, fg = T.HIGHLIGHT, T.INK
            elif k.kind == "mod":
                fill, fg = T.CARD, T.TEXT2
            else:
                fill, fg = T.CARD2, T.TEXT
            card(surf, k.rect, fill, 7, None)
            label = k.label.upper() if (self.shift and not self.symbols and k.kind == "char" and k.label.isalpha()) else k.label
            if label:
                text(surf, label, k.rect.center, 11 if k.kind != "mod" else 10, fg, False, "center")
