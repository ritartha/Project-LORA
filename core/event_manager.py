"""Central event/log buffer shown in the developer console (also forwarded to `logging`)."""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass

_LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARN": logging.WARNING, "ERROR": logging.ERROR}


@dataclass(frozen=True)
class LogEntry:
    ts: float
    source: str
    level: str
    message: str


class EventManager:
    def __init__(self, maxlen: int = 1000) -> None:
        self.entries: deque[LogEntry] = deque(maxlen=maxlen)
        self._listeners: list = []

    def subscribe(self, callback) -> None:
        """callback(LogEntry) is called for every new entry (may be called from any thread)."""
        self._listeners.append(callback)

    def log(self, source: str, message: str, level: str = "INFO") -> None:
        entry = LogEntry(time.time(), source, level, message)
        self.entries.append(entry)
        for cb in list(self._listeners):
            cb(entry)
        logging.getLogger(f"sim.{source}").log(_LEVELS.get(level, logging.INFO), message)
