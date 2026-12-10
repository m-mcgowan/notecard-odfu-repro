# BUG: `card.dfu {"off":true,"seconds":N}` doesn't expire: Outboard DFU stays disabled after N seconds

## Summary

`card.dfu` with `"off":true` and `"seconds":N` should disable Outboard DFU (ODFU) for N seconds. On 11.4.1 and LTS 10.4.1, ODFU stays disabled after the N seconds are up:
- `card.dfu` still answers `"off":true` long after N seconds.
- A host firmware file that has finished downloading is still not installed after N seconds.

Only `card.dfu {"on":true}` turns ODFU back on.

ODFU also stays disabled across a Notecard restart, whether by `card.restart` or by a power cycle (2026-11-30, below). So once a host disables ODFU, it stays off until the host sends `on:true`.

Why it matters: a time limit is the obvious way for a host to say "don't update me while I'm busy" and still keep ODFU as a way to recover the host if it fails. Without the time limit, a host that disables ODFU and then hangs can't be updated over the air until someone gets to the device.

The `seconds` argument was added in 9.1.1. The documentation doesn't say what happens when the time is up.

## Terms used in this report

- **ODFU:** Outboard DFU. The Notecard installs firmware on the host through its AUX pins.
- **Host:** the microcontroller that the Notecard updates. Here it is an ESP32-S3.
- **Hold:** our word for ODFU disabled with `card.dfu {"off":true}`, with or without `seconds`. A hold "lapses" when it ends by itself because `seconds` ran out, and it is "released" by `card.dfu {"on":true}`. Our test cases use these words (`hold-lapse`, `hold-restart`, `release-hang`).
- **File waiting:** a host firmware file that the Notecard has downloaded but not yet installed. `dfu.status` reports `mode` `outboard-ready`, and Notehub reports `ready` ("successfully downloaded").
- **Binpack:** a host firmware file made with `notecard -binpack`.
- **Our product firmware:** the firmware our own product runs on the host. Our first runs used it, before we wrote the test script.
- **Test script:** `odfu-hold/odfu_repro.py`, which sends the requests and records the replies. Its second version, "v2", also records the Notecard's state before each run and resets it to a known state.
- **Run IDs** (such as 123706): the time each run started, as HHMMSS. Each run has a log, which we can send on request.

## Affected versions

| Notecard firmware | SKU | Seen failing |
|---|---|---|
| `notecard-11.4.1.17828` | NOTE-WBNAW (board 5.13) | Bench, 2026-11-20 |
| `notecard-10.4.1.17908` (LTS) | NOTE-WBNAW (board 5.13) | Bench, 2026-12-08 |

No other versions have been tried. The 10.4.1 runs were on the same Notecard, updated over the air from 11.4.1.

## Reproduction

**Minimal, Notecard only:**

1. `{"req":"card.dfu","name":"esp32","on":true}`. The reply has no `off` as expected.
2. `{"req":"card.dfu","name":"esp32","off":true,"seconds":60}`. The reply echoes `"seconds":60,"off":true`.
3. Send `{"req":"card.dfu"}` every 15 s for 2 minutes.
4. **Expected:** `off` is gone from the reply after 60 s. **Actual:** every reply still has `"off":true`.

**With the test script**, case `hold-lapse` (setup in `odfu-hold/README.md`):

```bash
python odfu_repro.py --port <Notecard request port> --device dev:<uid> hold-lapse --seconds 60 --grace 120
```

The script exits with code 1 if ODFU is still disabled at the end.

## Results

| Run | Hold | State before the hold | Replies after the hold should have ended |
|---|---|---|---|
| 1 | 60 s | ODFU already disabled by an earlier run | `"off":true` at 1, 16, 31, 46 and 62 s after the end |
| 2 | 60 s | ODFU on (`on:true` sent first) | `"off":true` at every poll from 1 to 123 s after the end |
| 3 (123706) | 60 s | The full known state (below), ending with `on:true` | `"off":true` at every poll from 1 to 60 s after the end |

Run 3 used v2 of the test script. Before the hold, it recorded the Notecard's state and then sent: `card.dfu {"name":"esp32","mode":"aux","stop":true}`, then `{"on":true}`; `card.aux {"mode":"off"}`; `dfu.status {"on":true,"vvalue":"usb:1;high:1;normal:1;low:0;dead:0"}`. The Notecard knew the time (`card.time`), was connected over Wi-Fi in `continuous` mode, and was on USB power. Its only environment variables were reserved ones: `_tri_mins`, `_fw` and `_fw_retry`.

From run 2, 123 s after a 60 s hold:

```
[     1.1s] >> {"req":"card.dfu","name":"esp32","off":true,"seconds":60,"id":323777}
[     1.5s] << {"id":323777,"stop":true,"seconds":60,"mode":"aux","name":"esp32","off":true}
[    62.3s] << {"id":323781,"stop":true,"mode":"aux","name":"esp32","off":true}
[   184.0s] << {"id":323789,"stop":true,"mode":"aux","name":"esp32","off":true}
```

**With a file waiting** (our product firmware, 2026-11-20): the host disabled ODFU for 600 s, then stopped sending requests, with a 32 KB binpack waiting. Nothing was installed during the 600 s or in the 60 s after them, and `card.dfu` still answered `"off":true`. `card.dfu {"on":true}` then started ODFU within 1 s. A second run with a 386-byte binpack gave the same result.

The test script's `release-hang` case (from a separate report) shows the same thing. In all 14 of its runs that held ODFU for 120 s with a file waiting, ODFU still hadn't started 60 s after the 120 s were up.

With no hold, the same Notecard starts ODFU by itself 10–15 s after a file starts waiting.

**Across a restart** (`hold-restart` case, 2026-11-30): we sent `card.dfu {"name":"esp32","off":true}` (no `seconds`), then restarted the Notecard. About 30 s later, `card.dfu` still answered `"off":true`, both after `card.restart` (run 155850) and after a power cycle of the whole board (run 155930).

**On LTS 10.4.1** (2026-12-08), the results were the same. In `hold-lapse` (run 132206), every poll up to 120 s after a 60 s hold ended answered `"off":true`. In `hold-restart`, the hold survived `card.restart` (run 132518) and a power cycle (run 132557).

## Questions

- Is `seconds` meant to end the hold, or does it do something else?
- If it is meant to end the hold, should the reply to a query show the time left?
- Is a hold meant to survive a restart? If a timed hold is fixed, does its time keep counting across a restart?
- Is there a supported way to disable ODFU so that it turns back on by itself if the host stops renewing the request?
