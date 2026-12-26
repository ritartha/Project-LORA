"""Persistent message counter with block reservation, bound to one key.

Message ids are the counter values and double as the GCM nonce counter, so an id must NEVER be reused under a key:
* ids are taken from a block that is written to disk *before* any id of the block is used;
* the counter file records the key id; a missing, damaged or foreign file means we cannot know which ids were used,
  so the counter refuses to start (CounterLost) and the device must be re-provisioned - it never silently restarts at 1;
* it stops before the 32-bit id space is exhausted (CounterExhausted) so a nonce can never wrap."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Optional

LIMIT = 0xFFFFFF00  # stop issuing ids here; re-provision a new key


class CounterLost(RuntimeError):
    """Counter state is missing/damaged/for another key: nonce uniqueness cannot be guaranteed."""


class CounterExhausted(ValueError):
    """The 32-bit id space of this key is used up."""


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class MessageCounter:
    def __init__(self, path: Optional[Path], key_id: str = "", block: int = 64, limit: int = LIMIT) -> None:
        self.path, self.key_id, self.block, self.limit = (Path(path) if path else None), key_id, block, limit
        start = 1
        if self.path is not None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if raw.get("format") != 1 or raw.get("key_id") != key_id:
                    raise CounterLost(f"{self.path.name} belongs to another key ({raw.get('key_id')!r}, expected {key_id!r}): re-provision this device")
                start = int(raw["reserved"])
                if start < 1:
                    raise ValueError("bad reserved value")
            except FileNotFoundError:
                raise CounterLost(f"{self.path.name} is missing: ids may already have been used with this key; re-provision this device") from None
            except CounterLost:
                raise
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                raise CounterLost(f"{self.path.name} is damaged: cannot tell which ids were used; re-provision this device") from None
        self.next = start
        self.reserved = start
        self._reserve()

    @staticmethod
    def initialize(path, key_id: str) -> None:
        """Create the counter file for a freshly provisioned key (provisioning step only)."""
        _atomic_write(Path(path), {"format": 1, "key_id": key_id, "reserved": 1})

    def _reserve(self) -> None:
        self.reserved = self.next + self.block
        if self.path is not None:
            _atomic_write(self.path, {"format": 1, "key_id": self.key_id, "reserved": self.reserved})

    @property
    def last_issued(self) -> int:
        return self.next - 1

    def take(self) -> int:
        if self.next >= self.limit:
            raise CounterExhausted("message ids for this key are used up; provision a new key")
        if self.next >= self.reserved:
            self._reserve()  # persist the next block BEFORE handing out any of its ids
        n = self.next
        self.next += 1
        return n
