# BUG: a request sent just after `card.dfu {"on":true}` that re-enables Outboard DFU while a file is waiting hangs the Notecard until it is power cycled

## Summary

The sequence is:
1. Disable Outboard DFU (ODFU) with `card.dfu {"name":"esp32","off":true}`.
2. Let a host firmware file download (`dfu.status` `mode` `outboard-ready`).
3. Turn ODFU back on with `card.dfu {"name":"esp32","on":true}`. ODFU starts within a second and resets the host.

If the host sends any request in that second, before ODFU resets it, the Notecard usually hangs:
- ODFU still installs the file on the host, but the Notecard then stops answering on its main UART.
- It never records the update as finished. Notehub stays at `ready` ("successfully downloaded").
- Only a power cycle recovers it.
- At power-up it installs the same file again, and only then reports `completed`. It does this even if the update has since been cancelled in Notehub and the file deleted.

It hung in 7 of 8 runs of our test script and in both runs from our product firmware, on 11.4.1, and in 1 of 2 runs on LTS 10.4.1.

What the runs show about the conditions for the hang:
- **Any request does it.** `card.version` hung the Notecard just as `dfu.status` did (2 of 2).
- **The request has to come in the first second.** If the host stays silent for 30 s or 120 s after re-enabling ODFU, the update completes normally (6 of 6 runs). After 30 s, ODFU had already finished and Notehub reported `completed`. A host that stays silent only until ODFU has finished with it is also fine (2 of 2). In those runs, the host sent nothing until ODFU had reset it twice (into its bootloader, then back into its app, about 15 s), then sent `dfu.status` at once. It was answered `completed`, and Notehub reported `completed`. So the hang needs a request in the second or so between re-enabling ODFU and ODFU resetting the host (0.5 s to 1 s in our runs). Our host couldn't send anything while ODFU held it in its bootloader.
- **ODFU has to be started by re-enabling it.** When ODFU was never disabled, the host could poll `dfu.status` through the whole update without trouble (4 of 4). In 2 of those runs it polled every 0.2 s, and a request reached the Notecard 0.4 s and 0.8 s before ODFU reset the host, the same timing as in the hangs.
- **The file has to be waiting when ODFU is re-enabled.** Disabling and re-enabling ODFU before the file is queued is harmless (2 of 2). ODFU started by itself once the file had downloaded, and the Notecard kept answering requests every 0.2 s through the update. In one of those two runs, the request just before the host reset was answered `{dfu-in-progress}`, as in the one test-script run on 11.4.1 that didn't hang.

When the Notecard doesn't hang, it answers the first request within 0.2 s with `{"err":"firmware update is in progress {dfu-in-progress}"}`, then keeps answering. In every hang, no answer came before ODFU reset the host, about 0.7 s after the request.

Why it matters: a host that turns ODFU back on usually wants to see the result, so it is likely to send a request straight away. It then loses the Notecard until someone power cycles the device.

## Terms used in this report

- **ODFU:** Outboard DFU. The Notecard installs firmware on the host through its AUX pins. To do so, it resets the host into the host's ROM bootloader, writes the firmware, then resets the host again to run it.
- **Host:** the microcontroller that the Notecard updates. Here it is an ESP32-S3.
- **Hold:** our word for ODFU disabled with `card.dfu {"off":true}`. "Releasing" the hold means turning ODFU back on with `card.dfu {"on":true}`. The test case names use these words (`release-hang`), as do the tables below.
- **File waiting:** a host firmware file that the Notecard has downloaded but not yet installed. `dfu.status` reports `mode` `outboard-ready`, and Notehub reports `ready` ("successfully downloaded").
- **Binpack:** a host firmware file made with `notecard -binpack`.
- **Our product firmware:** the firmware our own product runs on the host. Our first runs used it, before we wrote the test script.
- **Bridge:** for the test-script runs, the host ran firmware that passes bytes unchanged between a PC's USB serial port and the Notecard's main UART. The test script on the PC talks to the Notecard through it. The bridge also answers a check of its own, so the script can tell a silent Notecard from a host that is being reset.
- **Test script:** `odfu-hold/odfu_repro.py`, which sends the requests and records the replies. Its second version, "v2", also records the Notecard's state before each run and resets it to a known state.
- **Control:** a run expected to pass, to show which condition causes the hang.
- **Run IDs** (such as 094439): the time each run started, as HHMMSS. Each run has a log, which we can send on request.
- **Hang:** the Notecard stops answering requests on its main UART, and doesn't recover until it is power cycled.

## Affected versions

| Notecard firmware | SKU | Seen failing |
|---|---|---|
| `notecard-11.4.1.17828` | NOTE-WBNAW (board 5.13) | Bench, 2026-11-20 |
| `notecard-10.4.1.17908` (LTS) | NOTE-WBNAW (board 5.13) | Bench, 2026-12-08 |

No other versions have been tried. The 10.4.1 runs were on the same Notecard, updated over the air from 11.4.1.

**Hardware:** an ESP32-S3 host wired to the Notecard's AUX port for ODFU. Requests go to the Notecard's main UART at 9600 baud: from our product firmware in the first runs, then from a PC through the bridge, running on the same ESP32-S3.

## Reproduction

**Minimal:**
1. Make sure `dfu.status` doesn't show a file waiting.
2. `{"req":"card.dfu","name":"esp32","off":true,"seconds":120}`
3. Queue a small host binpack in Notehub (we used 32 KB of random data at an unused flash address), and send `hub.sync`. Wait for `dfu.status` to report `mode` `outboard-ready`.
4. `{"req":"card.dfu","name":"esp32","on":true}`. ODFU starts in about 1 s: the host is reset.
5. Immediately send `{"req":"dfu.status"}`, and repeat every 5 s.
6. **Expected:** answers throughout, then `mode` `completed`, and Notehub `completed`. **Actual:** no answer to any request for as long as we waited (up to 40 minutes). The file was written to the host, but Notehub stays at `ready`.

Step 2 uses `seconds`, but ODFU doesn't turn itself back on when the time is up (see [`BUG_odfu_hold_seconds_never_lapses.md`](BUG_odfu_hold_seconds_never_lapses.md)), so step 4 is the only way to end it.

**With the test script** (setup in `odfu-hold/README.md`):

```bash
python odfu_repro.py --port <port> --bridge --device dev:<uid> release-hang                     # the bug
python odfu_repro.py --port <port> --bridge --device dev:<uid> release-hang --first-request card.version   # the same, with a request that isn't about DFU
python odfu_repro.py --port <port> --bridge --device dev:<uid> release-hang --quiet-after 30    # control: silent for 30 s first
python odfu_repro.py --port <port> --bridge --device dev:<uid> release-hang --release-early --poll 0.2   # control: re-enable ODFU before the file is queued
python odfu_repro.py --port <port> --bridge --device dev:<uid> release-hang --no-hold --poll 0.2   # second control: ODFU never disabled, a request always in flight
```

`--bridge` checks that the bridge itself still answers whenever the Notecard is silent, so that a host reset can't pass for a Notecard hang.

## Results

| Run | Hold | First request after `on:true` | Notecard | Notehub at the end |
|---|---|---|---|---|
| Our product firmware, run 3 (386 B binpack) | 600 s | `dfu.status` within 0.1 s | No answer for 23 min. Host flash unchanged. | `ready` |
| Our product firmware, run 9 (32 KB binpack) | 600 s | `dfu.status` within 0.1 s | Host written in 1 s, then no answer for 40 min | `ready` |
| Test script, 090150 | 120 s | `dfu.status` within 0.1 s | Host written (exactly 0x800000–0x807fff changed), then no answer for 601 s | `ready` |
| Test script, 094439 | 120 s | `dfu.status` within 0.1 s | No answer for 312 s; the bridge answered all 19 checks | `ready` |
| Test script, 092913 | 120 s | none for 120 s | Answered throughout (longest gap 8 s) | `completed` |
| Test script, 091851 (control) | none | `dfu.status` every 5 s throughout | Answered throughout (longest gap 21 s, while the host was being written) | `completed` |
| Test script v2, 123945 | 120 s | `dfu.status` within 0.2 s | Answered `{dfu-in-progress}`, then answered throughout (longest gap 20 s) | `completed` |
| Test script v2, 132252, 133844, 141338 | 120 s | `dfu.status` within 0.3 s | No answer for the whole 605 s watched, each time; the bridge answered throughout | `ready` |
| Test script v2, 125304, 135822, 142935 | 120 s | none for 120 s | Answered throughout (longest gap 8 s) | `completed` |
| Test script v2, 130819 (control) | none | `dfu.status` every 5 s throughout | Answered throughout (longest gap 23 s) | `completed` |
| Test script v2, 113305, 114338 (control) | none | `dfu.status` every 0.2 s throughout; the last one 0.4 s and 0.8 s before the host reset | Answered throughout (longest gap 2 s and 16 s, while the host was being written) | `completed` |
| Test script v2, 160026, 161039 (control: re-enabled with no file waiting) | released before the file was queued | `dfu.status` every 0.2 s throughout | Answered throughout (longest gap 1 s and 2 s) | `completed` |
| Test script v2, 164744, 170113 | 120 s | none until ODFU had reset the host twice, about 15 s; then at once | Answered `completed` at once, then throughout (longest gap 6 s) | `completed` |
| Test script v2, 232746, 235728 | 120 s | `card.version` within 0.1 s | No answer for the whole 605 s watched, each time; the bridge answered throughout | `ready` |
| Test script v2, 234338, 001315 | 120 s | none for 30 s | Answered throughout (longest gap 8 s). Notehub already `completed` when the first request was sent. | `completed` |

Before each v2 run, the test script recorded the Notecard's state, including its environment variables, and then sent: `card.dfu {"name":"esp32","mode":"aux","stop":true}`, then `{"on":true}`; `card.aux {"mode":"off"}`; `dfu.status {"on":true,"vvalue":"usb:1;high:1;normal:1;low:0;dead:0"}`. The Notecard was on USB power, connected over Wi-Fi, in `continuous` mode.

In the hangs in the v2 runs, the bridge's USB port dropped twice: once as ODFU put the host into its bootloader, about 0.7 s after the request, and again about 13 s later, as ODFU restarted it. So ODFU went on to finish writing the host. What stops is the Notecard's main UART, and the recording of the result.

Product firmware run 3 used a binpack that fails ODFU on its own (see [`BUG_odfu_small_binpack_outside_range.md`](BUG_odfu_small_binpack_outside_range.md)), so the hang doesn't depend on the host being written.

**At power-up after a hang,** the Notecard still reported `outboard-ready` and installed the file again: the host was reset twice in the first 25 s, then `dfu.status` reported `completed`, and so did Notehub. This happened after the test script had cancelled the update in Notehub and deleted the file.

From run 094439:

```
[   187.3s] >> {"req":"card.dfu","name":"esp32","on":true,"id":105049}
[   187.5s] << {"id":105049,"stop":true,"mode":"aux","name":"esp32"}
[   187.5s] >> {"req":"dfu.status","id":105050}
[   188.5s] !! port lost (the host was reset by ODFU); reopening
[   207.6s] >> {"req":"dfu.status","id":105052}
[   217.7s] !! no response to dfu.status within 10 s
[   217.7s]    bridge alive
           ... the same every 15 s until the end of the run, 312 s after the release
```

**On LTS 10.4.1** (2026-12-08), we ran the same case twice. Run 132652 hung: no answer for the whole 608 s watched, while the bridge answered throughout. Notehub stayed at `ready`, and a power cycle recovered the Notecard. Run 134250 answered the first request with `{dfu-in-progress}`, then there was a gap of 37 s, then it answered throughout, and Notehub reported `completed`. 11.4.1 split the same way: 1 test-script run in 8 kept answering like this.

**The host is reset just after the request.** In every run, the request came from the host that ODFU then reset: either our product firmware, or the bridge running on the same ESP32. The request is fully sent before the reset: at 9600 baud it takes about 30 ms, the bridge forwards each byte as it arrives, and the reset comes about 0.7 s later. But the reset could still matter. The host stops reading before the Notecard's answer arrives, and while the ESP32 resets, nothing drives the line into the Notecard's RX pin. On this board, we haven't been able to send the request from anywhere else, such as the Notecard's own USB port.

**AUX_EN:** on this board, a host GPIO (AUX_EN) connects the Notecard's AUX lines to the host. Product firmware runs 3 and 9 held it low. The bridge doesn't drive it. The hang happened both ways.

## Questions

- What is the Notecard doing while it doesn't answer, and why does it not record the result?
- What does re-enabling ODFU change? When ODFU was never disabled, a request just before ODFU resets the host is answered and ODFU completes. After re-enabling, the same request leaves the Notecard silent.
- Is a request during ODFU unsupported? If so, how should a host know when it is safe to talk again? In our runs, waiting 30 s was enough for a 32 KB binpack, but that won't hold for larger ones.
- Could the host reset, while the Notecard is answering a request (its RX line undriven, nobody reading its answer), leave the Notecard in this state?
- Should cancelling the update in Notehub stop the Notecard installing the file again at power-up?
