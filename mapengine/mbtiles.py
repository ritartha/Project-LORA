"""Read-only MBTiles access (SQLite). MBTiles stores rows in TMS order; callers use XYZ (y from the top)."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Optional


class MbtilesError(Exception):
    pass


class MbtilesReader:
    def __init__(self, path) -> None:
        p = Path(path)
        if not p.is_file():
            raise MbtilesError(f"{p} not found")
        self.path = p
        try:
            self._db = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False)
            self.metadata = dict(self._db.execute("SELECT name, value FROM metadata").fetchall())
            self._db.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles LIMIT 1").fetchall()
        except sqlite3.Error as exc:
            raise MbtilesError(f"{p.name} is not a valid MBTiles database ({exc})") from exc
        self._lock = threading.Lock()
        self.format = self.metadata.get("format", "png").lower()
        if self.format not in ("png", "jpg", "jpeg"):
            raise MbtilesError(f"unsupported tile format {self.format!r}")
        try:
            self.minzoom = int(self.metadata["minzoom"])
            self.maxzoom = int(self.metadata["maxzoom"])
        except (KeyError, ValueError):
            row = self._db.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
            if row[0] is None:
                raise MbtilesError("MBTiles contains no tiles")
            self.minzoom, self.maxzoom = int(row[0]), int(row[1])
        self.bounds: Optional[tuple[float, float, float, float]] = None
        try:
            w, s, e, n = (float(v) for v in self.metadata["bounds"].split(","))
            self.bounds = (w, s, e, n)
        except (KeyError, ValueError):
            pass

    @property
    def name(self) -> str:
        return self.metadata.get("name", self.path.stem)

    @property
    def attribution(self) -> str:
        return self.metadata.get("attribution", "")

    @property
    def is_demo(self) -> bool:
        return self.metadata.get("demo") == "1"

    def tile(self, z: int, x: int, y: int) -> Optional[bytes]:
        """Tile bytes for XYZ coordinates, or None when the tile is not in the database."""
        if not (0 <= z <= 24) or not (0 <= x < (1 << z)) or not (0 <= y < (1 << z)):
            return None
        row_tms = (1 << z) - 1 - y
        with self._lock:
            row = self._db.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?", (z, x, row_tms)).fetchone()
        return bytes(row[0]) if row else None

    def count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM tiles").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()
