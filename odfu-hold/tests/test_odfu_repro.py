"""Offline tests: a simulated Notecard and Notehub on a fake serial port and a fake clock.

The simulation covers the setup the tool must establish (it starts from a Notecard that
isn't set up for ODFU), the bugs (a hold that never lapses, a hang after the release, a
small binpack that fails), and the ways a run can go wrong without the bug (no download,
an error reply, a dead bridge, an exception mid-run).
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import odfu_repro as r  # noqa: E402

DEVICE = "dev:test"


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakePort:
    """A serial port in front of `handler(req) -> dict | None` (None: silence). With
    `bridge`, it also answers "#bridge?" while `bridge_up` is true."""

    def __init__(self, clock, handler, bridge=False):
        self.clock = clock
        self.handler = handler
        self.bridge = bridge
        self.bridge_up = True
        self.out = b""
        self.sent = []

    def write(self, data):
        if data.startswith(b"#bridge?"):
            if self.bridge and self.bridge_up:
                self.out += b"#bridge v1 board=test\n"
            return len(data)
        if not data.strip():
            return len(data)
        req = json.loads(data)
        self.sent.append(req)
        rsp = self.handler(req)
        if rsp is not None:
            self.out += b"trace line\n" + json.dumps({**rsp, "id": req["id"]}).encode() + b"\n"
        return len(data)

    def read(self, n):
        self.clock.t += 0.1
        chunk, self.out = self.out[:n], self.out[n:]
        return chunk

    def close(self):
        pass

    def reqs(self, name):
        return [{k: v for k, v in q.items() if k != "id"} for q in self.sent if q["req"] == name]


class Hub:
    """Notehub for one device: an update is queued, downloaded at the next hub.sync, then
    reported ready, completed or error."""

    def __init__(self):
        self.device = DEVICE
        self.queued = None      # (version, size)
        self.phase = None
        self.status_text = ""
        self.cancelled = 0
        self.deleted = []
        self.fail_stage = False

    def stage(self, filename, data, version):
        if self.fail_stage:
            raise r.NotehubError("upload failed")
        self.queued = (version, len(data))
        self.phase, self.status_text = "pending", ""
        return filename

    def status(self):
        return {"status": {"requested_version": self.queued and self.queued[0],
                           "updates": [{"phase": self.phase, "status": self.status_text, "datetime": "t"}]}}

    def cancel(self):
        self.cancelled += 1

    def delete_uploads(self):
        self.deleted.append(True)


class Notecard:
    """Enough of a Notecard for the cases. Defaults: a fresh Notecard, no ODFU configured."""

    def __init__(self, clock, hub=None, lapses=True, hangs=False, small_fails=False, downloads=True,
                 hangs_after_any_release=False, hold_survives_restart=True):
        self.clock = clock
        self.hub = hub
        self.lapses = lapses            # card.dfu off:true seconds:N ends after N
        self.hangs = hangs              # a request just after on:true releases a waiting file hangs it
        self.small_fails = small_fails  # a binpack under 1000 bytes fails ODFU
        self.downloads = downloads      # hub.sync downloads a queued file
        self.hangs_after_any_release = hangs_after_any_release  # any released hold: the next ODFU hangs it
        self.hold_survives_restart = hold_survives_restart      # card.restart keeps card.dfu off:true
        self.released = False
        self.restarts = 0
        self.hang_window = 5            # seconds after the release in which a request hangs it
        self.name = None
        self.off = False
        self.off_until = None
        self.stop = False
        self.mode = None
        self.aux = "gpio"
        self.dfu_on = False
        self.vvalue = "usb:1;high:0;normal:0;low:0;dead:0"
        self.st = {"mode": "error", "status": "bad_magic"}   # stale state from long ago
        self.size = None
        self.dead = False
        self.release_at = None
        self.err = {}                   # req name -> err text
        self.time = 1795196680
        self.hub_mode = "periodic"

    def flash(self):
        version, size = self.hub.queued
        if self.small_fails and size < 1000:
            self.st = {"mode": "error", "status": "get is outside the range of DFU object size"}
            self.hub.phase, self.hub.status_text = "error", f"get is outside the range of DFU object size ({size})"
        else:
            self.st = {"mode": "completed", "status": "successful outboard firmware update"}
            self.hub.phase, self.hub.status_text = "completed", "successful outboard firmware update"

    def restart(self):
        self.restarts += 1
        if not self.hold_survives_restart:
            self.off, self.off_until = False, None

    def held(self):
        if self.lapses and self.off_until is not None and self.clock.t >= self.off_until:
            self.off, self.off_until = False, None
            if self.st["mode"] == "outboard-ready":
                self.flash()
        return self.off

    def __call__(self, req):
        if self.dead:
            return None
        if self.release_at is not None:
            if self.clock.t - self.release_at < self.hang_window:
                self.dead = True
                return None
            self.release_at = None
        name = req["req"]
        if name in self.err:
            return {"err": self.err[name]}
        if name == "card.version":
            return {"version": "notecard-11.4.1.17828", "device": DEVICE, "sku": "NOTE-WBNAW"}
        if name == "card.dfu":
            if req.get("name") == "-":
                self.name, self.mode, self.stop, self.off = None, None, False, False
            elif req.get("name"):
                self.name = req["name"]
            if "mode" in req:
                self.mode = req["mode"]
            if req.get("stop"):
                self.stop = True
            if req.get("start"):
                self.stop = False
            if req.get("off"):
                self.off = True
                self.off_until = self.clock.t + req["seconds"] if req.get("seconds") else None
            elif req.get("on"):
                if self.off:
                    self.released = True
                self.off, self.off_until = False, None
                if self.st["mode"] == "outboard-ready":
                    self.flash()
                    if self.hangs:
                        self.release_at = self.clock.t
            self.held()
            rsp = {k: v for k, v in (("name", self.name), ("mode", self.mode)) if v}
            return {**rsp, **({"stop": True} if self.stop else {}), **({"off": True} if self.off else {})}
        if name == "dfu.status":
            if req.get("on"):
                self.dfu_on = True
            if "vvalue" in req:
                self.vvalue = req["vvalue"]
            if req.get("stop"):
                self.st = ({"mode": "error", "status": req["err"]} if req.get("err")
                           else {"mode": "completed", "status": "successful firmware update"})
            self.held()
            return {**self.st, "on": self.dfu_on, "vvalue": self.vvalue}
        if name == "card.aux":
            if "mode" in req:
                self.aux = req["mode"]
            return {"mode": self.aux}
        if name == "hub.sync":
            if self.hub and self.hub.queued and self.downloads and self.dfu_on:
                self.size = self.hub.queued[1]
                self.st = {"mode": "outboard-ready", "status": "successfully downloaded",
                           "body": {"length": self.size}}
                self.hub.phase, self.hub.status_text = "ready", "successfully downloaded"
                if not self.held() and self.name:
                    self.flash()
                    if self.hangs_after_any_release and self.released:
                        self.release_at = self.clock.t
            return {}
        if name == "card.restart":
            self.restart()
            return {}
        if name == "hub.get":
            return {"mode": self.hub_mode, "product": "com.example:test"}
        if name == "card.time":
            return {"time": self.time} if self.time else {"err": "time is not yet set {no-time}"}
        if name == "env.get":
            return {"body": {"_aux_en": "1", "app_var": "x"}, "time": 1}
        return {}


def setup(**kw):
    clock = Clock()
    hub = Hub()
    nc = Notecard(clock, hub, **kw)
    port = FakePort(clock, nc)
    log = r.Log(None, clock=clock.now)
    card = r.Card(lambda: port, log, clock=clock.now, sleep=clock.sleep)
    return clock, hub, nc, port, log, card


def args(**kw):
    base = dict(device=DEVICE, address=0x800000, seconds=120, grace=60, poll=5, watch=600,
                hang_after=120, ready_timeout=600, quiet_after=0, no_hold=False, case="release-hang",
                first_request="dfu.status", release_early=False, quiet_until_reset=False, reset_timeout=120, restart="request", usb_device=None)
    return SimpleNamespace(**{**base, **kw})


@pytest.fixture(autouse=True)
def no_cli(monkeypatch):
    """The Notecard CLI isn't needed: a binpack is the payload, a little smaller."""
    monkeypatch.setattr(r, "build_binpack", lambda payload, address, workdir, name: payload[: max(len(payload) // 10, 400)]
                        if payload == r.small_payload() else payload)


def run(case, clock, hub, card, log, a):
    return r.run_case(case, card, hub, log, a, sleep=clock.sleep, clock=clock.now)


# -- the request port ------------------------------------------------------------------


def test_req_matches_its_id_and_skips_trace():
    clock = Clock()
    port = FakePort(clock, lambda req: {"version": "notecard-11.4.1"})
    card = r.Card(lambda: port, r.Log(None, clock=clock.now), clock=clock.now, sleep=clock.sleep)
    assert card.req("card.version") == {"version": "notecard-11.4.1", "id": port.sent[0]["id"]}


def test_req_returns_none_on_silence():
    clock = Clock()
    port = FakePort(clock, lambda req: None)
    card = r.Card(lambda: port, r.Log(None, clock=clock.now), clock=clock.now, sleep=clock.sleep)
    assert card.req("dfu.status") is None
    assert clock.t >= 10


class NulPrefixPort(FakePort):
    """Puts a NUL byte in front of each reply, as the UART does after the host or the
    Notecard restarts (bench 2026-12-08: '\\x00{"id":100751}')."""

    def write(self, data):
        before = len(self.out)
        n = super().write(data)
        if len(self.out) > before:
            reply = self.out[before:].split(b"\n")[1]
            self.out = self.out[:before] + b"\x00" + reply + b"\n"
        return n


def test_req_accepts_a_reply_after_a_nul_byte():
    clock = Clock()
    port = NulPrefixPort(clock, lambda req: {})
    card = r.Card(lambda: port, r.Log(None, clock=clock.now), clock=clock.now, sleep=clock.sleep)
    assert card.req("hub.sync") == {"id": port.sent[0]["id"]}


def test_resync_discards_leftover_bytes():
    clock = Clock()
    port = FakePort(clock, lambda req: {"ok": 1})
    port.out = b'{"id":1,"half a line'
    card = r.Card(lambda: port, r.Log(None, clock=clock.now), clock=clock.now, sleep=clock.sleep)
    card.resync()
    assert card.req("card.version") == {"ok": 1, "id": port.sent[0]["id"]}


def test_need_raises_on_err():
    clock = Clock()
    port = FakePort(clock, lambda req: {"err": "nope"})
    card = r.Card(lambda: port, r.Log(None, clock=clock.now), clock=clock.now, sleep=clock.sleep)
    with pytest.raises(r.SetupError, match="nope"):
        card.need("card.dfu", off=True)


def test_bridge_state_is_recorded_on_silence():
    clock = Clock()
    port = FakePort(clock, lambda req: None, bridge=True)
    card = r.Card(lambda: port, r.Log(None, clock=clock.now), clock=clock.now, sleep=clock.sleep, bridge=True)
    assert card.req("dfu.status") is None
    assert card.last_bridge_alive is True
    port.bridge_up = False
    card.req("dfu.status")
    assert card.last_bridge_alive is False


# -- preflight: the state every case starts from ---------------------------------------


def test_preflight_sets_up_odfu_and_downloads_on_a_fresh_notecard():
    clock, hub, nc, port, log, card = setup()
    r.preflight(card, log, args())
    assert nc.name == r.ODFU_TARGET and not nc.off
    assert nc.mode == r.ODFU_PINS and nc.stop
    assert nc.aux == "off"
    assert nc.dfu_on and nc.vvalue == r.DFU_VVALUE_DEFAULT


def test_preflight_logs_the_whole_environment(capsys):
    clock, hub, nc, port, log, card = setup()
    r.preflight(card, log, args())
    out = capsys.readouterr().out
    assert "reserved (_): _aux_en" in out
    assert "env app_var='x'" in out
    for name in r.SNAPSHOT:
        assert {"req": name} in port.reqs(name)


@pytest.mark.parametrize("mode", ["ready", "outboard-ready", "downloading"])
def test_preflight_refuses_a_file_in_progress(mode):
    clock, hub, nc, port, log, card = setup()
    nc.st = {"mode": mode}
    with pytest.raises(r.SetupError):
        r.preflight(card, log, args())
    assert not port.reqs("card.dfu")[1:], "nothing was changed"


def test_preflight_refuses_another_device():
    clock, hub, nc, port, log, card = setup()
    with pytest.raises(r.SetupError, match="dev:other"):
        r.preflight(card, log, args(device="dev:other"))


def test_preflight_refuses_hub_off_when_notehub_is_needed():
    clock, hub, nc, port, log, card = setup()
    nc.hub_mode = "off"
    with pytest.raises(r.SetupError, match="hub"):
        r.preflight(card, log, args(), need_hub=True)


# -- hold-lapse ------------------------------------------------------------------------


@pytest.mark.parametrize("lapses,expected", [(True, r.OK), (False, r.BUG)])
def test_hold_lapse_verdict(lapses, expected):
    clock, hub, nc, port, log, card = setup(lapses=lapses)
    assert run(r.case_hold_lapse, clock, None, card, log, args(seconds=60, poll=15)) == expected
    assert not nc.off, "ODFU is left as found: on"


def test_hold_lapse_is_setup_when_the_hold_does_not_take():
    clock, hub, nc, port, log, card = setup(lapses=False)
    real = nc.__call__

    def no_hold(req):
        rsp = real(req)
        if req["req"] == "card.dfu" and req.get("seconds"):
            nc.off = False
            return {"name": "esp32"}
        return rsp
    port.handler = no_hold
    assert run(r.case_hold_lapse, clock, None, card, log, args(seconds=60, poll=15)) == r.SETUP


def test_hold_lapse_needs_the_notecard_time():
    clock, hub, nc, port, log, card = setup()
    nc.time = None
    assert run(r.case_hold_lapse, clock, None, card, log, args(seconds=60, poll=15)) == r.SETUP


# -- release-hang ----------------------------------------------------------------------


def test_release_hang_bug():
    clock, hub, nc, port, log, card = setup(lapses=False, hangs=True)
    assert run(r.case_release_hang, clock, hub, card, log, args()) == r.BUG
    assert hub.cancelled and hub.deleted


def test_release_hang_quiet_after_is_ok_even_though_the_hold_latched(capsys):
    clock, hub, nc, port, log, card = setup(lapses=False, hangs=True)
    assert run(r.case_release_hang, clock, hub, card, log, args(quiet_after=120)) == r.OK
    assert "hold-lapse" in capsys.readouterr().out


def test_release_hang_no_hold_control_is_ok():
    clock, hub, nc, port, log, card = setup(lapses=False, hangs=True)
    assert run(r.case_release_hang, clock, hub, card, log, args(no_hold=True)) == r.OK
    assert not any(q.get("off") for q in port.reqs("card.dfu")[:-1])


def test_release_hang_first_request_can_be_another_request():
    clock, hub, nc, port, log, card = setup(lapses=False, hangs=True)
    assert run(r.case_release_hang, clock, hub, card, log, args(first_request="card.version")) == r.BUG
    hold = next(i for i, q in enumerate(port.sent) if q.get("seconds"))
    release = next(i for i, q in enumerate(port.sent) if i > hold and q["req"] == "card.dfu" and q.get("on"))
    assert port.sent[release + 1]["req"] == "card.version"


def test_release_hang_starts_from_on_even_if_held():
    clock, hub, nc, port, log, card = setup(lapses=False)
    nc.name, nc.off = "esp32", True
    run(r.case_release_hang, clock, hub, card, log, args(quiet_after=120))
    dfu = port.reqs("card.dfu")
    first_on = next(i for i, q in enumerate(dfu) if q.get("on"))
    first_hold = next(i for i, q in enumerate(dfu) if q.get("seconds"))
    assert first_on < first_hold


def test_release_hang_is_setup_when_nothing_downloads():
    clock, hub, nc, port, log, card = setup(downloads=False)
    assert run(r.case_release_hang, clock, hub, card, log, args()) == r.SETUP


def test_release_hang_no_hold_is_setup_when_odfu_never_completes():
    clock, hub, nc, port, log, card = setup(downloads=False)
    assert run(r.case_release_hang, clock, hub, card, log, args(no_hold=True)) == r.SETUP


def test_release_hang_silence_with_a_dead_bridge_is_not_a_hang():
    clock, hub, nc, port, log, card = setup(lapses=False, hangs=True)
    port.bridge = True
    port.bridge_up = False
    card.bridge = True
    assert run(r.case_release_hang, clock, hub, card, log, args()) == r.SETUP


def test_release_hang_with_a_bridge_up_is_a_hang():
    clock, hub, nc, port, log, card = setup(lapses=False, hangs=True)
    port.bridge = True
    card.bridge = True
    assert run(r.case_release_hang, clock, hub, card, log, args()) == r.BUG


def test_release_early_releases_before_the_file_is_queued():
    clock, hub, nc, port, log, card = setup(lapses=False, hangs=True)
    assert run(r.case_release_hang, clock, hub, card, log, args(release_early=True, poll=0.2)) == r.OK
    hold = next(i for i, q in enumerate(port.sent) if q["req"] == "card.dfu" and q.get("off"))
    assert "seconds" not in port.sent[hold], "the hold is a plain switch"
    release = next(i for i, q in enumerate(port.sent) if i > hold and q["req"] == "card.dfu" and q.get("on"))
    sync = next(i for i, q in enumerate(port.sent) if q["req"] == "hub.sync")
    assert hold < release < sync


def test_release_early_is_a_bug_if_any_release_hangs_the_next_odfu():
    clock, hub, nc, port, log, card = setup(lapses=False, hangs_after_any_release=True)
    assert run(r.case_release_hang, clock, hub, card, log, args(release_early=True, poll=0.2)) == r.BUG


def test_release_early_is_setup_if_the_release_does_not_take():
    clock, hub, nc, port, log, card = setup(lapses=False)
    real = nc.__call__

    def sticky(req):
        rsp = real(req)
        if req["req"] == "card.dfu" and req.get("on") and nc.released:
            nc.off = True
            return {**rsp, "off": True}
        return rsp
    port.handler = sticky
    assert run(r.case_release_hang, clock, hub, card, log, args(release_early=True)) == r.SETUP
    assert hub.queued is None, "nothing was queued"


class ResettingPort(FakePort):
    """A bridge port that goes away (the host is reset) at the given times after `armed`."""

    def __init__(self, clock, handler, drops):
        super().__init__(clock, handler, bridge=True)
        self.drops = list(drops)
        self.armed = None

    def read(self, n):
        if self.armed is not None and self.drops and self.clock.t >= self.armed + self.drops[0]:
            self.drops.pop(0)
            raise OSError("Device not configured")
        return super().read(n)


def resetting_setup(drops, **kw):
    clock, hub, nc, port, log, card = setup(**kw)
    port = ResettingPort(clock, nc, drops)
    card = r.Card(lambda: port, log, clock=clock.now, sleep=clock.sleep, bridge=True)
    real = nc.__call__

    def arm(req):
        if req["req"] == "card.dfu" and req.get("on") and nc.st["mode"] == "outboard-ready":
            port.armed = clock.t
        return real(req)
    port.handler = arm
    return clock, hub, nc, port, log, card


def test_quiet_until_reset_waits_for_both_host_resets_then_asks_at_once():
    clock, hub, nc, port, log, card = resetting_setup([1, 14], lapses=False, hangs=True)
    assert run(r.case_release_hang, clock, hub, card, log, args(quiet_until_reset=True)) == r.OK
    release = next(i for i, q in enumerate(port.sent) if q["req"] == "card.dfu" and q.get("on") and i > 20)
    assert port.sent[release + 1]["req"] == "dfu.status"
    assert card.port_losses == 2
    assert not port.drops


def test_quiet_until_reset_is_a_bug_if_the_first_request_after_the_restart_hangs_it():
    clock, hub, nc, port, log, card = resetting_setup([1, 14], lapses=False, hangs=True)
    nc.hang_window = 30
    assert run(r.case_release_hang, clock, hub, card, log, args(quiet_until_reset=True)) == r.BUG


def test_quiet_until_reset_gives_up_waiting_after_the_timeout(capsys):
    clock, hub, nc, port, log, card = resetting_setup([], lapses=False, hangs=True)
    assert run(r.case_release_hang, clock, hub, card, log, args(quiet_until_reset=True, reset_timeout=60)) == r.OK
    assert "0 of 2 host resets" in capsys.readouterr().out


# -- hold-restart ----------------------------------------------------------------------


@pytest.mark.parametrize("survives", [True, False])
def test_hold_restart_reports_whether_the_hold_survives(survives, capsys):
    clock, hub, nc, port, log, card = setup(hold_survives_restart=survives)
    assert run(r.case_hold_restart, clock, None, card, log, args(case="hold-restart")) == r.OK
    assert nc.restarts == 1
    out = capsys.readouterr().out
    assert ("survived" if survives else "cleared") in out
    hold = next(q for q in port.reqs("card.dfu") if q.get("off"))
    assert "seconds" not in hold
    assert not nc.off, "ODFU is left as found: on"


def test_hold_restart_by_power_cycle_uses_usb_device(monkeypatch):
    clock, hub, nc, port, log, card = setup()
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[:2] == ["usb-device", "on"]:
            nc.restart()
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(r.subprocess, "run", fake_run)
    a = args(case="hold-restart", restart="power", usb_device="my-board")
    assert run(r.case_hold_restart, clock, None, card, log, a) == r.OK
    assert calls == [["usb-device", "off", "my-board"], ["usb-device", "on", "my-board"]]
    assert not port.reqs("card.restart")


def test_hold_restart_power_needs_the_usb_device_name():
    clock, hub, nc, port, log, card = setup()
    assert run(r.case_hold_restart, clock, None, card, log, args(case="hold-restart", restart="power")) == r.SETUP


def test_hold_restart_is_setup_if_the_notecard_does_not_come_back():
    clock, hub, nc, port, log, card = setup()
    real = nc.__call__

    def dies(req):
        if req["req"] == "card.restart":
            nc.dead = True
            return None
        return real(req)
    port.handler = dies
    assert run(r.case_hold_restart, clock, None, card, log, args(case="hold-restart")) == r.SETUP


# -- small-binpack ---------------------------------------------------------------------


def test_small_binpack_bug_needs_the_control_to_complete():
    clock, hub, nc, port, log, card = setup(small_fails=True)
    assert run(r.case_small_binpack, clock, hub, card, log, args(case="small-binpack")) == r.BUG


def test_small_binpack_ok_when_it_flashes():
    clock, hub, nc, port, log, card = setup()
    assert run(r.case_small_binpack, clock, hub, card, log, args(case="small-binpack")) == r.OK


def test_small_binpack_is_setup_with_no_result():
    clock, hub, nc, port, log, card = setup(downloads=False)
    assert run(r.case_small_binpack, clock, hub, card, log, args(case="small-binpack")) == r.SETUP


def test_small_binpack_sets_odfu_up_on_a_fresh_notecard():
    clock, hub, nc, port, log, card = setup(small_fails=True)
    run(r.case_small_binpack, clock, hub, card, log, args(case="small-binpack"))
    assert any(q.get("name") == r.ODFU_TARGET and q.get("on") for q in port.reqs("card.dfu"))


# -- cleanup ---------------------------------------------------------------------------


def test_an_exception_after_the_hold_restores_odfu_and_cancels():
    clock, hub, nc, port, log, card = setup(lapses=False)
    hub.fail_stage = True
    assert run(r.case_release_hang, clock, hub, card, log, args()) == r.SETUP
    assert not nc.off, "the hold was released"
    assert hub.cancelled and hub.deleted


def test_a_waiting_file_is_dropped_before_odfu_is_turned_back_on():
    clock, hub, nc, port, log, card = setup(lapses=False)
    nc.name = "esp32"
    r.preflight(card, log, args())
    was = {"name": "esp32"}
    nc.off = True
    nc.st = {"mode": "outboard-ready"}
    hub.queued = ("v", 33000)
    r.cleanup(card, hub, log, was)
    stops = [q for q in port.reqs("dfu.status") if q.get("stop")]
    assert stops and stops[0].get("err"), "dropped as an error, not reported as a success"
    assert nc.st["mode"] == "error" and not nc.off
    assert hub.phase != "completed"


def test_restore_resets_odfu_that_was_not_configured():
    clock, hub, nc, port, log, card = setup()
    r.restore_odfu(card, log, {})
    assert port.reqs("card.dfu")[-1] == {"req": "card.dfu", "name": "-"}


def test_restore_puts_back_the_original_fields():
    clock, hub, nc, port, log, card = setup()
    r.restore_odfu(card, log, {"name": "stm32", "mode": "altdfu", "off": True})
    assert port.reqs("card.dfu")[-1] == {"req": "card.dfu", "name": "stm32", "mode": "altdfu", "start": True,
                                         "off": True}


def test_a_failed_setup_step_still_restores_odfu():
    clock, hub, nc, port, log, card = setup()
    nc.name, nc.off = "esp32", True
    nc.err["card.aux"] = "aux busy"
    assert run(r.case_small_binpack, clock, hub, card, log, args(case="small-binpack")) == r.SETUP
    restore = [q for q in port.reqs("card.dfu") if "start" in q or "stop" in q][-1]
    assert restore.get("off") is True and nc.off, "put back as found: held off"


# -- Notehub and payloads --------------------------------------------------------------


def test_hub_update_reads_the_newest_update():
    st = {"status": {"requested_version": "v1",
                     "updates": [{"phase": "error", "status": "get is outside the range", "datetime": "t"}]}}
    assert r.hub_update(st) == {"requested": "v1", "phase": "error",
                                "status": "get is outside the range", "when": "t"}
    assert r.hub_update({})["phase"] is None


def test_small_payload_is_4k_and_compressible():
    import zlib
    data = r.small_payload()
    assert len(data) == 4096
    assert len(zlib.compress(data)) < 200
