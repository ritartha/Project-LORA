"""The 320x240 logical display. Hardware-facing seam: later replaced by the ILI9341/LVGL driver."""
from __future__ import annotations

import pygame

from . import theme as T


class Display:
    def __init__(self) -> None:
        self.surface = pygame.Surface((T.W, T.H))
        self._dim: dict[int, pygame.Surface] = {}

    def present(self, brightness: int) -> pygame.Surface:
        """Apply backlight brightness (10..100) and return the finished frame."""
        alpha = int((100 - max(10, min(100, brightness))) / 100 * 190)
        if alpha > 0:
            ov = self._dim.get(alpha)
            if ov is None:
                ov = pygame.Surface((T.W, T.H))
                ov.fill((0, 0, 0))
                ov.set_alpha(alpha)
                self._dim[alpha] = ov
            self.surface.blit(ov, (0, 0))
        return self.surface
