"""Drawing helpers in the reference style: dark cards, pill buttons, tags, sage badges, thin-line icons."""
from __future__ import annotations

import math

import pygame

from .. import theme as T

_d = pygame.draw

# ---- text -------------------------------------------------------------------

def ellipsize(s: str, f: pygame.font.Font, maxw: int) -> str:
    if f.size(s)[0] <= maxw:
        return s
    while s and f.size(s + "…")[0] > maxw:
        s = s[:-1]
    return s + "…"


def wrap_text(s: str, f: pygame.font.Font, maxw: int) -> list[str]:
    lines: list[str] = []
    for para in s.split("\n"):
        cur = ""
        for word in para.split(" "):
            trial = word if not cur else cur + " " + word
            if f.size(trial)[0] <= maxw:
                cur = trial
                continue
            if cur:
                lines.append(cur)
                cur = ""
            while len(word) > 1 and f.size(word)[0] > maxw:
                n = len(word)
                while n > 1 and f.size(word[:n])[0] > maxw:
                    n -= 1
                lines.append(word[:n])
                word = word[n:]
            cur = word
        lines.append(cur)
    return lines


def text(surf, s, pos, size=11, color=T.TEXT, bold=False, anchor="topleft", maxw=None) -> pygame.Rect:
    f = T.font(size, bold)
    if maxw is not None:
        s = ellipsize(s, f, int(maxw))
    img = f.render(s, True, color)
    r = img.get_rect(**{anchor: (int(pos[0]), int(pos[1]))})
    surf.blit(img, r)
    return r


# ---- surfaces ---------------------------------------------------------------

def card(surf, rect, fill=T.CARD, radius=12, border=T.BORDER) -> None:
    _d.rect(surf, fill, rect, border_radius=radius)
    if border:
        _d.rect(surf, border, rect, width=1, border_radius=radius)


def pill(surf, rect, fill, border=None) -> None:
    r = pygame.Rect(rect)
    _d.rect(surf, fill, r, border_radius=r.h // 2)
    if border:
        _d.rect(surf, border, r, 1, border_radius=r.h // 2)


_BTN = {  # kind: (fill, border, text colour)
    "primary": ((0x59, 0x63, 0x5A), T.OUTLINE, (0xD4, 0xDB, 0xD3)),
    "secondary": (T.SAGE_MID, T.SAGE_LINE, (0xBD, 0xD0, 0xBE)),
    "tertiary": ((0xA6, 0xC8, 0xA6), None, T.INK),
    "disabled": ((0x2F, 0x34, 0x30), T.BORDER, (0x7C, 0x85, 0x7D)),
}


def pill_button(surf, rect, label, kind="primary", size=10, icon_name=None) -> None:
    fill, border, fg = _BTN[kind]
    r = pygame.Rect(rect)
    pill(surf, r, fill, border)
    if icon_name:
        icon(surf, icon_name, (r.x + r.h // 2 + 4, r.centery), 11, fg)
        text(surf, label, (r.x + r.h // 2 + 14, r.centery), size, fg, False, "midleft", maxw=r.w - r.h - 8)
    else:
        text(surf, label, r.center, size, fg, False, "center", maxw=r.w - 8)


def chip(surf, rect, label, active=False, enabled=True, size=10, icon_name=None) -> None:
    pill_button(surf, rect, label, ("secondary" if active else "primary") if enabled else "disabled", size, icon_name)


_TAG = {  # kind: (fill, border, text)
    "dark": (T.TAG_DARK, None, T.TEXT2),
    "outline": (None, T.OUTLINE, T.TEXT2),
    "sage": (T.SAGE_MID, None, (0xD5, 0xE3, 0xD5)),
    "warn": (None, T.AMBER, T.AMBER),
    "err": (None, T.ERROR, T.ERROR),
}


def tag(surf, pos, label, kind="dark", anchor="topleft", size=9) -> pygame.Rect:
    fill, border, fg = _TAG[kind]
    w = T.font(size).size(label)[0] + 12
    r = pygame.Rect(0, 0, w, 14)
    setattr(r, anchor, (int(pos[0]), int(pos[1])))
    if fill:
        _d.rect(surf, fill, r, border_radius=5)
    if border:
        _d.rect(surf, border, r, 1, border_radius=5)
    text(surf, label, r.center, size, fg, False, "center")
    return r


def badge(surf, center, r, icon_name, fg=(0x23, 0x2A, 0x25)) -> None:
    _d.circle(surf, T.BADGE, center, r)
    icon(surf, icon_name, center, r * 1.15, fg)


def toggle(surf, rect, on: bool) -> None:
    r = pygame.Rect(rect)
    _d.rect(surf, (0x1E, 0x22, 0x1F) if on else (0xA9, 0xB1, 0xA8), r, border_radius=r.h // 2)
    kr = r.h // 2 - 2
    kx = r.right - kr - 2 if on else r.x + kr + 2
    _d.circle(surf, (0xDD, 0xDA, 0xCF) if on else (0x2A, 0x2F, 0x2B), (kx, r.centery), kr)


def checkbox(surf, rect, checked: bool) -> None:
    r = pygame.Rect(rect)
    _d.rect(surf, T.CARD, r, border_radius=4)
    _d.rect(surf, T.OUTLINE, r, 1, border_radius=4)
    if checked:
        icon(surf, "check", r.center, r.h * .8, T.HIGHLIGHT)


def input_field(surf, rect, focused=False) -> None:
    pill(surf, rect, (0x4B, 0x55, 0x4C) if focused else (0x23, 0x27, 0x24), T.OUTLINE if focused else None)


def slider(surf, rect, idx: int, n: int) -> None:
    r = pygame.Rect(rect)
    y, x0, x1 = r.centery, r.x + 6, r.right - 6
    xs = [x0 + (x1 - x0) * i / (n - 1) for i in range(n)]
    _d.line(surf, (0x4F, 0x57, 0x50), (x0, y), (x1, y), 2)
    _d.line(surf, T.ACCENT, (x0, y), (xs[idx], y), 2)
    for i, x in enumerate(xs):
        if i != idx:
            _d.circle(surf, T.ACCENT if i < idx else (0x6A, 0x73, 0x6B), (x, y), 2)
    _d.circle(surf, T.ACCENT, (xs[idx], y), 6)


def slider_index(rect, x: float, n: int) -> int:
    r = pygame.Rect(rect)
    t = (x - (r.x + 6)) / max(1, (r.w - 12))
    return max(0, min(n - 1, round(t * (n - 1))))


# ---- status glyphs ----------------------------------------------------------

def battery(surf, rect, pct: float, color, charging=False) -> None:
    r = pygame.Rect(rect)
    body = pygame.Rect(r.x, r.y, r.w - 2, r.h)
    _d.rect(surf, color, body, 1, border_radius=2)
    _d.rect(surf, color, (body.right, r.y + r.h // 3, 2, max(2, r.h // 3)))
    fw = int((body.w - 4) * max(0.0, min(100.0, pct)) / 100.0)
    if fw > 0:
        _d.rect(surf, color, (body.x + 2, body.y + 2, fw, body.h - 4))
    if charging:
        cx, cy = body.center
        _d.lines(surf, T.CARD, False, [(cx + 1, body.y + 1), (cx - 2, cy), (cx + 2, cy), (cx - 1, body.bottom - 2)], 1)


def signal_bars(surf, x, y, level: int, color) -> None:
    for i in range(4):
        h = 3 + 2 * i
        r = pygame.Rect(x + i * 4, y + 9 - h, 3, h)
        if i < level:
            _d.rect(surf, color, r)
        else:
            _d.rect(surf, (0x5A, 0x63, 0x5B), r, 1)


def age_text(sec) -> str:
    if sec is None:
        return "never"
    sec = int(sec)
    if sec < 60:
        return f"{sec}s ago"
    if sec < 3600:
        return f"{sec // 60}m ago"
    return f"{sec // 3600}h ago"


# ---- thin-line icons --------------------------------------------------------

def icon(surf, name, center, size=16, color=T.ACCENT, w=1) -> None:
    cx, cy = center
    h = size / 2
    if name == "home":
        _d.lines(surf, color, False, [(cx - h, cy), (cx, cy - h), (cx + h, cy)], w)
        _d.lines(surf, color, False, [(cx - h * .7, cy - h * .2), (cx - h * .7, cy + h),
                                      (cx + h * .7, cy + h), (cx + h * .7, cy - h * .2)], w)
    elif name == "map":
        _d.circle(surf, color, (cx, cy - h * .25), h * .55, w)
        _d.lines(surf, color, False, [(cx - h * .5, cy + h * .05), (cx, cy + h), (cx + h * .5, cy + h * .05)], w)
        _d.circle(surf, color, (cx, cy - h * .25), 1)
    elif name == "chat":
        r = pygame.Rect(0, 0, size, size * .7)
        r.center = (cx, cy - size * .08)
        _d.rect(surf, color, r, w, border_radius=3)
        _d.lines(surf, color, False, [(cx - h * .5, r.bottom), (cx - h * .5, cy + h), (cx, r.bottom)], w)
    elif name == "settings":
        _d.circle(surf, color, (cx, cy), h * .38, w)
        for i in range(8):
            a = i * math.pi / 4
            _d.line(surf, color, (cx + math.cos(a) * h * .62, cy + math.sin(a) * h * .62),
                    (cx + math.cos(a) * h, cy + math.sin(a) * h), w)
    elif name == "gps":
        _d.circle(surf, color, (cx, cy), h * .55, w)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            _d.line(surf, color, (cx + dx * h * .55, cy + dy * h * .55), (cx + dx * h, cy + dy * h), w)
        _d.circle(surf, color, (cx, cy), 1)
    elif name == "lock":
        body = pygame.Rect(0, 0, size * .7, size * .5)
        body.center = (cx, cy + h * .3)
        _d.rect(surf, color, body, w, border_radius=2)
        sh = pygame.Rect(0, 0, size * .4, size * .5)
        sh.midbottom = (cx, body.top + 1)
        _d.arc(surf, color, sh, 0, math.pi, w)
        _d.line(surf, color, sh.bottomleft, (sh.left, body.top), w)
        _d.line(surf, color, sh.bottomright, (sh.right, body.top), w)
    elif name == "plus":
        _d.line(surf, color, (cx - h * .6, cy), (cx + h * .6, cy), w)
        _d.line(surf, color, (cx, cy - h * .6), (cx, cy + h * .6), w)
    elif name == "minus":
        _d.line(surf, color, (cx - h * .6, cy), (cx + h * .6, cy), w)
    elif name == "check":
        _d.lines(surf, color, False, [(cx - h * .55, cy), (cx - h * .1, cy + h * .45), (cx + h * .6, cy - h * .4)], w + 1)
    elif name == "signal":
        for i, bh in enumerate((.45, .85, 1.25)):
            x = cx + (i - 1) * h * .6
            _d.line(surf, color, (x, cy + h * .6), (x, cy + h * .6 - bh * h), w + 1)
    elif name == "battery":
        r = pygame.Rect(0, 0, size * .8, size * .45)
        r.center = (cx - 1, cy)
        _d.rect(surf, color, r, w, border_radius=2)
        _d.rect(surf, color, (r.right, cy - 2, 2, 4))
        _d.rect(surf, color, (r.x + 2, r.y + 2, r.w * .55, r.h - 4))
    elif name == "clock":
        _d.circle(surf, color, (cx, cy), h * .8, w)
        _d.lines(surf, color, False, [(cx, cy - h * .5), (cx, cy), (cx + h * .4, cy + h * .25)], w)
    elif name == "drop":
        _d.circle(surf, color, (cx, cy + h * .25), h * .6, w)
        _d.lines(surf, color, False, [(cx - h * .52, cy), (cx, cy - h), (cx + h * .52, cy)], w)
    elif name == "wifi":
        for rr in (h * .4, h * .75, h * 1.1):
            box = pygame.Rect(0, 0, rr * 2, rr * 2)
            box.center = (cx, cy + h * .55)
            _d.arc(surf, color, box, math.pi * .22, math.pi * .78, w)
        _d.circle(surf, color, (cx, cy + h * .55), 1)
    elif name == "sun":
        _d.circle(surf, color, (cx, cy), h * .4, w)
        for i in range(8):
            a = i * math.pi / 4
            _d.line(surf, color, (cx + math.cos(a) * h * .65, cy + math.sin(a) * h * .65),
                    (cx + math.cos(a) * h * .95, cy + math.sin(a) * h * .95), w)
