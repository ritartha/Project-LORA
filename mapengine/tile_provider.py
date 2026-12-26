"""Asynchronous tile provider for the map screen. No pygame import: decoding is injected.

SQLite reads happen on a background thread; PNG decoding is done by the caller's thread in small
batches (`pump`) so the event loop never stalls. A missing offline map is reported as such - there is
no online fallback."""
from __future__ import annotations

import queue
import threading
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .mbtiles import MbtilesError, MbtilesReader

MISSING = object()  # cached marker: this tile does not exist in the offline map (or is unreadable)
TILE = 256


class NoMap:
    """Stand-in when no usable offline map exists."""
    available = False
    name = ""
    attribution = ""
    demo = False
    minzoom, maxzoom = 5, 13

    def __init__(self, reason: str) -> None:
        self.error = reason
        self.tiles = 0
        self.stats = {"loaded": 0, "missing": 0, "pending": 0, "errors": 0}

    def get(self, z: int, x: int, y: int):
        return MISSING

    def begin_frame(self, keys: Iterable) -> None: ...
    def pump(self, max_decode: int = 2) -> int: return 0
    def close(self) -> None: ...
    def summary(self) -> str: return "no offline map"


class _Loader(threading.Thread):
    def __init__(self, reader: MbtilesReader) -> None:
        super().__init__(daemon=True, name="tile-loader")
        self.reader = reader
        self.results: queue.SimpleQueue = queue.SimpleQueue()
        self._q: deque = deque()
        self._set: set = set()
        self._cond = threading.Condition()
        self._stop_flag = False

    def request(self, key: tuple) -> None:
        with self._cond:
            if key not in self._set:
                self._set.add(key)
                self._q.append(key)
                self._cond.notify()

    def keep_only(self, keys: set) -> set:
        """Drop queued requests that are no longer wanted; returns the dropped keys."""
        with self._cond:
            dropped = {k for k in self._q if k not in keys}
            if dropped:
                self._q = deque(k for k in self._q if k in keys)
                self._set -= dropped
            return dropped

    def stop(self) -> None:
        with self._cond:
            self._stop_flag = True
            self._cond.notify_all()

    def run(self) -> None:
        while True:
            with self._cond:
                while not self._q and not self._stop_flag:
                    self._cond.wait()
                if self._stop_flag:
                    return
                key = self._q.pop()  # newest first: what the user is looking at now
                self._set.discard(key)
            try:
                self.results.put((key, self.reader.tile(*key), None))
            except Exception as exc:  # report, never die silently
                self.results.put((key, None, exc))


class TileProvider:
    available = True

    def __init__(self, reader: MbtilesReader, decode: Callable[[bytes], Any], cache_size: int = 96,
                 log: Callable[[str, str], None] = lambda msg, level="INFO": None) -> None:
        self.reader, self.decode, self.cache_size, self.log = reader, decode, cache_size, log
        self.name, self.attribution, self.demo = reader.name, reader.attribution, reader.is_demo
        self.minzoom, self.maxzoom = reader.minzoom, reader.maxzoom
        self.error = ""
        self.tiles = reader.count()
        self._cache: OrderedDict = OrderedDict()
        self._requested: set = set()
        self._visible: set = set()
        self.stats = {"loaded": 0, "missing": 0, "pending": 0, "errors": 0}
        self._loader = _Loader(reader)
        self._loader.start()

    def begin_frame(self, keys: Iterable) -> None:
        """Declare the tiles on screen: cancels stale requests and protects these from eviction."""
        self._visible = set(keys)
        self._requested -= self._loader.keep_only(self._visible)  # queued-but-no-longer-visible requests are cancelled

    def get(self, z: int, x: int, y: int):
        """Surface if loaded, MISSING if the offline map has no such tile, None while still loading."""
        key = (z, x, y)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        if not (self.minzoom <= z <= self.maxzoom) or not (0 <= x < (1 << z)) or not (0 <= y < (1 << z)):
            return MISSING
        if key not in self._requested:
            self._requested.add(key)
            self._loader.request(key)
        return None

    def pump(self, max_decode: int = 2) -> int:
        """Decode up to max_decode finished tiles. Call once per frame from the UI thread."""
        decoded = 0
        while decoded < max_decode:
            try:
                key, data, err = self._loader.results.get_nowait()
            except queue.Empty:
                break
            self._requested.discard(key)
            if err is not None:
                self._fail(key, f"read error: {err}")
            elif data is None:
                self._put(key, MISSING)
                self.stats["missing"] += 1
            else:
                try:
                    self._put(key, self.decode(data))
                    self.stats["loaded"] += 1
                except Exception as exc:
                    self._fail(key, f"cannot decode tile: {exc}")
                decoded += 1
        self.stats["pending"] = len(self._requested)
        return decoded

    def _fail(self, key: tuple, why: str) -> None:
        self.stats["errors"] += 1
        self._put(key, MISSING)
        if self.stats["errors"] <= 5:
            self.log(f"Map tile {key[0]}/{key[1]}/{key[2]}: {why}", "ERROR")
        elif self.stats["errors"] == 6:
            self.log("Map: further tile errors are counted but not logged", "ERROR")

    def _put(self, key: tuple, value: Any) -> None:
        self._cache[key] = value
        self._cache.move_to_end(key)
        while len(self._cache) > self.cache_size:
            for old in self._cache:
                if old not in self._visible:
                    del self._cache[old]
                    break
            else:
                break

    def summary(self) -> str:
        return f"{self.name} \u00b7 z{self.minzoom}-{self.maxzoom} \u00b7 {self.tiles:,} tiles"

    def close(self) -> None:
        self._loader.stop()
        try:
            self.reader.close()
        except Exception:
            pass


def open_provider(candidates: list, decode: Callable[[bytes], Any], log: Callable[[str, str], None] = lambda m, l="INFO": None):
    """Use the first candidate path that is a valid MBTiles. Later candidates are fallbacks and are announced."""
    errors: list[str] = []
    for i, path in enumerate(candidates):
        try:
            reader = MbtilesReader(path)
        except MbtilesError as exc:
            errors.append(str(exc))
            continue
        prov = TileProvider(reader, decode, log=log)
        if i > 0:
            log(f"Preferred map not available ({errors[0]}); using {Path(path).name}" + (" - DEMO GRID, NOT MAP DATA" if prov.demo else ""), "WARN")
        else:
            log(f"Map loaded: {prov.summary()}")
        return prov
    reason = errors[0] if errors else "no map configured"
    log(f"No offline map: {reason}. Build one with map_builder (see docs/MAPS.md).", "WARN")
    return NoMap(reason)
