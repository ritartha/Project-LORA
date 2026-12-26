"""Chat: bubbles, status indicators, retry, scrolling, text field and on-screen keyboard."""
from __future__ import annotations

import math

import pygame

from communication.packet import MAX_TEXT_BYTES
from communication.protocol import MAX_RETRIES
from core.device_manager import MAX_TEXT
from .. import theme as T
from ..components.keyboard import OnScreenKeyboard
from ..components.widgets import card, input_field, pill, pill_button, tag, text, wrap_text
from .base import Screen

STATUS_LABEL = {"queued": "Queued", "sending": "Sending\u2026", "delivered": "Delivered", "failed": "Failed"}
OUT_META = (60, 78, 62)
OUT_STATUS = {"queued": (70, 82, 72), "sending": (70, 82, 72), "delivered": (30, 100, 55), "failed": (160, 45, 40)}
MAX_BUBBLE = 216


class ChatScreen(Screen):
    def __init__(self, ui) -> None:
        super().__init__(ui)
        self.kb = OnScreenKeyboard("Send")
        self.input = ""
        self.focus = False
        self.scroll = 0.0
        self._wrap: dict[tuple, list[str]] = {}
        self._retry: list[tuple[pygame.Rect, object]] = []
        self._press = (0, 0)
        self._last = (0, 0)
        self._drag = False
        self._kbd = False

    # ---- layout --------------------------------------------------------
    def _layout(self):
        if self.focus:
            return pygame.Rect(0, 24, T.W, 56), pygame.Rect(6, 84, T.W - 12, 20), pygame.Rect(4, 106, T.W - 8, 90)
        return pygame.Rect(0, 24, T.W, 142), pygame.Rect(6, 170, T.W - 12, 24), None

    @staticmethod
    def _send_rect(inp: pygame.Rect) -> pygame.Rect:
        return pygame.Rect(inp.right - 42, inp.y + 2, 40, inp.h - 4)

    def on_leave(self) -> None:
        self.focus = False

    # ---- drawing -------------------------------------------------------
    def draw(self, surf) -> None:
        msg_area, inp, kb = self._layout()
        self._draw_messages(surf, msg_area)
        if not self.state.crypto.ok and self.state.messenger is not None:
            tag(surf, (T.W // 2, 26), "ENCRYPTION UNAVAILABLE - sending blocked", "err", "midtop")
        # input field
        input_field(surf, inp, self.focus)
        sr = self._send_rect(inp)
        n = len(self.input)
        f = T.font(11)
        shown = self.input
        maxw = inp.w - 50 - 40
        while shown and f.size(shown)[0] > maxw:
            shown = shown[1:]
        if shown:
            text(surf, shown, (inp.x + 12, inp.centery), 11, T.TEXT, False, "midleft")
        elif not self.focus:
            text(surf, "Type a message\u2026", (inp.x + 12, inp.centery), 11, T.TEXT2, False, "midleft")
        if self.focus and int(self.ui._t * 2) % 2 == 0:
            cx = inp.x + 12 + (f.size(shown)[0] if shown else 0) + 1
            pygame.draw.line(surf, T.ACCENT, (cx, inp.y + 4), (cx, inp.bottom - 5))
        text(surf, f"{n}/{MAX_TEXT}", (sr.x - 4, inp.centery), 9, T.WARN if n >= MAX_TEXT - 10 else T.TEXT2, False, "midright")
        can = bool(self.input.strip())
        pill_button(surf, sr, "Send", "tertiary" if can else "disabled", 10)
        if kb is not None:
            self.kb.set_rect(kb)
            self.kb.draw(surf)

    def _lines(self, m, f) -> list[str]:
        key = (m.msg_id, m.text)
        if key not in self._wrap:
            if len(self._wrap) > 500:
                self._wrap.clear()
            self._wrap[key] = wrap_text(m.text, f, MAX_BUBBLE - 14)
        return self._wrap[key]

    def _draw_messages(self, surf, area: pygame.Rect) -> None:
        ft, fm = T.font(12), T.font(9)
        items = []
        total = 8
        for m in self.state.messages:
            lines = self._lines(m, ft)
            meta = f"{m.sender} \u00b7 {m.ts.strftime('%H:%M')}"
            w = max([ft.size(l)[0] for l in lines] + [fm.size(meta)[0]] + ([70] if m.direction == "out" else [])) + 14
            w = max(60, min(MAX_BUBBLE, w))
            h = 4 + 12 + len(lines) * 14 + (13 if m.direction == "out" else 0) + 4
            items.append((m, lines, meta, w, h))
            total += h + 4
        max_scroll = max(0.0, total - area.h)
        self.scroll = max(0.0, min(max_scroll, self.scroll))
        surf.set_clip(area.clip(T.CONTENT))
        self._retry = []
        if not items:
            text(surf, "No messages yet", area.center, 11, T.HIGHLIGHT, False, "center")
        y = area.bottom - 4 + self.scroll
        for m, lines, meta, w, h in reversed(items):
            y -= h
            r = pygame.Rect((T.W - 8 - w) if m.direction == "out" else 8, round(y), w, h)
            if r.bottom > area.top and r.top < area.bottom:
                self._draw_bubble(surf, r, m, lines, meta)
            y -= 4
        surf.set_clip(T.CONTENT)

    def _draw_bubble(self, surf, r, m, lines, meta) -> None:
        out = m.direction == "out"
        if out:
            card(surf, r, T.ACCENT, 12, None)
            tcol, mcol = T.INK, OUT_META
        else:
            card(surf, r, T.CARD, 12, None)
            tcol, mcol = T.TEXT, T.TEXT2
        text(surf, meta, (r.x + 7, r.y + 4), 9, mcol)
        y = r.y + 16
        for l in lines:
            text(surf, l, (r.x + 7, y), 12, tcol)
            y += 14
        if out:
            col = OUT_STATUS.get(m.status, OUT_META)
            pygame.draw.circle(surf, col, (r.x + 10, r.bottom - 10), 3)
            label = STATUS_LABEL.get(m.status, m.status)
            if m.status == "sending" and m.retries:
                label = f"Retry {m.retries}/{MAX_RETRIES}"
            text(surf, label, (r.x + 17, r.bottom - 10), 9, col, True, "midleft")
            if m.status == "failed":
                rr = pygame.Rect(r.right - 46, r.bottom - 17, 40, 13)
                pill(surf, rr, T.CARD)
                text(surf, "Retry", rr.center, 9, T.TEXT, True, "center")
                self._retry.append((rr, m))

    # ---- actions -------------------------------------------------------
    def _type(self, ch: str) -> None:
        if len(self.input) < MAX_TEXT and ch.isprintable() and len((self.input + ch).encode("utf-8")) <= MAX_TEXT_BYTES:
            self.input += ch

    def _send(self) -> None:
        txt = self.input.strip()
        if not txt:
            return
        try:
            sent = self.state.send_text(txt)
        except ValueError as exc:
            self.state.log(f"Message not sent: {exc}", "ERROR")
            return
        if sent:
            self.input = ""
            self.scroll = 0.0

    def _kb_action(self, act) -> None:
        if act is None:
            return
        if act[0] == "char":
            self._type(act[1])
        elif act[0] == "backspace":
            self.input = self.input[:-1]
        elif act[0] == "enter":
            self._send()

    # ---- input ---------------------------------------------------------
    def on_down(self, pos) -> None:
        self._press = self._last = pos
        self._drag = False
        self._kbd = bool(self.focus and self.kb.rect and self.kb.rect.collidepoint(pos))
        if self._kbd:
            self.kb.on_down(pos)

    def on_move(self, pos) -> None:
        if self._kbd:
            return
        if not self._drag and math.dist(pos, self._press) > 4:
            self._drag = True
        if self._drag:
            self.scroll += pos[1] - self._last[1]
            self._last = pos

    def on_up(self, pos) -> None:
        if self._kbd:
            self._kb_action(self.kb.on_up(pos))
            self._kbd = False
            return
        if self._drag:
            return
        msg_area, inp, _ = self._layout()
        if self._send_rect(inp).collidepoint(pos):
            self._send()
            return
        for rr, m in self._retry:
            if rr.collidepoint(pos):
                self.state.retry(m)
                return
        if inp.collidepoint(pos):
            self.focus = True
            self.kb.reset()
        elif msg_area.collidepoint(pos):
            self.focus = False

    def on_wheel(self, pos, dy: int) -> None:
        self.scroll += dy * 24

    def key_input(self, event) -> bool:
        if not self.focus:
            return False
        if event.key == pygame.K_BACKSPACE:
            self.input = self.input[:-1]
        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self._send()
        elif event.unicode and event.unicode.isprintable():
            self._type(event.unicode)
        else:
            return False
        return True
