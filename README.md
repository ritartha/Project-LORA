# ESP32 LoRa GPS Messenger – Desktop Simulator

Windows desktop simulator of two handheld ESP32 LoRa GPS messengers (Alpha / NODE_01, Bravo / NODE_02).
Each device renders at exactly **320 × 240** logical pixels (the ILI9341 resolution) and is scaled up on the desktop.

**Current status: Phase 6 of 8 – AES-256-GCM encrypted radio protocol.** See "Status" below. Protocol spec: `docs/PROTOCOL.md`.

## Install and run (Windows 11)

1. Install Python 3.10+ from python.org (tick *Add python.exe to PATH*).
2. Double-click `run.bat`. It creates `.venv`, installs `pygame`, and starts the simulator.
   Manual alternative:
   ```
   py -3 -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   python main.py
   ```
3. Tests: double-click `run_tests.bat` (or `python -m unittest discover -s tests -t . -v`).
   `test_geo`, `test_state` and `test_hub` need no pygame. `test_ui_smoke` uses pygame headlessly (SDL dummy driver) and is skipped if it is missing.


## How it runs

`run.bat` (or `python main.py`) starts:

* **Two native pygame windows, 320 × 240 pixels each** – Node A (Alpha) and Node B (Bravo). Each is its own process with its own state and `data/node_x/` folder.
* **A web controller** at `http://127.0.0.1:8765/` (opened automatically, local machine only) – toggles radio / GPS / charging per node, battery slider, jump-to-screen, restart/reset, pause, demo buttons, and the merged developer console. If you close a node window, press **Launch window** on the page to reopen it.

Nodes talk to the controller over local HTTP (status + log up, commands down), so a node window also runs fine on its own:
`python main.py --node a` (no controller). The same hub will carry the shared virtual LoRa channel in Phase 2.

Options: `--hub-only` (controller only), `--port 8800`, `--no-browser`, `--scale 2` (bigger node windows; default 1 = true 320×240).

## Using the simulator

* In a node window: click/drag with the mouse = touchscreen; the physical keyboard also types into the chat field / name editor. Bottom bar: Home / Map / Chat / Settings.
* **Map**: drag to pan, wheel or +/- to zoom (z5–13), chips: Me / Peer / Both.
* **Chat**: tap the field to open the on-screen keyboard (a physical keyboard also works for the focused device). 150-character limit.
* **Settings**: tap name to edit; sliders (drag), toggle and checkbox are live; brightness really dims the display. Node ID and radio parameters are locked.
* Settings are saved per node in `data/node_a/config.json` and `data/node_b/config.json` (seeded from `config/`).
  Delete the `data/node_*` folder or press *Reset all nodes* to restore defaults.
* Controller page: console of events from both nodes, per-node Radio/GPS/Charging toggles, restart, global pause/reset.
  Buttons starting with **Demo** inject fake data so the UI can be exercised; they are logged as `DEMO` and are *not* radio traffic.

## GPS, routes and location beacons (Phase 3)

* **Each node has its own GPS.** Default: a simulated receiver driving a predefined route in Odisha – Node A loops around Bhubaneswar (30 km/h), Node B drives back and forth on the Cuttack road (40 km/h). Routes live in `config/routes.json` (`waypoints`, `repeat`: `loop` | `pingpong` | `once`, `speed_kmh`); add your own and select it per node in `config/node_*.json` (`gps.route`).
* **Simulated receiver features:** manual position, heading drift, route playback, configurable speed, satellites, HDOP, altitude, position noise (`noise_m` × HDOP), refresh every *GPS update interval* (Settings), cold-start time-to-first-fix after switching GPS off/on (`ttff_s`) and a shorter re-acquire after signal loss. UTC timestamps. **With no fix there are no coordinates at all** – the UI shows "No fix" and no beacon is sent. The node keeps moving physically while the receiver has no fix.
* **Controller → GPS row per node:** mode (stationary / route / heading), route, speed, *GPS signal lost* toggle, *Set position* (lat/lon) and *Send beacon now*. The older *GPS ON/OFF* button powers the receiver off (cold start on return).
* **Location beacons:** every 60 s by default (Settings → *Location beacon*: 15 s … 5 min), first one 5 s after a fix. One-shot `LOCATION` packets: no ACK, no retransmission, independent of text messages. Receivers ignore beacons from unknown senders, out-of-date timestamps, duplicates and invalid coordinates.
* **Peer tracking:** the peer's position, age, RSSI/SNR, distance and bearing come from received packets. "Peer lost" (status + optional Discord alert) triggers after 2.5 missed beacon intervals.
* **Map:** follows your node (chip *Me*), can follow the peer or fit both; dragging stops following. Breadcrumb tracks for both nodes; your speed is shown. Tiles come from the offline map (Phase 4, below).
* **Distance-aware radio:** the shared channel computes RSSI from the *true* node separation (22 dBm, 866 MHz free-space loss + path-loss exponent 2.7) minus extra loss from the *signal quality* slider (100 = ideal). SNR is relative to a −117 dBm noise floor; below −12.5 dB (SF9) nothing is demodulated. Roughly: strong at ≤ 1 km, working at ~20 km (the Bhubaneswar–Cuttack route), dead beyond ~40–50 km.
* **Real receiver / recorded data:** `gps.source` can be `"nmea_serial"` (`"port": "COM5"`, `"baud": 9600`; run `pip install pyserial`) or `"nmea_file"` (`"file": "path/to/log.nmea"`, replayed in a loop). The NMEA parser handles GGA, RMC, GSA and VTG with checksum validation and fix ageing. Not tested against a physical NEO-M8N – no hardware yet.
* `gps_interval_s` now defaults to 1 s in the node configs (it controls how often the receiver reports; old copies with 10 s still work but make the map jump).

## Offline maps (Phase 4)

* The Map screen draws **offline MBTiles** (OpenStreetMap-style raster tiles, EPSG:3857, 256 px, z5-13 for Odisha). Tiles load on a background thread and are decoded two per frame, so panning never stalls the window; missing/loading/unreadable tiles get honest placeholders. **No online fallback exists.** Zoom limits follow the map file.
* **Out of the box** you get `maps/desktop/demo.mbtiles`: a lat/lon grid (z5-10) clearly stamped "DEMO NOT OSM DATA", used to test the engine and marker alignment. The Map shows a warning tag while it is in use.
* **Real Odisha map:** build it with the scripts in `map_builder/` (Geofabrik India PBF + OSM boundary -> GDAL clip -> QGIS render -> MBTiles), then `export_esp32` makes the SD-card package and `verify_tiles` checks any tile folder or MBTiles. Full guide: **`docs/MAPS.md`**. I could not run QGIS/GDAL/the downloads myself, so try the quick test (`--zoom-max 9`) first.
* The controller page shows which map each node is using and how many tiles it has loaded.

## Encryption (Phase 6)

* Every radio packet is **AES-256-GCM** (`cryptography` library): the header is authenticated, the payload encrypted, 16-byte tag. Modified, forged, truncated or mis-addressed packets are rejected and counted; replayed packets are rejected by a persisted sliding window. The packet inspector now shows what an eavesdropper sees: ciphertext.
* **Keys**: nothing is hard-coded. The first `run.bat` creates a random **development key** (`data/keys/dev_keyset.json`, shown as `DEV` in Settings and the log) plus per-node message counters. Real keys come from `python -m tools.provision`; see `docs/SECURITY.md`.
* **Nonce** = sender UID (4 B) | counter high (4 B, 0) | message id (4 B); counter blocks are reserved on disk before use. If a node's counter is **missing, damaged or belongs to another key** it refuses to operate (red lock, "ENCRYPTION UNAVAILABLE", nothing sent, everything received is dropped) until you run `python -m tools.provision --new-key` - it never restarts at 1 and never falls back to plaintext.
* Controller: key id, authentication failures and replays rejected per node; **Replay selected packet** in the inspector re-injects a captured packet like an attacker (inside the window it is a harmless duplicate; far outside it is rejected without an ACK).
* Spec and test vectors: `docs/PROTOCOL.md`, `tests/vectors/crypto_vectors.json`. Limits (shared key, visible metadata, Discord forwarding, no encryption at rest): `docs/SECURITY.md`.
* **Upgrading from Phase 5**: the packet format changed (v2); both nodes must run Phase 6. Use a fresh folder, or keep your `data/` - the launcher issues a new random key and fresh counters when no keyset exists (chat history is kept).

## Storage and restart recovery (Phase 5)

* **Chat history** is saved in each node's `data/node_x/chat.db` (SQLite) the moment a message is sent, received or its status changes. After a restart the conversation, unread badge, delivery states and the peer's last position are back.
* **Messages that were still being sent resume**: the identical packet is retransmitted (same id, same bytes) and the receiver shows it only once, even if it had already got it. **Failed messages keep their Retry button** across restarts. Duplicate detection itself is remembered across restarts too.
* **GPS log**: `data/node_x/logs/YYYY-MM-DD.csv` with the specified 12 columns - own position every 10 s (only with a valid fix), peer positions whenever a beacon arrives, blanks for unavailable fields, buffered writes (30 s) with `fsync`. Controller page: *Download GPS log (CSV)* and *Clear chat history*; on the device: Settings -> *Clear chat history* (tap twice).
* A damaged database is quarantined (`chat.db.corrupt-...`), never deleted; if storage cannot be opened the node keeps running from RAM and says so.
* Details, schema and guarantees: **`docs/STORAGE.md`**.

## Status

### Phase 6 - implemented
AES-256-GCM protocol v2 (header as AAD), documented 12-byte nonce, persistent key-bound counter with block reservation and loss detection, per-sender persisted replay window, keyset format and `tools.provision` (dev key auto-created, `--new-key`, `--status`, `--show-key`), blocked mode with visible warnings, safe manual retry for very old ids, attacker-replay tool, pinned test vectors. 230+ tests (single-bit tamper tests over every header, ciphertext and tag byte; replay, counter-loss, key-change and eavesdropper scenarios).

### Phase 5 - implemented
`storage/` (file-system seam, SQLite open/migrate/quarantine, chat store, CSV logger), write-through chat persistence, in-flight/failed message recovery, persisted duplicate memory and peer position, buffered CSV GPS logging with retry on write failure, log download and chat clearing. 193 tests, including restart scenarios (resume mid-send, retry after restart, duplicate after receiver restart, damaged database, full-disk style write failures).

### Phase 4 - implemented (still in place)
MBTiles reader (TMS->XYZ), asynchronous tile provider (background reads, per-frame decode budget, bounded LRU cache, stale-request cancellation, error counting), map screen integration with attribution, demo tile set, ESP32 exporter and verifier (CRC/dimension/coverage/coordinate checks, standard library only), resumable MD5-checked Geofabrik download, boundary download with sanity checks, GDAL extraction, QGIS style + tile rendering + metadata fix-up, provenance manifest. 

### Phase 3 – implemented (still in place)
Simulated GPS (manual / heading / waypoint routes / signal loss / TTFF / noise), NMEA parser + serial and file sources, LOCATION beacons with peer tracking, distance-aware radio, follow-me map with tracks, controller GPS controls, new Settings rows (*GPS source*, *Location beacon*). Hub tests, protocol tests and end-to-end tests cover beacons, no-fix handling, stale/foreign/invalid positions, duplicates, loss without retransmission and range limits.

### Phase 2 – implemented (still in place)
Two-way messaging over the shared virtual LoRa channel: protocol v1, ACKs, retries with identical bytes, duplicate detection, honest Sending → Retry n/3 → Delivered/Failed status, channel airtime/half-duplex/loss/delay/injection, packet inspector. See `docs/PROTOCOL.md`.

### Known limitations
* **Map tiles of real OSM data have not been generated by me** (no QGIS/GDAL/network in my environment) - the builder scripts are tested for logic only. The sea is not filled (OSM has only the coastline line).
* Encryption uses one shared key for the whole network and does not hide who talks to whom and when (see `docs/SECURITY.md`); data on disk is not encrypted.
* Discord's alert queue is still RAM-only. A crash can lose up to 30 s of buffered GPS-log rows (chat is written immediately). See `docs/STORAGE.md`.
* Altitude, speed and course are simulated but are not sent in beacons (the payload carries latitude, longitude, UTC and satellite count as specified).
* The NMEA/serial path is unit-tested with sample sentences and file replay only.

### Phase 1 (done)
UI framework, theme, four screens, per-node windows, web controller, Wi-Fi state, Discord alerts.

### Not started
Phases 7-8: fault-test sweep and performance, ESP32 migration pack (protocol/test vectors/LVGL notes).

## Layout

```
main.py                 entry point
tools/                  key provisioning (python -m tools.provision)
storage/                SQLite chat store, CSV GPS logger, file-system seam
mapengine/              MBTiles reader + asynchronous tile provider (no pygame)
map_builder/            download / extract / render / export / verify tools for the Odisha map (independent of the app)
maps/                   desktop/ (MBTiles), esp32/ (SD package), source/ (OSM downloads)
communication/          packet codec, protocol engine, cipher seam, radio interface + virtual radio
core/                   geo math, state model (no UI), message manager, event log, Discord notifier
ui/                     theme, 320x240 Display, DeviceUI shell, screens/, components/
simulator/              VirtualNode, node_app.py (pygame window + hub link), hub.py (controller + channel host), radio_channel.py
config/                 node templates      data/   per-node runtime data
tests/                  unittest suite
```

Hardware seams to be added in later phases: Display (ui/display.py) → ILI9341/LVGL; transport, GPS, storage, battery drivers.

## Design decisions recorded for later phases
* Nonce (Phase 6): 12 bytes = 4-byte sender ID ‖ 8-byte persistent big-endian counter; counter ranges reserved on disk before use.
* Map tiles at z5–13 for Odisha are large; the tile builder will be scripts you run locally with QGIS/GDAL.
* Map attribution "© OpenStreetMap contributors" will be shown once real tiles exist.
