"""Key provisioning data: one shared AES-256 key plus the identity of every device that may use it.

No key is ever embedded in the source. A keyset is either generated randomly for development
(`dev: true`, simulator only - firmware must refuse dev keysets) or by `tools.provision` for real devices.

File format (JSON):
  {"format": 1, "dev": false, "key_b64": "<32 bytes>", "created": "...",
   "devices": {"1": {"uid": 305419896, "node": "node_a"}, "2": {...}}}
`uid` is the 32-bit sender identifier used in the GCM nonce; it must be unique per device within a key."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

KEY_LEN = 32


class KeysetError(Exception):
    pass


@dataclass(frozen=True)
class Device:
    address: int
    uid: int
    node: str


class KeySet:
    def __init__(self, key: bytes, devices: dict[int, Device], dev: bool, created: str = "") -> None:
        if len(key) != KEY_LEN:
            raise KeysetError(f"key must be {KEY_LEN} bytes (AES-256), got {len(key)}")
        if len(set(key)) < 8:
            raise KeysetError("key looks like a placeholder (too little variety); generate a real one with tools.provision")
        uids = [d.uid for d in devices.values()]
        if len(devices) < 2:
            raise KeysetError("a keyset needs at least two devices")
        if len(set(uids)) != len(uids):
            raise KeysetError("two devices share a sender UID - that would reuse nonces")
        for a, d in devices.items():
            if not (1 <= a <= 0xFFFE) or a != d.address or not (1 <= d.uid <= 0xFFFFFFFF):
                raise KeysetError(f"invalid device entry for address {a}")
        self.key, self.devices, self.dev, self.created = bytes(key), dict(devices), bool(dev), created

    @property
    def key_id(self) -> str:
        """Short public fingerprint (identifies the key in logs and ties counters/replay state to it; not the key)."""
        return hashlib.sha256(b"lora-messenger-key-id\x00" + self.key).hexdigest()[:8]

    def uid_of(self, address: int) -> int:
        try:
            return self.devices[address].uid
        except KeyError:
            raise KeyError(f"no device with address {address} in this keyset") from None

    def node_of(self, address: int) -> str:
        return self.devices[address].node

    def to_json(self) -> str:
        return json.dumps({"format": 1, "dev": self.dev, "key_b64": base64.b64encode(self.key).decode(), "created": self.created,
                           "devices": {str(a): {"uid": d.uid, "node": d.node} for a, d in sorted(self.devices.items())}}, indent=2)


def generate(devices: list[tuple[int, str]], dev: bool, rng: Callable[[int], bytes] = secrets.token_bytes) -> KeySet:
    """New random keyset. `devices` = [(address, node_name), ...]."""
    key = rng(KEY_LEN)
    uids: set[int] = set()
    out: dict[int, Device] = {}
    for address, node in devices:
        while True:
            uid = int.from_bytes(rng(4), "big")
            if uid and uid not in uids:
                break
        uids.add(uid)
        out[address] = Device(address, uid, node)
    return KeySet(key, out, dev, datetime.now(timezone.utc).isoformat(timespec="seconds"))


def save_keyset(path, ks: KeySet, overwrite: bool = False) -> None:
    path = Path(path)
    if path.exists() and not overwrite:
        raise KeysetError(f"{path} already exists; refusing to overwrite a key")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(ks.to_json())
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.chmod(tmp, 0o600)  # owner-only where the OS supports it
    except OSError:
        pass
    os.replace(tmp, path)


def load_keyset(path) -> KeySet:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if raw.get("format") != 1:
            raise KeysetError(f"unsupported keyset format {raw.get('format')!r}")
        devices = {int(a): Device(int(a), int(d["uid"]), str(d["node"])) for a, d in raw["devices"].items()}
        return KeySet(base64.b64decode(raw["key_b64"], validate=True), devices, bool(raw.get("dev", False)), str(raw.get("created", "")))
    except KeysetError:
        raise
    except FileNotFoundError:
        raise KeysetError(f"keyset {path} not found") from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise KeysetError(f"keyset {path} is unreadable or invalid ({exc.__class__.__name__})") from None


def find_keyset_path(root: Path, node_dir: Path) -> Optional[Path]:
    """Where a node looks for its keys: $LORA_KEYSET, then <node data>/keyset.json (real provisioning),
    then data/keys/dev_keyset.json (simulator development key)."""
    env = os.environ.get("LORA_KEYSET")
    for cand in ([Path(env)] if env else []) + [Path(node_dir) / "keyset.json", Path(root) / "data" / "keys" / "dev_keyset.json"]:
        if cand.is_file():
            return cand
    return None
