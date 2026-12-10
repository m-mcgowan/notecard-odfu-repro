# BUG: a small binpack fails Outboard DFU: "get is outside the range of dfu object size"

## Summary

A valid ESP32 binpack of about 400 bytes downloads fine, but Outboard DFU (ODFU) then fails before the host is touched. The binpack holds 4 KB of a repeating pattern, packed by `notecard -binpack`. The error is:

```
cannot update host: get is outside the range of DFU object size (407) {odfu-fail}
```

A 32 KB binpack of random data, at the same address and on the same Notecard, installs normally. The error suggests the Notecard reads past the end of the file, perhaps with a fixed-size first read.

A binpack this small is unusual, but it can happen in practice: for example, a patch to one partition, a small configuration region, or a blank region.

## Terms used in this report

- **ODFU:** Outboard DFU. The Notecard installs firmware on the host through its AUX pins.
- **Host:** the microcontroller that the Notecard updates. Here it is an ESP32-S3.
- **Binpack:** a host firmware file made with `notecard -binpack`. It compresses the data it is given.
- **Packed size:** the size of the binpack file. **Payload:** the data it writes to the host. A 4 KB repeating pattern packs to about 400 bytes; 4 KB of random data barely compresses and packs to 4288 bytes.
- **Control:** a run expected to pass, to show that the setup works.
- **Our product firmware:** the firmware our own product runs on the host. Our first runs used it, before we wrote the test script.
- **Test script:** `odfu-hold/odfu_repro.py`, which sends the requests and records the replies. Its second version, "v2", also records the Notecard's state before each run and resets it to a known state.
- **Run IDs** (such as 095411): the time each run started, as HHMMSS. Each run has a log, which we can send on request.

## Affected versions

| Notecard firmware | SKU | Seen failing |
|---|---|---|
| `notecard-11.4.1.17828` | NOTE-WBNAW (board 5.13) | Bench, 2026-11-20 |
| `notecard-10.4.1.17908` (LTS) | NOTE-WBNAW (board 5.13) | Bench, 2026-12-08 |

No other versions have been tried. The 10.4.1 runs were on the same Notecard, updated over the air from 11.4.1.

**Hardware:** an ESP32-S3 host wired to the Notecard's AUX pins for ODFU. Requests go to the Notecard's main UART.

## Reproduction

**Minimal:**
1. Turn ODFU on (`card.dfu {"name":"esp32","on":true}`), and check that `dfu.status` shows no host file downloaded and waiting to be installed.
2. Make 4 KB of a repeating text pattern, and pack it: `notecard -output small -binpack esp32 0x800000:small.bin`. That gives about 400 bytes.
3. Upload it to Notehub as host firmware, start an update of the device's host firmware with it, and send `hub.sync`.
4. **Expected:** ODFU writes 4 KB at 0x800000, and Notehub reports `completed`. **Actual:** Notehub reports `error`, "cannot update host: get is outside the range of dfu object size (407) {odfu-fail}", and the host is never reset.
5. **Control:** the same steps with 32 KB of random data (about 33 KB packed) install it, and Notehub reports `completed`.

**With the test script**, case `small-binpack` (setup in `odfu-hold/README.md`): it runs the 32 KB control first, then the small binpack, then 4 KB of random data. Before each run, it records the Notecard's state, including its environment variables, and sets up ODFU itself:

```bash
python odfu_repro.py --port <port> --device dev:<uid> small-binpack
```

## Results

| Run | Binpack | Packed size | Result |
|---|---|---|---|
| Our product firmware, runs 4 and 5 | 4 KB pattern at 0x18000 | 386 B | `odfu-fail`, "get is outside the range of dfu object size (386)", on two ODFU attempts, and again when the update was sent again |
| Our product firmware, runs 6 and 8 | 32 KB random at 0x18000 | 32945 B | Installed: exactly 0x18000–0x1ffff changed, and Notehub reported `completed` |
| Test script, 095411 | 4 KB pattern at 0x800000 | 407 B | `odfu-fail`, "get is outside the range of DFU object size (407)", about 50 s after Notehub reported `ready` (downloaded) |
| Test script, 095411 | 32 KB random at 0x800000 (control) | 32973 B | Notehub `completed` about 15 s after `ready` |
| Test script v2, 131836 | 32 KB random at 0x800000 (control, run first) | 32973 B | Notehub `completed` |
| Test script v2, 131836 | 4 KB pattern at 0x800000 | 407 B | `odfu-fail`, "get is outside the range of dfu object size (407)" |
| Test script v2, 131836 | 4 KB random at 0x800000 | 4288 B | Notehub `completed` |

The 4 KB random binpack has the same payload size as the failing one, but it packs to 4288 bytes, and it installed. So the failure depends on the packed size, not the payload size.

**On LTS 10.4.1** (2026-12-08, run 135957), the results were the same. The 32 KB control completed, the 407 B binpack failed with "get is outside the range of dfu object size (407)" about 100 s after `ready`, and the 4 KB random binpack (4288 B) completed.

## Questions

- Is there a minimum binpack size? If so, could the `notecard -binpack` CLI or Notehub refuse smaller files, rather than the Notecard failing at update time?
- What is the smallest packed size that works? A 4288-byte binpack works, and a 407-byte one fails. We haven't looked for the size between them where it starts to fail.
