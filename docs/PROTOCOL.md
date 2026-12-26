# LoRa Messenger protocol v2 (AES-256-GCM)

Everything is fixed-width and **big-endian**. No Python-specific encodings. Implementable in C++ on the ESP32.
Reference implementation: `communication/` (`packet.py`, `encryption.py`, `counter.py`, `replay.py`, `protocol.py`).
Known-answer vectors: `tests/vectors/crypto_vectors.json` (test key only). Security properties and limits: `docs/SECURITY.md`.

## Frame layout

| Offset | Size | Field        | Notes |
|-------:|-----:|--------------|-------|
| 0      | 1    | version      | `0x02`. Version 1 (the unencrypted Phase 2-5 format) is rejected. |
| 1      | 2    | to           | destination address, `0xFFFF` = broadcast |
| 3      | 2    | from         | source address (node A = 1, node B = 2) |
| 5      | 4    | message_id   | u32, unique per sender and key; also the nonce counter |
| 9      | 1    | type         | `1` TEXT, `2` ACK, `3` LOCATION |
| 10     | 1    | length       | payload bytes that follow (ciphertext length = plaintext length) |
| 11     | len  | payload      | **AES-256-GCM ciphertext** |
| 11+len | 16   | tag          | AES-GCM authentication tag |

* The 11-byte header travels in clear and is the GCM **additional authenticated data**: changing any bit of it makes the packet fail authentication.
* Max frame 255 bytes -> max payload 228. TEXT is capped at **150 characters and 220 UTF-8 bytes**.
* What an eavesdropper can see: addresses, message id, type, length, timing. Not the contents.

## Nonce (12 bytes, fixed layout)

| Bytes | Field | Notes |
|------:|-------|-------|
| 0-3   | sender UID | u32, provisioned per device in the keyset, unique per key |
| 4-7   | counter high | u32, currently always `00000000` (reserved: upper half of a 64-bit counter) |
| 8-11  | counter low | u32, = `message_id` |

The nonce is **not transmitted**. The receiver looks up the sender's UID from the `from` address in its keyset and rebuilds it.
Uniqueness per (key, UID, counter) is guaranteed by the persistent counter. Retransmissions resend the *original ciphertext bytes*; nothing is ever encrypted twice under one nonce. The cipher object also refuses to encrypt an id that is not above the previous one.

Example (test key): TEXT `hello`, from 1 to 2, id 1 -> nonce `11111111 00000000 00000001`, header `02 0002 0001 00000001 01 05`, ciphertext `87d0b539f7`, tag `9d7e71166139005399faa5bfc90efd3b`.

## Message counter

* u32, starts at 1, each packet (TEXT, ACK, LOCATION) takes the next value.
* Ids are issued from a block of 64 that is **written to disk (fsync) before any id of the block is used**. A restart resumes after the reserved block: ids may be skipped, never repeated.
* The counter file records the **key id**. If it is **missing, damaged, or belongs to another key**, the device cannot know which ids were used, so it **refuses to send or receive** and requires re-provisioning. It never restarts at 1.
* At `0xFFFFFF00` the counter stops (no wrap): provision a new key.

## Replay protection

Per sender and key, a sliding window of 64 ids (highest id + 64-bit bitmap, persisted). After a packet authenticates:

| Verdict | Condition | Action |
|---|---|---|
| new | above the highest id, or inside the window and unseen | accept, record, deliver |
| dup | inside the window, already seen | do not deliver again; TEXT is re-ACKed (our ACK may have been lost); not counted as "peer alive" |
| old | more than 64 below the highest id, or id 0 | **reject** (replay), no ACK |

## Key provisioning

A keyset (JSON, see `communication/keystore.py`) holds one random 32-byte key, a `dev` flag and, per device, `address` -> `uid`. Keys are generated with a cryptographic RNG by `python -m tools.provision`; nothing is embedded in source. Development keysets (`"dev": true`) are for the simulator only - **firmware must refuse them**. Key id = first 4 bytes of `SHA-256("lora-messenger-key-id\0" || key)` in hex; it names the key in logs and binds counters and replay state to it.

## Packet types and payloads (plaintext, before encryption)

* **TEXT** - UTF-8 text.
* **ACK** - `u32` message id being acknowledged. An ACK has its **own** id and is never itself acknowledged. A late ACK for a message already marked failed marks it delivered.
* **LOCATION** (13 bytes) - `i32 lat`, `i32 lon` (degrees x 1e-7, two's complement), `u32 UTC epoch seconds`, `u8 satellites`. Sent every 60 s by default, **no ACK, no retransmission**, never without a valid GPS fix. Receivers also drop it if the coordinates are out of range, it is not from the configured peer, or its timestamp is older than the position already held.
  Plaintext vector: lat 20.2961, lon 85.8245, utc 1766000000, sats 8 -> `0c18f068 3327c788 69430580 08`.

## Reliability

1. The sender builds and encrypts the frame once and keeps the bytes.
2. The receiver authenticates, applies the replay window, delivers a new message and **always** ACKs (including duplicates).
3. After the channel reports the transmission finished, the sender waits `ack_timeout_s` (default 4 s) and, without an ACK, resends the **identical bytes** up to `max_retries` (default 3), then marks the message **failed**.
4. **Manual retry** of a failed message reuses its id and bytes while that id is within 48 of the sender's newest id (safely inside the receiver's window). If it is older - or after a restart, when the counter has skipped ahead - the text is sent again as a **new packet with a new id**, because the receiver would otherwise reject the old one as a replay. (Rare consequence: if the original had actually been delivered and only its ACK was lost, the receiver can show the text twice.)
5. Nothing is ever shown as delivered without an authenticated ACK.

## Frame validation order (receiver)

parse (version, length, type) -> address check -> AES-GCM authenticate (header as AAD) -> replay window -> payload checks (UTF-8, coordinate range) -> deliver. A frame that fails any step is dropped and counted (`rx_invalid`, `rx_auth_fail`, `rx_replay`); nothing is acknowledged for it.

## Radio parameters

SF9, BW 125 kHz, CR 4/5, 8-symbol preamble, explicit header, CRC on. Time on air uses the Semtech formula (e.g. 50-byte frame = 328.7 ms).

## Time

LOCATION timestamps are UTC seconds since the Unix epoch (u32).

## Simulator signal model (not part of the protocol)

RSSI = 22 dBm - (31.2 dB + 27 log10(distance in m)) - 0.6 dB x (100 - signal quality) (+ N(0, 1.5) dB);
SNR = min(10, RSSI + 117) (+ N(0, 0.8) dB). Frames with SNR below the SF9 limit (-12.5 dB) are not received.
