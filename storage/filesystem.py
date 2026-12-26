"""File-system seam. The desktop uses LocalFileSystem; the ESP32 will provide a FAT32 microSD implementation.

All paths are relative to the storage root and use '/' separators."""
from __future__ import annotations

import os
import shutil
from abc import ABC, abstractmethod
from pathlib import Path


class FileSystem(ABC):
    @abstractmethod
    def makedirs(self, rel: str) -> None: ...
    @abstractmethod
    def exists(self, rel: str) -> bool: ...
    @abstractmethod
    def size(self, rel: str) -> int: ...
    @abstractmethod
    def append_text(self, rel: str, text: str) -> None:
        """Append and make the data durable (flush + fsync) before returning. Raises OSError on failure."""
    @abstractmethod
    def read_text(self, rel: str) -> str: ...
    @abstractmethod
    def listdir(self, rel: str) -> list[str]: ...
    @abstractmethod
    def free_bytes(self) -> int: ...


class LocalFileSystem(FileSystem):
    def __init__(self, root) -> None:
        self.root = Path(root)

    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root.resolve() not in p.parents and p != self.root.resolve():
            raise ValueError(f"path escapes the storage root: {rel}")
        return p

    def makedirs(self, rel: str) -> None:
        self.path(rel).mkdir(parents=True, exist_ok=True)

    def exists(self, rel: str) -> bool:
        return self.path(rel).exists()

    def size(self, rel: str) -> int:
        return self.path(rel).stat().st_size

    def append_text(self, rel: str, text: str) -> None:
        p = self.path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8", newline="") as fh:  # newline="" keeps '\n' as written (same bytes on every OS)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())

    def read_text(self, rel: str) -> str:
        return self.path(rel).read_text(encoding="utf-8")

    def listdir(self, rel: str) -> list[str]:
        p = self.path(rel)
        return sorted(x.name for x in p.iterdir()) if p.is_dir() else []

    def free_bytes(self) -> int:
        self.root.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(self.root).free
