# Security notes (Phase 6)

## What is protected
* **Confidentiality** of message text, ACK contents and positions on the radio link: AES-256-GCM with a key that only the provisioned devices hold.
* **Integrity and authenticity**: every packet carries a GCM tag over the header *and* payload. Modified, truncated, extended, mis-addressed (to/from swapped) or forged packets are rejected before any application code sees them. Only holders of the key can produce a valid packet.
* **Replay resistance**: a captured packet cannot be re-injected later (sliding replay window, persisted across restarts). Replays inside the window are harmless duplicates (not shown again, not counted as proof the peer is alive); older ones are rejected without an ACK.
* **Nonce safety**: nonce = sender UID | 0 | persistent counter. The counter is reserved on disk before use, is bound to the key, and a device whose counter state is lost or foreign **refuses to operate** until re-provisioned. The cipher refuses to encrypt a non-increasing id. The counter stops before wrapping.
* **No plaintext fallback**: a node without a valid key/counter shows a red lock and "ENCRYPTION UNAVAILABLE", refuses to send, and drops everything it receives.
* **No keys in source code**; keys come from `tools.provision` (random, `secrets.token_bytes`) and are stored with owner-only permissions where the OS supports it.

## What is NOT protected (be aware)
* **Metadata** is visible: addresses, message ids, packet type, length and timing. Traffic analysis can tell *that* and roughly *when* the nodes talk, and a LOCATION packet is recognisable by its type and size.
* **One shared key for the whole network.** Anyone with the key (including a stolen device) can read and forge everything of that network. There is no per-pair key, no forward secrecy and no key rotation protocol; changing the key means re-provisioning every device.
* **The development key** (`data/keys/dev_keyset.json`) is stored in plain text next to the program and is marked `dev`. It is fine for the simulator and useless for a real deployment.
* **Data at rest is not encrypted**: the chat database and GPS logs are plain files. Python cannot reliably wipe keys from memory.
* **Radio-level attacks** are out of scope: jamming, deliberate collisions, or dropping packets selectively. (The window is 64 ids; a long outage followed by a replay storm cannot make old packets valid again.)
* **Discord forwarding defeats the encryption** for whatever you enable: message *text* (category `message`, off by default) and, as soon as it is added, positions are sent in plain text to Discord. The default alerts (battery, peer lost/back, delivery failure) contain no message content.
* **Time**: GPS time in LOCATION packets is not used for replay decisions (the counter is); a captured *newer* position cannot be replayed because its id is already in the window.
* Rare duplicate: a manual retry of an old failed message is sent as a new packet (see PROTOCOL.md); if the original had been delivered and only its ACK lost, the receiver may show it twice.

## Operating it
| Task | Command |
|---|---|
| Normal start (creates a random dev key once) | `run.bat` |
| See key id and counter state | `python -m tools.provision --status` |
| Issue a new key (close the node windows first) | `python -m tools.provision --new-key` |
| Print the key for loading into hardware | `python -m tools.provision --show-key` (keep it secret) |
| Use a real keyset instead of the dev key | put `keyset.json` in `data/node_a/` and `data/node_b/` (or set `LORA_KEYSET`) |

If a node says "counter state is missing/damaged" or "belongs to another key", something deleted or replaced its `counter.json`. **Do not recreate it by hand**; run `--new-key`. Deleting `data/node_x/` therefore requires a new key too - that is the intended behaviour, because ids may already have been used.

## For the ESP32 firmware
Use the same layout and nonce; keep the counter reservation in flash/NVS (write the next block *before* using it); refuse `dev` keysets; store the key in NVS flash encryption / eFuse-protected storage; treat a missing counter as "needs provisioning", not "start at 1".
