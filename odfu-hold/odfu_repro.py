#!/usr/bin/env python3
"""Minimal reproductions for three suspected Notecard Outboard DFU (ODFU) bugs.

  hold-lapse     card.dfu {"off":true,"seconds":N} should end after N seconds. Does it?
                 Notecard only, no Notehub, about 3 minutes.
  release-hang   Hold ODFU off, let a host file become ready, then release the hold with
                 card.dfu {"on":true}. Does the Notecard keep answering requests?
  hold-restart   Hold ODFU off, restart the Notecard (card.restart, or a power cycle). Is
                 the hold still on? Notecard only, about 1 minute.
  small-binpack  With ODFU on, queue a 32 KB random binpack (the control), then a small,
                 highly compressible one (4 KB of a repeating pattern, about 400 bytes
                 packed), then 4 KB of random data. Does the small one fail with "get is
                 outside the range of dfu object size"?

Talks to the Notecard's request port (its own USB, a USB-UART, or the serial bridge in
../bridge) and, for the last two cases, to Notehub.

    export NOTEHUB_TOKEN=...  NOTEHUB_PROJECT=app:...
    python odfu_repro.py --port /dev/cu.usbmodemXXXX --device dev:XXXX hold-lapse
    python odfu_repro.py --port /dev/cu.usbmodemXXXX --device dev:XXXX release-hang
    python odfu_repro.py --port /dev/cu.usbmodemXXXX --device dev:XXXX small-binpack

Every case starts by logging the Notecard's state, including all its environment
variables, then sets up the state it needs (see `preflight`). It logs the state again at
the end.

Exit code: 0 when the Notecard behaved as documented, 1 when the suspected bug showed,
2 for a usage or setup error, or when the run was inconclusive.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

from notehub_client import NotehubClient, NotehubError

HERE = Path(__file__).resolve().parent

OK, BUG, SETUP = 0, 1, 2

# -- the host ----------------------------------------------------------------------------
# To run these cases against another host MCU, change these. For example, for an STM32
# host such as a Swan: ODFU_TARGET = "stm32", ODFU_PINS = "altdfu" if the carrier wires
# the Notecard's ALT_DFU pins to it, and a DEFAULT_ADDRESS in unused flash.

ODFU_TARGET = "esp32"       # card.dfu "name", and the target given to `notecard -binpack`
ODFU_PINS = "aux"           # card.dfu "mode": the pins ODFU uses; None to leave it unset
DEFAULT_ADDRESS = 0x800000  # where the test binpacks are written: must be unused on the host
                            # (free on a 16 MB ESP32-S3 with the default partition table)

# dfu.status "vvalue": DFU allowed at these voltage levels. The documented default.
DFU_VVALUE_DEFAULT = "usb:1;high:1;normal:1;low:0;dead:0"

# dfu.status modes in which a host file is waiting, or on its way.
WAITING = ("ready", "outboard-ready")
IN_PROGRESS = WAITING + ("downloading",)

# Logged before and after every run.
SNAPSHOT = ("card.version", "card.dfu", "dfu.status", "card.aux", "hub.get", "hub.status",
            "hub.sync.status", "card.time", "card.voltage", "card.wireless", "env.get")


class SetupError(Exception):
    pass


class Log:
    def __init__(self, path: Optional[Path] = None, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._t0 = clock()
        self._file = open(path, "a") if path else None

    def __call__(self, msg: str) -> None:
        line = f"[{self._clock() - self._t0:8.1f}s] {msg}"
        print(line, flush=True)
        if self._file:
            self._file.write(line + "\n")
            self._file.flush()


# -- the Notecard ----------------------------------------------------------------------


def open_port(port: str, baud: int):
    import serial
    return serial.Serial(port, baud, timeout=0.1)


class Card:
    """One request at a time over a serial port. Each request carries an "id"; anything
    else the Notecard writes (trace, other ids) is logged and skipped. If the port goes
    away (a host MCU running a serial bridge is reset by ODFU), it is reopened."""

    def __init__(self, opener: Callable[[], object], log: Log, timeout_s: float = 10.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 bridge: bool = False):
        self._opener = opener
        self.bridge = bridge
        self._log = log
        self.timeout_s = timeout_s
        self._clock = clock
        self._sleep = sleep
        self._ids = itertools.count(random.randint(10_000, 1_000_000))
        self._buf = b""
        self._ser = None
        self.port_losses = 0
        # With --bridge: whether the bridge answered the last time the Notecard was silent.
        self.last_bridge_alive: Optional[bool] = None

    def _port(self):
        if self._ser is None:
            self._ser = self._opener()
        return self._ser

    def _lost(self, exc: Exception) -> None:
        self.port_losses += 1
        self._log(f"!! port lost ({exc}); reopening")
        try:
            self._ser.close()
        except Exception:  # noqa: BLE001
            pass
        self._ser = None
        self._buf = b""
        deadline = self._clock() + 60
        while self._clock() < deadline:
            self._sleep(2)
            try:
                self._port()
                self._log("   port reopened")
                return
            except Exception:  # noqa: BLE001
                pass
        raise SetupError("the port did not come back within 60 s")

    def resync(self) -> None:
        """Ends any partial line left on the port (by an earlier, aborted run) and discards
        whatever is waiting, so the first request starts clean."""
        junk = b""
        try:
            port = self._port()
            port.write(b"\n")
            deadline = self._clock() + 0.5
            while self._clock() < deadline:
                junk += port.read(512)
        except Exception as exc:  # noqa: BLE001
            self._lost(exc)
        self._buf = b""
        if junk.strip():
            self._log("   discarded on open: " + junk.decode(errors="replace").strip())

    def req(self, name: str, /, **args) -> Optional[dict]:
        """Sends one request. Returns the response, or None if none came in time."""
        rid = next(self._ids)
        text = json.dumps({"req": name, **args, "id": rid}, separators=(",", ":"))
        try:
            self._port().write(text.encode() + b"\n")
        except Exception as exc:  # noqa: BLE001 (serial.SerialException, OSError)
            self._lost(exc)
            return None
        self._log(">> " + text)
        deadline = self._clock() + self.timeout_s
        while self._clock() < deadline:
            try:
                chunk = self._port().read(512)
            except Exception as exc:  # noqa: BLE001
                self._lost(exc)
                return None
            self._buf += chunk
            while b"\n" in self._buf:
                raw, self._buf = self._buf.split(b"\n", 1)
                # A restart of the host or the Notecard leaves a NUL byte on the line, ahead
                # of the next reply (bench 2026-12-08).
                line = raw.decode(errors="replace").strip("\x00 \t\r")
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    self._log("   " + line)
                    continue
                if isinstance(obj, dict) and obj.get("id") == rid:
                    self._log("<< " + line)
                    return obj
                self._log("<< (not ours) " + line)
        self._log(f"!! no response to {name} within {self.timeout_s:.0f} s")
        if self.bridge:
            self.last_bridge_alive = self.bridge_alive()
            self._log("   bridge alive" if self.last_bridge_alive else "   !! the bridge did not answer either")
        return None

    def wait_resets(self, count: int, timeout_s: float) -> int:
        """Sends nothing, and reads until the port has gone away (the host was reset) `count`
        times, or `timeout_s` has passed. Returns how many resets were seen."""
        start = self.port_losses
        deadline = self._clock() + timeout_s
        while self.port_losses - start < count and self._clock() < deadline:
            try:
                chunk = self._port().read(512)
            except Exception as exc:  # noqa: BLE001
                self._lost(exc)
                continue
            if chunk.strip():
                self._log("   " + chunk.decode(errors="replace").strip())
        self._buf = b""
        return self.port_losses - start

    def need(self, name: str, /, **args) -> dict:
        """A request that must succeed: no answer, or an "err", is a setup error."""
        rsp = self.req(name, **args)
        if rsp is None:
            raise SetupError(f"no answer to {name}")
        if "err" in rsp:
            raise SetupError(f"{name}: {rsp['err']}")
        return rsp

    def bridge_alive(self) -> bool:
        """A serial bridge in ../bridge answers "#bridge?" itself, without
        passing it to the Notecard: proof that silence comes from the Notecard."""
        try:
            self._port().write(b"#bridge?\n")
            deadline = self._clock() + 2
            while self._clock() < deadline:
                self._buf += self._port().read(512)
                if b"#bridge v" in self._buf:
                    self._buf = b""
                    return True
        except Exception as exc:  # noqa: BLE001
            self._lost(exc)
        return False

    def close(self) -> None:
        if self._ser is not None:
            self._ser.close()


def file_ready(st: Optional[dict]) -> bool:
    """dfu.status says a host file is waiting. With ODFU configured, it says "outboard-ready"."""
    return bool(st) and st.get("mode") in WAITING


def odfu_held(rsp: Optional[dict]) -> Optional[bool]:
    """card.dfu's answer: True while ODFU is held off, None if there was no answer."""
    return None if rsp is None else bool(rsp.get("off"))


def snapshot(card: Card, log: Log, label: str) -> dict:
    """Logs the Notecard's state: every request in SNAPSHOT, and each environment variable
    on a line of its own. Variables starting with "_" are reserved for the Notecard."""
    log(f"--- Notecard state ({label})")
    state = {name: card.req(name) for name in SNAPSHOT}
    env = (state.get("env.get") or {}).get("body") or {}
    reserved = sorted(k for k in env if k.startswith("_"))
    log(f"    environment: {len(env)} variables; reserved (_): {', '.join(reserved) or 'none'}")
    for key in sorted(env):
        log(f"    env {key}={env[key]!r}")
    return state


# -- Notehub ---------------------------------------------------------------------------


def hub_update(status: dict) -> dict:
    """The newest host update in a GetDeviceDfuStatus answer, plus the requested version."""
    st = status.get("status") or {}
    upd = (st.get("updates") or [{}])[0] or {}
    return {"requested": st.get("requested_version"), "phase": upd.get("phase"),
            "status": upd.get("status", ""), "when": upd.get("datetime")}


def hub_summary(status: dict) -> str:
    u = hub_update(status)
    return f"requested={u['requested']} | {u['phase']} {u['status']} {u['when']}"


def build_binpack(payload: bytes, address: int, workdir: Path, name: str) -> bytes:
    """A binpack for ODFU_TARGET holding `payload` at `address`, made with the Notecard CLI."""
    raw = workdir / f"{name}.bin"
    raw.write_bytes(payload)
    out = workdir / f"{name}.binpack"
    subprocess.run(["notecard", "-output", str(out), "-binpack", ODFU_TARGET, f"0x{address:x}:{raw}"],
                   check=True, capture_output=True)
    return out.read_bytes()


def small_payload() -> bytes:
    """4 KB of a repeating text pattern: it packs to about 400 bytes."""
    unit = b"ODFU-REPRO-SMALL-PATTERN "
    return (unit * (4096 // len(unit) + 1))[:4096]


def random_payload(size: int = 32 * 1024) -> bytes:
    return os.urandom(size)


class Hub:
    def __init__(self, client: NotehubClient, device: str, log: Log):
        self.nh = client
        self.device = device
        self._log = log
        self.uploaded: list[str] = []

    def stage(self, filename: str, data: bytes, version: str) -> str:
        self.cancel()
        fw = self.nh.upload_host_firmware(filename, data, version=version, notes="odfu-hold repro")
        stored = fw.get("filename") or filename
        self.uploaded.append(stored)
        self.nh.queue_host_update(self.device, stored)
        self._log(f"Notehub: uploaded and queued {stored} ({len(data)} bytes, version {version})")
        return stored

    def status(self) -> dict:
        try:
            st = self.nh.device_dfu_status(self.device)
        except NotehubError as exc:
            self._log(f"Notehub: status failed: {exc}")
            return {}
        self._log("Notehub: " + hub_summary(st))
        return st

    def cancel(self) -> None:
        try:
            self.nh.cancel_host_update(self.device)
            self._log("Notehub: cancelled any open host update")
        except NotehubError as exc:
            self._log(f"Notehub: cancel failed ({exc})")

    def delete_uploads(self) -> None:
        for name in self.uploaded:
            try:
                self.nh.delete_firmware(name)
                self._log(f"Notehub: deleted {name}")
            except NotehubError as exc:
                self._log(f"Notehub: delete {name} failed: {exc}")
        self.uploaded = []


def hub_result(hub: Hub, version: str) -> dict:
    """Notehub's latest result for `version`, or {} if it isn't the requested version."""
    u = hub_update(hub.status())
    return u if u["requested"] == version else {}


# -- setup and cleanup -----------------------------------------------------------------


def preflight(card: Card, log: Log, args, ctx: Optional[dict] = None, need_hub: bool = False,
              need_time: bool = False) -> dict:
    """Checks that this is the right Notecard and that no host file is on its way, logs
    the Notecard's state, then sets up what every case needs:

    - card.dfu: name ODFU_TARGET, mode ODFU_PINS, host reset at startup off ("stop"), ODFU on
    - card.aux: off, so nothing else uses the AUX pins
    - dfu.status: downloads on, at the default voltage levels (vvalue)

    Returns the state found. Before changing anything, it records the card.dfu it found
    in ctx["was"], so that cleanup can put it back even if a later step fails."""
    card.resync()
    ver = card.req("card.version")
    if ver is None:
        raise SetupError("no answer to card.version: check --port and --baud")
    log(f"Notecard {ver.get('version')} {ver.get('sku')} {ver.get('device')}")
    if args.device and ver.get("device") != args.device:
        raise SetupError(f"--device is {args.device}, but this Notecard is {ver.get('device')}")
    state = snapshot(card, log, "before")
    was = state["card.dfu"]
    if was is None or "err" in was:
        raise SetupError(f"card.dfu: {was}")
    st = state["dfu.status"] or {}
    if st.get("mode") in IN_PROGRESS:
        raise SetupError(f"a host file is on the Notecard (dfu.status mode {st.get('mode')}). Turning ODFU on "
                         "would flash it. Cancel it in Notehub, then end it with "
                         '{"req":"dfu.status","stop":true,"err":"cancelled"} while ODFU is held off.')
    if need_time:
        t = state["card.time"] or {}
        if "err" in t or not t.get("time"):
            raise SetupError(f"the Notecard doesn't know the time ({t}): let it sync once first")
    if need_hub:
        mode = (state["hub.get"] or {}).get("mode")
        if mode in (None, "off"):
            raise SetupError(f"hub.get mode is {mode}: the Notecard won't reach Notehub")

    if ctx is not None:
        ctx["was"] = was
    log("--- setting up: ODFU on, AUX off, downloads on")
    setup = {"name": ODFU_TARGET, "stop": True}
    if ODFU_PINS:
        setup["mode"] = ODFU_PINS
    card.need("card.dfu", **setup)
    on = card.need("card.dfu", name=ODFU_TARGET, on=True)
    if on.get("off") or on.get("name") != ODFU_TARGET:
        raise SetupError(f"card.dfu on:true didn't take: {on}")
    card.need("card.aux", mode="off")
    card.need("dfu.status", on=True, vvalue=DFU_VVALUE_DEFAULT)
    return state


def restore_odfu(card: Card, log: Log, was: dict) -> None:
    """Puts card.dfu back as it was found: name, pins, host reset at startup, on or off."""
    if not was.get("name"):
        log("--- card.dfu had no name: resetting it")
        card.req("card.dfu", name="-")
        return
    log("--- putting card.dfu back as it was")
    req = {"name": was["name"]}
    if was.get("mode"):
        req["mode"] = was["mode"]
    req["stop" if was.get("stop") else "start"] = True
    req["off" if was.get("off") else "on"] = True
    card.req("card.dfu", **req)


def cleanup(card: Card, hub: Optional[Hub], log: Log, was: Optional[dict]) -> None:
    """Runs at the end of every case, whatever happened. Cancels the update in Notehub,
    deletes the uploads, ends any test file still on the Notecard (as an error, so that
    Notehub doesn't record a success), then puts card.dfu back."""
    log("--- cleaning up")
    if hub is not None:
        hub.cancel()
        hub.delete_uploads()
    if was is None:
        return
    st = card.req("dfu.status")
    if st is None:
        log("!! the Notecard isn't answering: card.dfu left as it is. Power cycle it, then check dfu.status: "
            "it may flash the test file at power-up.")
        return
    if st.get("mode") in IN_PROGRESS:
        log(f"    a test file is still on the Notecard (mode {st.get('mode')}): holding ODFU off and ending it")
        card.req("card.dfu", name=ODFU_TARGET, off=True)
        card.req("dfu.status", stop=True, err="odfu-repro: cancelled")
        st = card.req("dfu.status")
        if st is None or st.get("mode") in IN_PROGRESS:
            log("!! the test file is still there: ODFU left held off")
            return
    restore_odfu(card, log, was)


def run_case(case, card: Card, hub: Optional[Hub], log: Log, args, sleep=time.sleep, clock=time.monotonic) -> int:
    """Runs one case, then always cleans up and logs the state at the end."""
    ctx: dict = {}
    try:
        return case(card, hub, log, args, ctx, sleep=sleep, clock=clock)
    except SetupError as exc:
        log(f"SETUP: {exc}")
        return SETUP
    except (NotehubError, subprocess.CalledProcessError, OSError) as exc:
        log(f"SETUP: {type(exc).__name__}: {exc}")
        return SETUP
    finally:
        try:
            cleanup(card, hub, log, ctx.get("was"))
            if ctx.get("was") is not None and card.req("card.version") is not None:
                snapshot(card, log, "after")
        except SetupError as exc:
            log(f"!! cleanup: {exc}")


# -- the cases -------------------------------------------------------------------------


def case_hold_lapse(card: Card, hub, log: Log, args, ctx: dict, sleep=time.sleep, clock=time.monotonic) -> int:
    # preflight leaves ODFU on, so the only hold is this one.
    preflight(card, log, args, ctx, need_time=True)
    log(f"--- holding ODFU off for {args.seconds} s")
    rsp = card.need("card.dfu", name=ODFU_TARGET, off=True, seconds=args.seconds)
    if not rsp.get("off"):
        raise SetupError(f"the hold didn't take: {rsp}")
    start = clock()
    end = start + args.seconds + args.grace
    held = True
    while clock() < end:
        sleep(args.poll)
        held = odfu_held(card.req("card.dfu"))
        left = args.seconds - (clock() - start)
        log(f"    held={held}  ({'%.0f s left on the hold' % left if left > 0 else '%.0f s past its end' % -left})")
    if held is None:
        raise SetupError("no answer to the last card.dfu")
    if held:
        log(f"BUG (hold-lapse): card.dfu still reports off:true {args.grace} s after the {args.seconds} s hold ended")
        return BUG
    log("OK: the hold ended")
    return OK


def wait_ready(card: Card, log: Log, size: int, timeout_s: float, poll: float, sleep, clock) -> bool:
    """Waits for dfu.status to show our file, `size` bytes, waiting."""
    deadline = clock() + timeout_s
    while clock() < deadline:
        st = card.req("dfu.status")
        if file_ready(st):
            length = (st.get("body") or {}).get("length")
            if length not in (None, size):
                raise SetupError(f"the file waiting is {length} bytes, not ours ({size})")
            return True
        sleep(poll)
    return False


def case_release_hang(card: Card, hub: Hub, log: Log, args, ctx: dict, sleep=time.sleep, clock=time.monotonic) -> int:
    # preflight leaves ODFU on, with no hold.
    preflight(card, log, args, ctx, need_hub=True)
    version = f"odfu-repro-rand-{time.strftime('%Y%m%d%H%M%S')}"
    with tempfile.TemporaryDirectory() as tmp:
        data = build_binpack(random_payload(), args.address, Path(tmp), version)
    hold_start = None
    if args.no_hold:
        log("--- control: no hold, ODFU on throughout")
    elif getattr(args, "release_early", False):
        log("--- holding ODFU off (a plain switch, no seconds), then releasing it with no file waiting")
        if not card.need("card.dfu", name=ODFU_TARGET, off=True).get("off"):
            raise SetupError("the hold didn't take")
        if card.need("card.dfu", name=ODFU_TARGET, on=True).get("off"):
            raise SetupError("the release didn't take: card.dfu still reports off:true")
        log("    released; now queuing the file, so ODFU starts by itself once it has downloaded")
    else:
        log(f"--- holding ODFU off for {args.seconds} s")
        if not card.need("card.dfu", name=ODFU_TARGET, off=True, seconds=args.seconds).get("off"):
            raise SetupError("the hold didn't take")
        hold_start = clock()
    hub.stage(f"{version}.binpack", data, version)
    card.need("hub.sync")
    if args.no_hold or getattr(args, "release_early", False):
        return watch_after(card, hub, log, args, version, sleep, clock, note="")

    log("--- waiting for the Notecard to download the file (dfu.status mode outboard-ready)")
    if not wait_ready(card, log, len(data), args.ready_timeout, 10, sleep, clock):
        hub.status()
        raise SetupError(f"the file was not ready within {args.ready_timeout} s")
    log("    the file is ready and the hold is on")
    hub.status()

    hold_end = hold_start + args.seconds
    log(f"--- watching until {args.grace} s after the hold ends: ODFU should start when it ends")
    started_alone = False
    while clock() < hold_end + args.grace:
        sleep(15)
        held = odfu_held(card.req("card.dfu"))
        st = card.req("dfu.status")
        if st and not file_ready(st):
            started_alone = True
            log(f"    dfu.status left ready (mode {st.get('mode')}): ODFU started; held={held}")
            break
    hub.status()
    note = "" if started_alone else \
        f"hold-lapse: ODFU had not started {args.grace} s after the {args.seconds} s hold ended"
    if note:
        log(f"    NOTE ({note})")

    log("--- releasing the hold: card.dfu on:true")
    released = card.req("card.dfu", name=ODFU_TARGET, on=True)
    log(f"    released; reply has off={None if released is None else released.get('off')}")
    if args.quiet_after:
        log(f"    staying silent for {args.quiet_after} s")
        sleep(args.quiet_after)
    if getattr(args, "quiet_until_reset", False):
        log(f"    staying silent until ODFU has reset the host twice (into its bootloader, then back), "
            f"for at most {args.reset_timeout} s")
        seen = card.wait_resets(2, args.reset_timeout)
        log(f"    saw {seen} of 2 host resets; asking at once")
    return watch_after(card, hub, log, args, version, sleep, clock, note)


def watch_after(card: Card, hub: Hub, log: Log, args, version: str, sleep, clock, note: str) -> int:
    """Polls dfu.status for args.watch seconds, and Notehub every minute.

    BUG if the Notecard went more than args.hang_after seconds without answering. With
    --bridge, time while the bridge itself didn't answer isn't counted, and if that
    adds up to more than args.hang_after the run is inconclusive. OK only if the
    Notecard kept answering and Notehub reported our update completed; otherwise the
    run is inconclusive (SETUP)."""
    first = getattr(args, "first_request", "dfu.status")
    log(f"--- {first if first != 'dfu.status' else ''}{', then ' if first != 'dfu.status' else ''}"
        f"dfu.status every {args.poll} s for {args.watch} s")
    end = clock() + args.watch
    last_answer = clock()
    longest_gap = 0.0
    next_hub = clock()
    completed = False
    bridge_down = 0.0
    while clock() < end:  # watch the whole time: on the bench the hang followed a good flash
        name, first = first, "dfu.status"
        if card.req(name) is not None:
            longest_gap = max(longest_gap, clock() - last_answer)
            last_answer = clock()
        elif card.bridge and card.last_bridge_alive is False:
            log("    the bridge is silent too: this time isn't counted")
            bridge_down += clock() - last_answer
            last_answer = clock()
        if clock() >= next_hub:
            completed = completed or hub_result(hub, version).get("phase") == "completed"
            next_hub = clock() + 60
        sleep(args.poll)
    longest_gap = max(longest_gap, clock() - last_answer)
    completed = completed or hub_result(hub, version).get("phase") == "completed"
    log(f"    longest time without an answer: {longest_gap:.0f} s; port losses: {card.port_losses}; "
        f"Notehub completed: {completed}")
    if note:
        log(f"    NOTE ({note})")
    if longest_gap > args.hang_after:
        log(f"BUG (release-hang): the Notecard stopped answering for {longest_gap:.0f} s "
            f"({'with no hold' if args.no_hold else 'after a release with no file waiting' if getattr(args, 'release_early', False) else 'after the release'}). "
            "A power cycle recovers it.")
        return BUG
    if bridge_down > args.hang_after:
        log(f"INCONCLUSIVE: the bridge itself was silent for {bridge_down:.0f} s, so the Notecard couldn't be checked")
        return SETUP
    if not completed:
        log("INCONCLUSIVE: the Notecard kept answering, but Notehub never reported the update completed")
        return SETUP
    log("OK: the Notecard kept answering, and the update completed")
    return OK


def wait_hub_terminal(hub: Hub, version: str, timeout_s: float, sleep, clock) -> dict:
    deadline = clock() + timeout_s
    while clock() < deadline:
        sleep(15)
        u = hub_result(hub, version)
        if u.get("phase") in ("completed", "error"):
            return u
    return {}


def case_small_binpack(card: Card, hub: Hub, log: Log, args, ctx: dict, sleep=time.sleep, clock=time.monotonic) -> int:
    # preflight leaves ODFU on, with no hold.
    preflight(card, log, args, ctx, need_hub=True)
    stamp = time.strftime("%Y%m%d%H%M%S")
    arms = (("control", random_payload()), ("small", small_payload()), ("random-4k", random_payload(4096)))
    packs = {}
    with tempfile.TemporaryDirectory() as tmp:
        for label, payload in arms:
            packs[label] = (len(payload), build_binpack(payload, args.address, Path(tmp), f"odfu-repro-{label}-{stamp}"))
    results = {}
    for label, (size, data) in packs.items():
        version = f"odfu-repro-{label}-{stamp}"
        log(f"--- {label}: {size} bytes at 0x{args.address:x}, {len(data)} bytes packed")
        hub.stage(f"{version}.binpack", data, version)
        card.need("hub.sync")
        results[label] = wait_hub_terminal(hub, version, args.watch, sleep, clock)
        card.req("dfu.status")
        log(f"    {label}: {results[label] or 'no result within %d s' % args.watch}")
        if label == "control" and results[label].get("phase") != "completed":
            log("INCONCLUSIVE: the 32 KB control didn't complete, so ODFU isn't working here")
            return SETUP
    small = results["small"]
    log(f"    4 KB random, {len(packs['random-4k'][1])} bytes packed: {results['random-4k'] or 'no result'}")
    if not small:
        log("INCONCLUSIVE: no result for the small binpack")
        return SETUP
    if small.get("phase") == "error" and "outside the range" in small.get("status", ""):
        log("BUG (small-binpack): the small binpack failed with 'get is outside the range of dfu object "
            "size'; the 32 KB control completed")
        return BUG
    log(f"OK: the small binpack did not fail that way: {small}")
    return OK


def case_hold_restart(card: Card, hub, log: Log, args, ctx: dict, sleep=time.sleep, clock=time.monotonic) -> int:
    """Does a hold (card.dfu off:true, no seconds) survive a Notecard restart? Not a bug
    check: it logs the answer, and exits 0 either way."""
    how = getattr(args, "restart", "request")
    name = getattr(args, "usb_device", None)
    if how == "power" and not name:
        raise SetupError("--restart power needs --usb-device NAME")
    # preflight leaves ODFU on, with no hold and no file waiting.
    preflight(card, log, args, ctx)
    log("--- holding ODFU off (a plain switch, no seconds)")
    if not card.need("card.dfu", name=ODFU_TARGET, off=True).get("off"):
        raise SetupError("the hold didn't take")
    if how == "power":
        log(f"--- power cycling the board ({name})")
        subprocess.run(["usb-device", "off", name], check=True)
        sleep(8)
        subprocess.run(["usb-device", "on", name], check=True)
    else:
        log("--- restarting the Notecard: card.restart")
        card.req("card.restart")
    sleep(10)
    deadline = clock() + 120
    while card.req("card.version") is None:
        if clock() >= deadline:
            raise SetupError("the Notecard didn't answer within 120 s of the restart")
        sleep(5)
    held = odfu_held(card.req("card.dfu"))
    if held is None:
        raise SetupError("no answer to card.dfu after the restart")
    card.req("dfu.status")
    log(f"RESULT: the hold {'survived' if held else 'was cleared by'} the restart ({how})")
    return OK


# -- main ------------------------------------------------------------------------------

CASES = {"hold-lapse": case_hold_lapse, "release-hang": case_release_hang, "small-binpack": case_small_binpack,
         "hold-restart": case_hold_restart}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", required=True, help="the Notecard's request port")
    p.add_argument("--baud", type=int, default=9600)
    p.add_argument("--device", required=True,
                   help="the Notecard's device UID (dev:...): checked against card.version, and used in Notehub")
    p.add_argument("--address", type=lambda s: int(s, 0), default=DEFAULT_ADDRESS,
                   help=f"flash address for the test binpacks; pick one the host doesn't use (default 0x{DEFAULT_ADDRESS:x})")
    p.add_argument("--bridge", action="store_true",
                   help="the port is a serial bridge: when the Notecard is silent, check the bridge answers")
    p.add_argument("--out", type=Path, default=HERE / "results")
    sub = p.add_subparsers(dest="case", required=True)
    h = sub.add_parser("hold-lapse")
    h.add_argument("--seconds", type=int, default=60, help="the hold's length")
    h.add_argument("--grace", type=int, default=60, help="how long to watch after it should end")
    h.add_argument("--poll", type=float, default=15)
    r = sub.add_parser("release-hang")
    r.add_argument("--seconds", type=int, default=120, help="the hold's length")
    r.add_argument("--grace", type=int, default=60)
    r.add_argument("--ready-timeout", type=int, default=600)
    r.add_argument("--no-hold", action="store_true",
                   help="the control: ODFU on throughout, no hold and no release")
    r.add_argument("--quiet-after", type=float, default=0,
                   help="seconds to stay silent after the release before polling dfu.status")
    r.add_argument("--first-request", default="dfu.status",
                   help="the first request after the release (later ones are dfu.status), e.g. card.version")
    r.add_argument("--quiet-until-reset", action="store_true",
                   help="after the release, stay silent until ODFU has reset the host twice, then ask at once "
                        "(as a host would at boot); needs a bridge on the host")
    r.add_argument("--reset-timeout", type=float, default=120,
                   help="with --quiet-until-reset, give up waiting for the resets after this long")
    r.add_argument("--release-early", action="store_true",
                   help="hold ODFU off, release it with no file waiting, then queue the file")
    r.add_argument("--poll", type=float, default=5)
    r.add_argument("--watch", type=int, default=600)
    r.add_argument("--hang-after", type=int, default=120,
                   help="no answer for this long counts as a hang")
    t = sub.add_parser("hold-restart")
    t.add_argument("--restart", choices=("request", "power"), default="request",
                   help="card.restart, or power cycle the board with usb-device")
    t.add_argument("--usb-device", help="the board's usb-device name, for --restart power")
    s = sub.add_parser("small-binpack")
    s.add_argument("--watch", type=int, default=600, help="seconds to wait for each result")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    run_dir = args.out / f"{time.strftime('%Y%m%d-%H%M%S')}-{args.case}"
    run_dir.mkdir(parents=True, exist_ok=True)
    log = Log(run_dir / "run.log")
    log(f"case {args.case}; ODFU target {ODFU_TARGET}; log in {run_dir}")
    card = Card(lambda: open_port(args.port, args.baud), log, bridge=args.bridge)
    hub = None
    try:
        if args.case not in ("hold-lapse", "hold-restart"):
            token, project = os.environ.get("NOTEHUB_TOKEN"), os.environ.get("NOTEHUB_PROJECT")
            if not token or not project:
                log("SETUP: set NOTEHUB_TOKEN and NOTEHUB_PROJECT")
                return SETUP
            hub = Hub(NotehubClient(token, project), args.device, log)
        return run_case(CASES[args.case], card, hub, log, args)
    finally:
        card.close()


if __name__ == "__main__":
    sys.exit(main())
