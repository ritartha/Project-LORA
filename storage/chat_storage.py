"""Chat persistence: messages (with the packet bytes of undelivered ones), duplicate-detection memory, last peer position."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Callable, Optional

from .database import open_database

MIGRATIONS = {1: """
CREATE TABLE messages (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  direction TEXT NOT NULL CHECK (direction IN ('in','out')),
  msg_id    INTEGER NOT NULL,
  peer      INTEGER NOT NULL,
  sender    TEXT NOT NULL,
  text      TEXT NOT NULL,
  ts        REAL NOT NULL,
  status    TEXT NOT NULL,
  retries   INTEGER NOT NULL DEFAULT 0,
  rssi      REAL,
  snr       REAL,
  read      INTEGER NOT NULL DEFAULT 1,
  frame     BLOB
);
CREATE UNIQUE INDEX idx_out_msg_id ON messages (msg_id) WHERE direction = 'out';
CREATE INDEX idx_messages_ts ON messages (ts);
CREATE TABLE seen (src INTEGER NOT NULL, msg_id INTEGER NOT NULL, ts REAL NOT NULL, PRIMARY KEY (src, msg_id));
CREATE TABLE peers (
  address INTEGER PRIMARY KEY, name TEXT, lat REAL, lon REAL, pos_utc INTEGER, sats INTEGER,
  last_seen REAL, rssi REAL, snr REAL
)
""", 2: """
DROP TABLE seen;
CREATE TABLE replay (
  key_id  TEXT NOT NULL,
  src     INTEGER NOT NULL,
  highest INTEGER NOT NULL,
  bitmap  TEXT NOT NULL,
  PRIMARY KEY (key_id, src)
)
"""}


class ChatStorage:
    def __init__(self, path, log: Callable[[str, str], None] = lambda m, l="INFO": None, max_messages: int = 2000) -> None:
        self.path, self.log, self.max_messages = Path(path), log, max_messages
        self.conn, self.quarantined = open_database(self.path, MIGRATIONS, log)
        self._adds = 0

    # ---- messages ------------------------------------------------------
    def add(self, direction: str, msg_id: int, peer: int, sender: str, text: str, ts: float, status: str, *,
            retries: int = 0, rssi: Optional[float] = None, snr: Optional[float] = None, read: bool = True,
            frame: Optional[bytes] = None) -> Optional[int]:
        try:
            cur = self.conn.execute("INSERT INTO messages (direction,msg_id,peer,sender,text,ts,status,retries,rssi,snr,read,frame) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (direction, msg_id, peer, sender, text, ts, status, retries, rssi, snr, int(read), frame))
        except sqlite3.IntegrityError as exc:
            self.log(f"Chat database refused message #{msg_id} ({direction}): {exc}", "ERROR")
            return None
        self._adds += 1
        if self._adds % 50 == 0:
            self.prune()
        return int(cur.lastrowid)

    def set_status(self, msg_id: int, status: str, retries: int) -> None:
        """Update an outgoing message. Delivered messages no longer need their packet bytes."""
        self.conn.execute("UPDATE messages SET status=?, retries=?, frame=CASE WHEN ?='delivered' THEN NULL ELSE frame END WHERE direction='out' AND msg_id=?",
                          (status, retries, status, msg_id))

    def mark_all_read(self) -> None:
        self.conn.execute("UPDATE messages SET read=1 WHERE read=0")

    def unread_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM messages WHERE direction='in' AND read=0").fetchone()[0])

    def load_recent(self, limit: int = 200) -> list[dict]:
        rows = self.conn.execute("SELECT id,direction,msg_id,peer,sender,text,ts,status,retries,rssi,snr,read FROM messages ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()
        keys = ("db_id", "direction", "msg_id", "peer", "sender", "text", "ts", "status", "retries", "rssi", "snr", "read")
        return [dict(zip(keys, r)) for r in reversed(rows)]

    def in_flight(self) -> list[tuple[int, bytes, int]]:
        """Outgoing messages that were still being sent: (msg_id, packet bytes, retries so far)."""
        return [(r[0], bytes(r[1]), r[2]) for r in self.conn.execute(
            "SELECT msg_id, frame, retries FROM messages WHERE direction='out' AND status IN ('sending','queued') AND frame IS NOT NULL ORDER BY ts")]

    def failed_with_frames(self, limit: int = 50) -> list[tuple[int, bytes]]:
        return [(r[0], bytes(r[1])) for r in self.conn.execute(
            "SELECT msg_id, frame FROM messages WHERE direction='out' AND status='failed' AND frame IS NOT NULL ORDER BY ts DESC LIMIT ?", (limit,))][::-1]

    def count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])

    def prune(self) -> int:
        """Keep only the newest max_messages rows (undelivered outgoing messages are never pruned)."""
        cur = self.conn.execute("DELETE FROM messages WHERE id IN (SELECT id FROM messages ORDER BY ts DESC, id DESC LIMIT -1 OFFSET ?) "
                                "AND NOT (direction='out' AND status IN ('sending','queued'))", (self.max_messages,))
        return cur.rowcount

    def clear_messages(self) -> None:
        self.conn.execute("DELETE FROM messages")

    # ---- replay protection state (per key and sender) --------------------
    def save_replay(self, key_id: str, src: int, highest: int, bitmap: int) -> None:
        self.conn.execute("INSERT OR REPLACE INTO replay (key_id,src,highest,bitmap) VALUES (?,?,?,?)", (key_id, src, highest, f"{bitmap:x}"))

    def load_replay(self, key_id: str) -> dict[int, tuple[int, int]]:
        """{sender: (highest id, bitmap)}. State of other keys is irrelevant and ignored."""
        return {r[0]: (r[1], int(r[2], 16)) for r in self.conn.execute("SELECT src, highest, bitmap FROM replay WHERE key_id=?", (key_id,))}

    def renumber_out(self, old_id: int, new_id: int, frame: Optional[bytes]) -> bool:
        """A failed message is being re-sent as a new packet: give the row its new id and packet bytes."""
        try:
            cur = self.conn.execute("UPDATE messages SET msg_id=?, status='sending', retries=0, frame=? WHERE direction='out' AND msg_id=?", (new_id, frame, old_id))
        except sqlite3.IntegrityError as exc:
            self.log(f"Could not renumber message #{old_id}: {exc}", "ERROR")
            return False
        return cur.rowcount == 1

    # ---- last known peer --------------------------------------------------
    def save_peer(self, address: int, name, lat, lon, pos_utc, sats, last_seen, rssi, snr) -> None:
        self.conn.execute("INSERT OR REPLACE INTO peers (address,name,lat,lon,pos_utc,sats,last_seen,rssi,snr) VALUES (?,?,?,?,?,?,?,?,?)",
                          (address, name, lat, lon, pos_utc, sats, last_seen, rssi, snr))

    def load_peer(self, address: int) -> Optional[dict]:
        r = self.conn.execute("SELECT name,lat,lon,pos_utc,sats,last_seen,rssi,snr FROM peers WHERE address=?", (address,)).fetchone()
        return dict(zip(("name", "lat", "lon", "pos_utc", "sats", "last_seen", "rssi", "snr"), r)) if r else None

    # ---- housekeeping --------------------------------------------------------
    def size_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass
