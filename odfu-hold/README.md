# Notecard Outboard DFU: hold and small-binpack reproductions

Minimal reproductions for three suspected bugs in the Notecard's Outboard DFU (ODFU), found while designing a staged ESP32 update on Notecard 11.4.1. Each case is one command, and each checks one thing.

| Case | Suspected bug | Needs | Time |
|---|---|---|---|
| `hold-lapse` | `card.dfu {"off":true,"seconds":N}` never ends: `off:true` is still reported long after N seconds. | The Notecard, with its time set | 3 min |
| `release-hang` | With a host file waiting, releasing the hold with `card.dfu {"on":true}` starts ODFU. A request sent right then makes the Notecard stop answering until it is power cycled. The same run also checks the hold against a real file: a file that is ready stays unflashed after the hold should have ended. | Notehub | 15 min |
| `hold-restart` | Not a bug check: does a hold (`card.dfu {"off":true}`) survive a Notecard restart, by `card.restart` or a power cycle? | The Notecard | 1 min |
| `small-binpack` | A small, highly compressible binpack (4 KB packed to about 400 bytes) fails ODFU with `get is outside the range of dfu object size`. A 32 KB random binpack is the control, and 4 KB of random data separates the packed size from the payload size. | Notehub | 15 min |

The bug reports are in [`../bugs/`](../bugs/):
- [`BUG_odfu_hold_seconds_never_lapses.md`](../bugs/BUG_odfu_hold_seconds_never_lapses.md)
- [`BUG_odfu_release_hold_request_hangs_notecard.md`](../bugs/BUG_odfu_release_hold_request_hangs_notecard.md)
- [`BUG_odfu_small_binpack_outside_range.md`](../bugs/BUG_odfu_small_binpack_outside_range.md)

## Results so far

Notecard 11.4.1.17828 (NOTE-WBNAW), ESP32-S3 host, through the bridge, 2026-11-20 to 30; LTS 10.4.1 below. The run logs aren't published here; we can send them on request. The second tool version (the one in this directory) sets up all the state it needs and logs the Notecard's state and environment first. The first version relied on how the Notecard was left.

| Case | Tool version | Runs | Result |
|---|---|---|---|
| `hold-lapse` | 1 | 2 | BUG: `off:true` still there 62 s and 123 s after a 60 s hold ended |
| `hold-lapse` | 2 | 1 | BUG: `off:true` still there 60 s after a 60 s hold ended |
| `release-hang` | 1 | 2 | 2 hangs, of 601 s and 312 s |
| `release-hang` | 2 | 4 | 3 hangs, each for the whole 605 s watched; 1 run kept answering (it answered the first request with `{dfu-in-progress}`) |
| `release-hang --first-request card.version` | 2 | 2 | 2 hangs, each for the whole 605 s watched: the request's type doesn't matter |
| `release-hang --quiet-after 30` | 2 | 2 | No hang; Notehub had already reported `completed` when the first request was sent |
| `release-hang --quiet-after 120` | 1 and 2 | 1 + 3 | No hang; Notehub `completed` each time |
| `release-hang --no-hold` | 1 and 2 | 1 + 1 | No hang; Notehub `completed` each time |
| `release-hang --no-hold --poll 0.2` | 2 | 2 | No hang, though a request reached the Notecard 0.4 s and 0.8 s before ODFU reset the host; Notehub `completed` each time. So the hang needs the release. |
| `release-hang --release-early --poll 0.2` | 2 | 2 | No hang: a hold released with no file waiting, then the file queued. ODFU started by itself, and the Notecard answered throughout. |
| `release-hang --quiet-until-reset` | 2 | 2 | No hang: silent from the release until ODFU had reset the host twice (about 15 s), then a request at once, answered `completed` |
| `hold-restart` | 2 | 2 | The hold survived both: `card.restart`, and a power cycle of the whole board |
| `small-binpack` | 1 | 1 | BUG: the 407 B binpack failed "get is outside the range of DFU object size (407)"; the 32 KB control completed |
| `small-binpack` | 2 | 1 | BUG, the same. 4 KB of random data (4288 B packed) completed, so the failure depends on the packed size, not the payload size. |

**On LTS 10.4.1.17908** (the same Notecard, updated over the air, 2026-12-08), tool version 2:

| Case | Runs | Result |
|---|---|---|
| `hold-lapse` | 1 | BUG: `off:true` still there 120 s after a 60 s hold ended |
| `hold-restart` | 2 | The hold survived `card.restart` and a power cycle |
| `release-hang` | 2 | 1 hang for the whole 608 s watched; 1 run kept answering (`{dfu-in-progress}` first) |
| `small-binpack` | 1 | BUG: the 407 B binpack failed "get is outside the range of dfu object size (407)"; the 32 KB control and 4 KB random (4288 B) completed |

In every `release-hang` run with a hold, ODFU still hadn't started 60 s after the hold should have ended: the `hold-lapse` bug, seen with a real file waiting.

**After a hang,** a power cycle brought the Notecard back each time. At power-up it flashed the test file again, then reported `completed`, though the run had cancelled the update in Notehub and deleted the file.

**The reserved environment variables** on this Notecard were `_tri_mins` (`1440`) and, while an update was queued or just after, `_fw` (the file name) and `_fw_retry`. At the first run, `_fw` still named a file from a run three hours earlier, whose update had completed and which had since been deleted. Once a run had cancelled its update in Notehub, `_fw` was gone by the start of the next run.

## Setup

The tool talks to the Notecard's request port and, for the `release-hang` and `small-binpack` cases, to Notehub. It needs Python 3.9 or later. From this directory:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q tests     # offline tests
```

The test binpacks are built with the [Notecard CLI](https://dev.blues.io/tools-and-sdks/notecard-cli/) (`notecard -binpack`), which must be on `PATH`.

For `release-hang` and `small-binpack`:
```bash
export NOTEHUB_TOKEN=...          # personal access token: upload firmware, manage device DFU
export NOTEHUB_PROJECT=app:...    # the project's UID
```

**Hardware.** A Notecard whose request port the PC can reach:
- its own USB port in a Notecarrier, or
- a host MCU running the transparent bridge in [`../bridge`](../bridge) (we used its `esp32s3` build, on an ESP32-S3 with the Notecard's AUX lines wired for ODFU).

Nothing else may talk to the Notecard during a run.

**The ODFU target.** The `release-hang` and `small-binpack` cases send real ODFU updates. With a host wired to the Notecard for ODFU, ODFU writes the test binpacks to its flash at `--address`. We have only run these cases with an ESP32 host.

**Another host MCU.** The host is set by three constants at the top of `odfu_repro.py`:

| Constant | ESP32-S3 (as run) | What it is |
|---|---|---|
| `ODFU_TARGET` | `"esp32"` | `card.dfu` `name`, and the target for `notecard -binpack`. `"stm32"` for an STM32 host such as a Swan. |
| `ODFU_PINS` | `"aux"` | `card.dfu` `mode`: `"aux"`, or `"altdfu"` for a carrier wired to the Notecard's ALT_DFU pins. `None` leaves it unset. |
| `DEFAULT_ADDRESS` | `0x800000` | Where the test binpacks are written. It must be flash the host doesn't use: `0x800000` is free on a 16 MB ESP32-S3 with the default partition table. |

## What every run sets up

A run doesn't rely on how the Notecard was left. It:

1. Ends any partial line on the port, and checks that `card.version` reports the `--device` given.
2. Logs the Notecard's state: `card.version`, `card.dfu`, `dfu.status`, `card.aux`, `hub.get`, `hub.status`, `hub.sync.status`, `card.time`, `card.voltage`, `card.wireless`, and every environment variable from `env.get`, with the reserved ones (names starting with `_`) listed first.
3. Refuses to start (exit 2) if:
   - a host file is on the Notecard (`dfu.status` `mode` `downloading`, `ready` or `outboard-ready`), because turning ODFU on would flash it;
   - for `hold-lapse`, the Notecard doesn't know the time;
   - for the Notehub cases, `hub.get` `mode` is `off`.
4. Sets:
   - `card.dfu {"name":"esp32","mode":"aux","stop":true}`: `stop` turns off the host reset at Notecard startup, as it was in all our runs;
   - `card.dfu {"name":"esp32","on":true}`, so no earlier hold is left;
   - `card.aux {"mode":"off"}`, so nothing else uses the AUX pins;
   - `dfu.status {"on":true,"vvalue":"usb:1;high:1;normal:1;low:0;dead:0"}`: downloads on, at the documented default voltage levels.

At the end, whatever happened (a verdict, an error, Ctrl-C), the run:
1. cancels the update in Notehub, and deletes the test uploads;
2. if a test file is still on the Notecard, holds ODFU off and ends it with `dfu.status {"stop":true,"err":"..."}` (with `err`, so that Notehub doesn't record a success);
3. puts `card.dfu` back as it found it (or resets it with `"name":"-"` if it had no name), unless a file is still waiting;
4. logs the state again.

If the Notecard has stopped answering, it is left as it is: power cycle it, then check `dfu.status`, since it may flash the test file at power-up.

## Run

```bash
PY=.venv/bin/python
$PY odfu_repro.py --port /dev/cu.usbmodemXXXX --device dev:XXXX hold-lapse
$PY odfu_repro.py --port /dev/cu.usbmodemXXXX --device dev:XXXX release-hang
$PY odfu_repro.py --port /dev/cu.usbmodemXXXX --device dev:XXXX small-binpack
```

`--baud` defaults to 9600, for a bridge to the main UART. With a bridge, pass `--bridge`: whenever the Notecard is silent, the tool checks that the bridge still answers `#bridge?`, so a host reset can't pass for a Notecard hang. Each run logs every request and response to `results/<date-time>-<case>/run.log`.

The exit code is:
- 0 when the Notecard behaved as documented;
- 1 when the suspected bug showed;
- 2 for a setup error, or when the run was inconclusive (for example, the update never completed, or the control failed).

**Evidence.** The state logs include the device and product UIDs, the Wi-Fi network and the location. `redact.py` copies a log with those replaced:
```bash
$PY redact.py results/<run>/run.log <case>-<run>.log
```

### `hold-lapse`

1. The setup above, which leaves ODFU on.
2. `card.dfu {"name":"esp32","off":true,"seconds":60}`. Its reply must show `off:true`.
3. `card.dfu` every 15 s until 60 s after the hold should have ended.

BUG if `off:true` is still there at the end; OK if it has gone.

### `release-hang`

1. The setup above, which leaves ODFU on. Builds the 32 KB random binpack.
2. Holds ODFU off for 120 s (`--seconds`). The reply must show `off:true`.
3. Uploads and queues the binpack, then `hub.sync`, and waits for `dfu.status` `mode` `outboard-ready` with our file's length.
4. Watches `card.dfu` and `dfu.status` until 60 s after the hold should have ended. If the hold works, ODFU starts here. If it doesn't, that's logged as a NOTE: it is the `hold-lapse` bug, and doesn't decide this case's verdict.
5. `card.dfu {"name":"esp32","on":true}`.
6. `dfu.status` every 5 s for 10 min, plus the Notehub status every minute.

The verdict:
- BUG if the Notecard went more than 120 s (`--hang-after`) without answering in step 6. With `--bridge`, time when the bridge didn't answer either isn't counted.
- OK if it kept answering, and Notehub reported the update `completed`.
- Inconclusive (2) otherwise, for example if the update never completed, or the bridge was silent for more than 120 s.

Variants:
- `--quiet-after S`: stay silent for S seconds after the release. This is the control that differs in one thing only: when the first request is sent.
- `--no-hold`: ODFU stays on throughout, with no hold and no release.
- `--quiet-until-reset`: stay silent after the release until ODFU has reset the host twice (into its bootloader, then back into its app), then send the first request at once, as a host's firmware would at boot. Needs a bridge on the host, whose USB port drops at each reset. `--reset-timeout` (120 s) bounds the wait.
- `--release-early`: hold ODFU off (with no `seconds`), release it while no file is waiting, then queue the file. ODFU then starts by itself. Use with `--poll 0.2` so a request lands as it starts.
- `--first-request NAME`: send this request first after the release (for example `card.version`), instead of `dfu.status`, to see whether the request's type matters.

**ODFU flashes the host at least once**, and again at power-up after a hang. On an ESP32 host the reset drops a bridge's USB port; the tool reopens it.

### `hold-restart`

1. The setup above, which leaves ODFU on.
2. `card.dfu {"name":"esp32","off":true}`, with no `seconds`. Its reply must show `off:true`.
3. Restarts the Notecard: `card.restart` (`--restart request`, the default), or a power cycle of the board with [`usb-device`](https://github.com/m-mcgowan/usb-device) `off` and `on` (`--restart power --usb-device NAME`).
4. Waits for `card.version` to answer, then reads `card.dfu`.

It logs `RESULT: the hold survived the restart` or `was cleared by the restart`, and exits 0 either way (2 if the Notecard doesn't come back).

### `small-binpack`

With ODFU on, it queues three binpacks in turn at `--address`, waiting each time for Notehub to report `completed` or `error`:
1. the control: 32 KB of random data (about 33 KB packed);
2. the small one: 4 KB of a repeating pattern (about 400 bytes packed);
3. 4 KB of random data (about 4 KB packed), to tell whether a failure depends on the packed size or the payload size.

The verdict:
- Inconclusive (2) if the control doesn't complete, since then ODFU isn't working on this setup, or if the small one gets no result.
- BUG if the small one fails with `outside the range`.
- OK otherwise.
