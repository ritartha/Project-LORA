"""Key provisioning for the simulator (and the format real devices will use).

  python -m tools.provision --dev        create the development keyset if none exists (safe to run any time; the launcher does)
  python -m tools.provision --status     show key id, dev/real, and each node's counter state
  python -m tools.provision --new-key    replace the key: new random key, counters restart, old key is gone (close the node windows first)
  python -m tools.provision --show-key   print the key (base64) - for loading it into real hardware; keep it secret

The key is random (secrets.token_bytes); nothing is hard-coded. Counters are initialised ONLY when a new key is created -
a counter file that goes missing later is never recreated automatically, because ids may already have been used."""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from pathlib import Path

from communication.counter import MessageCounter
from communication.keystore import KeysetError, KeySet, generate, load_keyset, save_keyset

ROOT = Path(__file__).resolve().parents[1]


def devices_from_config(root: Path) -> list[tuple[int, str]]:
    out = []
    for f in sorted((Path(root) / "config").glob("node_*.json")):
        cfg = json.loads(f.read_text(encoding="utf-8"))
        out.append((int(cfg["address"]), f.stem))
    if len(out) < 2:
        raise KeysetError("config/node_*.json must define at least two nodes with an address")
    return out


def dev_keyset_path(root: Path) -> Path:
    return Path(root) / "data" / "keys" / "dev_keyset.json"


class _Lock:
    """Tiny cross-process lock so two simulator processes cannot provision at the same moment."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        end = time.time() + 8
        while True:
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 30:
                        self.path.unlink()  # stale lock from a crashed process
                        continue
                except OSError:
                    pass
                if time.time() > end:
                    raise KeysetError("another process is provisioning keys (lock timeout)")
                time.sleep(0.05)

    def __exit__(self, *exc) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


def _issue(root: Path, ks: KeySet, overwrite: bool) -> None:
    save_keyset(dev_keyset_path(root), ks, overwrite=overwrite)
    for address, d in ks.devices.items():
        MessageCounter.initialize(Path(root) / "data" / d.node / "counter.json", ks.key_id)


def provision_dev(root: Path = ROOT) -> KeySet:
    """Return the development keyset, creating it (random key + fresh counters) only if it does not exist yet."""
    root = Path(root)
    path = dev_keyset_path(root)
    with _Lock(path.with_name(".lock")):
        if path.exists():
            return load_keyset(path)
        ks = generate(devices_from_config(root), dev=True)
        _issue(root, ks, overwrite=False)
        return ks


def new_key(root: Path = ROOT) -> KeySet:
    root = Path(root)
    with _Lock(dev_keyset_path(root).with_name(".lock")):
        ks = generate(devices_from_config(root), dev=True)
        _issue(root, ks, overwrite=True)
        return ks


def status(root: Path = ROOT) -> str:
    root = Path(root)
    path = dev_keyset_path(root)
    if not path.exists():
        return "No development keyset yet. Run: python -m tools.provision --dev"
    ks = load_keyset(path)
    lines = [f"Keyset {path}", f"  key id {ks.key_id}   {'DEVELOPMENT key (simulator only)' if ks.dev else 'production key'}   created {ks.created}"]
    for address, d in sorted(ks.devices.items()):
        cf = root / "data" / d.node / "counter.json"
        try:
            c = json.loads(cf.read_text(encoding="utf-8"))
            ok = "ok" if c.get("key_id") == ks.key_id else f"BELONGS TO KEY {c.get('key_id')} - node will refuse to send"
            lines.append(f"  {d.node} (address {address}, uid {d.uid:08x}): counter reserved up to {c.get('reserved')} - {ok}")
        except (OSError, ValueError):
            lines.append(f"  {d.node} (address {address}, uid {d.uid:08x}): COUNTER MISSING/DAMAGED - node will refuse to send; run --new-key")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dev", action="store_true")
    g.add_argument("--status", action="store_true")
    g.add_argument("--new-key", action="store_true")
    g.add_argument("--show-key", action="store_true")
    ap.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args(argv)
    root = Path(a.root)
    try:
        if a.dev:
            existed = dev_keyset_path(root).exists()
            ks = provision_dev(root)
            print(("Development keyset already present" if existed else "Created a new random development keyset") + f" (key id {ks.key_id}).")
        elif a.status:
            print(status(root))
        elif a.new_key:
            if not a.yes and input("Replace the key? Close the node windows first. Counters restart under the new key. [y/N] ").strip().lower() != "y":
                print("Cancelled.")
                return 1
            ks = new_key(root)
            print(f"New random key issued (key id {ks.key_id}). Restart the node windows.")
        else:
            path = dev_keyset_path(root)
            if not path.exists():
                print("No keyset yet. Run: python -m tools.provision --dev")
                return 1
            if not a.yes and input("This prints the secret key. Anyone who sees it can read and forge your messages. Continue? [y/N] ").strip().lower() != "y":
                return 1
            print(base64.b64encode(load_keyset(path).key).decode())
    except (KeysetError, OSError) as exc:
        print(f"ERROR: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
