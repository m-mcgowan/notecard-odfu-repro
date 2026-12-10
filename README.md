# Notecard Outboard DFU reproductions

Reproductions for three suspected bugs in the Blues Notecard's Outboard DFU (ODFU), seen on Notecard 11.4.1 and LTS 10.4.1 with an ESP32-S3 host:

| Report | Issue |
|---|---|
| [`card.dfu {"off":true,"seconds":N}` doesn't expire: ODFU stays disabled after N seconds](bugs/BUG_odfu_hold_seconds_never_lapses.md) | [blues/note-c#271](https://github.com/blues/note-c/issues/271) |
| [A small binpack fails ODFU: "get is outside the range of dfu object size"](bugs/BUG_odfu_small_binpack_outside_range.md) | [blues/note-c#272](https://github.com/blues/note-c/issues/272) |
| [A request sent just after `card.dfu {"on":true}` re-enables ODFU with a file waiting hangs the Notecard](bugs/BUG_odfu_release_hold_request_hangs_notecard.md) | [blues/note-c#273](https://github.com/blues/note-c/issues/273) |

## Contents

- [`bugs/`](bugs/): the three reports.
- [`odfu-hold/`](odfu-hold/): `odfu_repro.py`, the test script that reproduces them, one case per bug. Its [README](odfu-hold/README.md) covers setup, what each case does, and the results so far.
- [`bridge/`](bridge/): a transparent USB-to-serial bridge for the host MCU, so that a PC can talk to the Notecard's main UART through the host that ODFU updates.

The run logs aren't published here, because they identify the device. We can send them on request.

## Licence

MIT. See [`LICENSE`](LICENSE).
