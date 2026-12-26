# Storage (Phase 5)

Every node keeps its own data folder (`data/node_a/`, `data/node_b/`); nothing is shared and nothing leaves the project directory.

```
data/node_a/
  config.json          settings (JSON, written atomically)
  chat.db              chat history, duplicate-detection memory, last known peer (SQLite)
  counter.json         message-id block reservation, bound to the key id (never reuses an id; see docs/SECURITY.md)
  secrets.json         optional Discord webhook (you create it; git-ignored)
  logs/2026-12-20.csv  GPS track, one file per UTC day (CSV)
```

## Chat database (`chat.db`)

| Table | Content |
|---|---|
| `messages` | direction, message id, peer address, sender name, text, time (UTC epoch), status, retries, RSSI/SNR, read flag, and the **packet bytes while a message is not yet delivered** |
| `replay` | per key and sender: highest accepted message id + 64-bit bitmap (the anti-replay window), so replays are still rejected after a restart |
| `peers` | last known peer position, name, last-heard time and signal |

* Schema versioning with `PRAGMA user_version` and ordered migrations; a database written by a *newer* version is refused and left untouched.
* `synchronous=FULL`, rollback journal: a committed message survives power loss.
* **A damaged file is never deleted**: it is renamed `chat.db.corrupt-<timestamp>`, an ERROR is logged, and a fresh database is started.
* If storage cannot be opened at all, the node keeps running from RAM and says so in the log (nothing is saved).
* Retention: the newest 2000 messages are kept (undelivered ones are never pruned); the last 200 are loaded into the chat screen. `config.json -> storage` changes both.

### What happens to a message across a restart

| State when the node stopped | After restart |
|---|---|
| received, unread | still unread (badge restored) |
| delivered | shown as delivered |
| sending (no ACK yet) | **resumed**: the identical packet (same id, same ciphertext) is retransmitted, keeping the retries already used. If the other side had already received it, it recognises the duplicate and only re-ACKs - the chat shows it once. |
| failed | still *Failed* with a working **Retry** button; after a restart the retry goes out as a new packet (new id), because the counter has skipped ahead and the old id may be outside the receiver's replay window |
| the peer's last position and signal | restored; "Peer lost" alerts are not triggered by a restart itself |

## GPS log (`logs/YYYY-MM-DD.csv`)

Columns: `utc_time,node_id,source,latitude,longitude,altitude_m,speed_kmh,satellites,hdop,rssi_dbm,snr_db,message_id`

* `utc_time` ISO-8601 UTC (`2026-12-20T10:00:00Z`); the file is chosen by this date, so files roll over at UTC midnight.
* **Own position** every 10 s (`gps_log_interval_s`), `source` = `gps_sim` or `gps_nmea`. **Only with a valid fix** - an invalid fix writes nothing. RSSI, SNR and message id are blank.
* **Peer position** whenever a valid `LOCATION` packet is accepted, `source` = `lora`, `node_id` = the peer. Altitude, speed and HDOP are not transmitted and stay blank; satellites come from the packet; RSSI/SNR/message id are from reception.
* Nothing is logged when *Location logging* is off in Settings. Numbers use `.` decimals, `\n` line ends and fixed precision (lat/lon 7 decimals).
* Rows are buffered and written every 30 s (`flush_interval_s`) and on shutdown/restart, with `fsync`. **A crash or power loss can lose up to 30 s of rows**; chat messages are written immediately.
* If a write fails (e.g. SD card out), the rows stay in memory (max 500, oldest dropped and counted) and are retried; the error is logged once and shown on the controller.
* Size: about 85 bytes per row, i.e. roughly 0.7 MB per day for one node logging every 10 s. Logs are never deleted automatically.
* **Export:** the controller page has *Download GPS log (CSV)* per node (all days merged, one header). The files themselves are plain CSV you can open anywhere.

## ESP32 / FAT32 notes
* File access goes through `storage/filesystem.py` (`FileSystem`); the desktop implementation is `LocalFileSystem`, the firmware will implement the same operations on the SD card.
* `YYYY-MM-DD.csv` is a long file name: enable long file names in ESP-IDF's FATFS (or switch to `YYYYMMDD.csv`).
* Keep the row format byte-identical to the desktop (`\n`, fixed precision) so logs from both can be merged.
* SQLite on the ESP32 needs the ESP-IDF port with a FAT VFS; if that is too heavy, the same data can be stored in a small append-only file - the `messages`/`seen`/`peers` content above is the specification.

## Not covered yet
* Discord's alert queue is still RAM-only.
* Chat and logs are not encrypted at rest (radio traffic is: see docs/SECURITY.md).
* The message counter lives in `counter.json` beside the database, not inside it.
* Deleting a node's data folder resets its message ids; the other node may then treat early messages as duplicates for up to 24 h.
