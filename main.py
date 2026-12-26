"""ESP32 LoRa GPS Messenger simulator.

Default:   starts the web controller, opens two native 320x240 pygame node windows, opens the browser.
--node a   run a single node window only (used internally; handy for debugging).
--hub-only start only the controller (launch node windows from its page).
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser(description="ESP32 LoRa GPS Messenger simulator")
    ap.add_argument("--node", choices=("a", "b"), help="run one node window")
    ap.add_argument("--hub", default=None, help="controller URL for --node (e.g. http://127.0.0.1:8765)")
    ap.add_argument("--hub-only", action="store_true", help="start the controller without node windows")
    ap.add_argument("--port", type=int, default=8765, help="controller port (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--seed", type=int, default=None, help="seed for the radio channel RNG (repeatable loss/noise)")
    ap.add_argument("--scale", type=float, default=1.0, help="node window scale (default 1.0 = 320x240)")
    ap.add_argument("--frames", type=int, default=None, help="--node: exit after N frames (smoke testing)")
    args = ap.parse_args()

    (ROOT / "data").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(ROOT / "data" / "simulator.log", encoding="utf-8")])
    try:
        from tools.provision import provision_dev
        provision_dev(ROOT)  # creates a random development keyset on the very first run (never overwrites)
    except Exception as exc:  # the nodes then report 'encryption unavailable' instead of sending anything
        print(f"WARNING: could not provision a development keyset: {exc}")
    if args.node:
        try:
            import pygame  # noqa: F401
        except ImportError:
            print("pygame is not installed. Run run.bat, or: pip install -r requirements.txt")
            return 1
        from simulator.node_app import run_node
        return run_node(ROOT, args.node, args.hub, args.scale, args.frames)
    from simulator.hub import serve
    return serve(ROOT, args.port, not args.no_browser, spawn=not args.hub_only, scale=args.scale, seed=args.seed)


if __name__ == "__main__":
    sys.exit(main())
