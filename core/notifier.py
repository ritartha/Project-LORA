"""Discord webhook notifier (optional, Wi-Fi only). Standard library only.

Design rules:
* Opt-in: nothing is sent unless Discord alerts are enabled AND a valid webhook is configured.
* The webhook URL is a secret: read from an environment variable or data/<node>/secrets.json,
  never from config.json, never logged, and only discord.com / discordapp.com webhook URLs are accepted.
* Per-category switches (message text and, later, locations are off by default - they leave the encrypted LoRa link).
* Offline buffering (bounded), retry/back-off, Discord 429 handling, no mentions (allowed_mentions = none).
* Success is only counted when Discord answers 2xx; failures are counted and logged, never hidden.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("sim.notifier")

WEBHOOK_RE = re.compile(r"^https://(?:discord|discordapp)\.com/api/webhooks/\d{5,25}/[A-Za-z0-9_\-]{20,120}$")
DEFAULT_CATEGORIES = {"low_battery": True, "peer": True, "delivery": True, "boot": False, "message": False}
MAX_QUEUE = 50
MAX_ATTEMPTS = 3
MIN_INTERVAL_S = 1.5
MAX_TEXT = 1900
DRY_RUN = "dry-run"


def validate_webhook(url: Optional[str]) -> bool:
    return bool(url) and bool(WEBHOOK_RE.match(url))


def load_webhook(data_dir: Path, key: str) -> Optional[str]:
    """Environment (LORA_DISCORD_WEBHOOK_<A|B>, LORA_DISCORD_WEBHOOK) first, then data/<node>/secrets.json."""
    cands = [os.environ.get(f"LORA_DISCORD_WEBHOOK_{key.upper()}"), os.environ.get("LORA_DISCORD_WEBHOOK")]
    f = Path(data_dir) / "secrets.json"
    if f.exists():
        try:
            cands.append(json.loads(f.read_text(encoding="utf-8")).get("discord_webhook_url"))
        except (OSError, ValueError, AttributeError):
            log.error("Could not read %s", f)
    for c in cands:
        if c:
            c = str(c).strip()
            if validate_webhook(c):
                return c
            log.error("Ignoring a Discord webhook URL with an invalid format or host")
    return None


def default_post(url: str, payload: dict, timeout: float = 8.0) -> tuple[int, Optional[float]]:
    """POST JSON. Returns (http_status, retry_after_seconds). Network errors raise OSError."""
    req = urllib.request.Request(url, json.dumps(payload).encode(), {
        "Content-Type": "application/json", "User-Agent": "ESP32-LoRa-Messenger-Simulator/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, None
    except urllib.error.HTTPError as e:
        retry = None
        if e.code == 429:
            try:
                retry = float(json.loads(e.read()).get("retry_after", 2))
            except (ValueError, OSError, AttributeError, TypeError):
                retry = 2.0
        return e.code, retry


def make_dry_run_post(log_fn: Callable[[str, str], None]):
    def post(url: str, payload: dict):
        log_fn(f"Discord DRY-RUN would send: {payload['content']!r}", "WARN")
        return 204, None
    return post


class DiscordNotifier:
    def __init__(self, webhook: Optional[str], categories: dict, is_enabled: Callable[[], bool],
                 is_online: Callable[[], bool], username: Callable[[], str], post=default_post,
                 log_fn: Callable[[str, str], None] = lambda m, l="INFO": None, clock=time.monotonic) -> None:
        self.webhook, self.categories = webhook, categories
        self.is_enabled, self.is_online, self.username = is_enabled, is_online, username
        self.post, self.log_fn, self.clock = post, log_fn, clock
        self.sent = self.failed = self.dropped = 0
        self.last_error = ""
        self._invalid = False
        self._q: deque[list] = deque()  # [text, attempts]
        self._cool: dict[str, float] = {}
        self._next_ok = 0.0
        self._cond = threading.Condition()
        self._stop = False
        self._thread: Optional[threading.Thread] = None

    # ---- state ---------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self.webhook) and not self._invalid

    @property
    def queued(self) -> int:
        return len(self._q)

    def status_text(self) -> str:
        if not self.webhook:
            return "no webhook set"
        if self._invalid:
            return "webhook rejected"
        if not self.is_enabled():
            return "off"
        if not self.is_online():
            return f"waiting for Wi-Fi \u00b7 {self.queued} queued"
        s = f"ready \u00b7 {self.sent} sent"
        return s + (f" \u00b7 {self.failed} failed" if self.failed else "") + (f" \u00b7 {self.queued} queued" if self.queued else "")

    # ---- producing -----------------------------------------------------
    def enqueue(self, category: str, text: str, key: Optional[str] = None, cooldown_s: float = 0.0, force: bool = False) -> bool:
        if not self.configured or not self.is_enabled():
            return False
        if not force and not self.categories.get(category, False):
            return False
        now = self.clock()
        if key and cooldown_s:
            last = self._cool.get(key)
            if last is not None and now - last < cooldown_s:
                return False
            self._cool[key] = now
        with self._cond:
            if len(self._q) >= MAX_QUEUE:
                self._q.popleft()
                self.dropped += 1
                self.log_fn("Discord queue full - dropped the oldest alert", "WARN")
            self._q.append([str(text)[:MAX_TEXT], 0])
            self._cond.notify()
        return True

    def send_test(self) -> str:
        if not self.webhook:
            return "no webhook configured (see README: Wi-Fi & Discord)"
        if self._invalid:
            return "webhook was rejected by Discord; replace it"
        if not self.is_enabled():
            return "Discord alerts are switched off in Settings"
        self.enqueue("test", f"Test message from {self.username()}", force=True)
        return "test message queued" + ("" if self.is_online() else " (waiting for Wi-Fi)")

    # ---- delivering ----------------------------------------------------
    def deliver_one(self) -> str:
        """Try to send the oldest queued alert. Returns idle|offline|wait|sent|retry|failed|fatal."""
        with self._cond:
            if not self._q:
                return "idle"
            item = self._q[0]
        if not self.is_enabled() or not self.configured or not self.is_online():
            return "offline"
        now = self.clock()
        if now < self._next_ok:
            return "wait"
        err = ""
        try:
            status, retry = self.post(self.webhook, {"username": self.username()[:80], "content": item[0],
                                                       "allowed_mentions": {"parse": []}})
        except (OSError, ValueError) as exc:
            status, retry, err = None, None, f"network error: {exc.__class__.__name__}"
        now = self.clock()
        self._next_ok = now + MIN_INTERVAL_S
        if status in (200, 204):
            self._pop()
            self.sent += 1
            self.log_fn("Discord: alert sent", "INFO")
            return "sent"
        if status in (401, 403, 404):
            self._invalid = True
            self.last_error = f"webhook rejected (HTTP {status})"
            with self._cond:
                self._q.clear()
            self.log_fn(f"Discord: {self.last_error}; alerts disabled until the webhook is replaced", "ERROR")
            return "fatal"
        if status == 400:
            self._pop()
            self.failed += 1
            self.last_error = "Discord refused the message (HTTP 400)"
            self.log_fn(f"Discord: {self.last_error}", "ERROR")
            return "failed"
        err = err or f"HTTP {status}"
        item[1] += 1
        if item[1] >= MAX_ATTEMPTS:
            self._pop()
            self.failed += 1
            self.last_error = err
            self.log_fn(f"Discord: giving up on an alert ({err})", "ERROR")
            return "failed"
        delay = retry if (status == 429 and retry) else 2 ** item[1]
        self._next_ok = now + delay
        self.log_fn(f"Discord: {err}; retrying in {delay:.0f}s", "WARN")
        return "retry"

    def _pop(self) -> None:
        with self._cond:
            if self._q:
                self._q.popleft()

    # ---- worker thread -------------------------------------------------
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="discord", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()

    def _run(self) -> None:
        while not self._stop:
            res = self.deliver_one()
            if res in ("idle", "offline", "wait"):
                with self._cond:
                    if not self._stop:
                        self._cond.wait(0.5)
            else:
                time.sleep(0.05)
