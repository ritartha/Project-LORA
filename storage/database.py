"""SQLite open/migrate/recover. A damaged database is quarantined (renamed), never silently deleted."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Callable, Optional


class DatabaseError(Exception):
    pass


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)  # autocommit; transactions are explicit
    conn.execute("PRAGMA synchronous=FULL")      # a handheld can lose power at any moment
    conn.execute("PRAGMA journal_mode=DELETE")   # plain rollback journal: works on FAT32 and is easy to port
    return conn


def open_database(path, migrations: dict[int, str], log: Callable[[str, str], None] = lambda m, l="INFO": None) -> tuple[sqlite3.Connection, Optional[Path]]:
    """Open `path`, creating/upgrading the schema. Returns (connection, quarantined_file_or_None).
    migrations maps target schema version -> SQL script; versions must be 1..N without gaps."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    latest = max(migrations)
    quarantined: Optional[Path] = None
    for attempt in (1, 2):
        try:
            conn = _connect(path)
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("quick_check failed")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            break
        except sqlite3.DatabaseError as exc:
            try:
                conn.close()
            except Exception:
                pass
            if attempt == 2:
                raise DatabaseError(f"cannot create a usable database at {path}: {exc}") from exc
            quarantined = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
            path.rename(quarantined)
            log(f"{path.name} is damaged ({exc}); moved to {quarantined.name} and starting a new one", "ERROR")
    if version > latest:
        conn.close()
        raise DatabaseError(f"{path.name} was written by a newer version (schema {version} > {latest}); not touching it")
    for v in range(version + 1, latest + 1):
        try:
            conn.execute("BEGIN")
            for stmt in [s.strip() for s in migrations[v].split(";") if s.strip()]:
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version={v}")
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            conn.execute("ROLLBACK")
            conn.close()
            raise DatabaseError(f"schema upgrade to v{v} failed: {exc}") from exc
        log(f"{path.name}: schema upgraded to v{v}", "INFO")
    return conn, quarantined
