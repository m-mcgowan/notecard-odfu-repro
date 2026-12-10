"""The redaction applied to run logs before they are kept as evidence."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from redact import redact  # noqa: E402


def test_local_path_keeps_only_the_run_folder():
    line = ("[     0.0s] case hold-lapse; log in "
            "/Users/someone/e/notecard-tests/odfu-hold/results/20261120-085443-hold-lapse")
    assert redact(line) == "[     0.0s] case hold-lapse; log in results/20261120-085443-hold-lapse"


def test_local_path_elsewhere_is_replaced():
    assert redact("log in /home/someone/work/x/run.log") == "log in <path>/run.log"


def test_addresses_inside_status_text_are_replaced():
    line = '"status":"myip 192.0.2.10 gwip 192.0.2.1 (172800s) {address-assigned}"'
    assert redact(line) == '"status":"myip <ip> gwip <ip> (172800s) {address-assigned}"'


def test_ordering_code_is_replaced():
    assert redact('"ordering_code":"XX0XX0X0XXXX","board":"5.13"') == \
        '"ordering_code":"<redacted>","board":"5.13"'


def test_versions_and_timings_are_kept():
    line = '"version":"notecard-11.4.1.17828" [    37.9s] downloaded 50% (16384/32768)'
    assert redact(line) == line


def test_redaction_is_idempotent():
    line = ('dev:abc123 "ssid":"home" /Users/someone/e/notecard-tests/odfu-hold/results/r1 '
            'myip 192.0.2.10 "ordering_code":"X"')
    once = redact(line)
    assert redact(once) == once
