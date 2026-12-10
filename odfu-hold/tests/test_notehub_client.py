import pytest
import requests
import responses
from responses import matchers

from notehub_client import TEST_INFO_KEY, NotehubClient, NotehubError

PROJECT = "app:1234"
DEVICE = "dev:860000000000001"
API = f"https://api.notefile.net/v1/projects/{PROJECT}"


def client(sleeps=None):
    return NotehubClient("tok", PROJECT, sleep=(sleeps.append if sleeps is not None else lambda s: None))


@responses.activate
def test_upload_sends_bytes_version_and_auth():
    responses.put(f"{API}/firmware/host/dfu-race-1.bin",
                  json={"filename": "dfu-race-1$20260923101500.bin", "md5": "abc"},
                  match=[matchers.query_param_matcher({"version": "0.0.1", "notes": "n"}),
                         matchers.header_matcher({"Authorization": "Bearer tok",
                                                  "Content-Type": "application/octet-stream"})])
    fw = client().upload_host_firmware("dfu-race-1.bin", b"\x01\x02", version="0.0.1", notes="n")
    assert fw["filename"] == "dfu-race-1$20260923101500.bin"
    assert responses.calls[0].request.body == b"\x01\x02"


@responses.activate
def test_stored_name_keeps_dollar_literal():
    responses.delete(f"{API}/firmware/host/dfu-race-1$20260923101500.bin", status=204)
    client().delete_firmware("dfu-race-1$20260923101500.bin")
    assert "$" in responses.calls[0].request.url


@responses.activate
def test_queue_and_cancel_target_the_device():
    responses.post(f"{API}/dfu/host/update",
                   match=[matchers.query_param_matcher({"deviceUID": DEVICE}),
                          matchers.json_params_matcher({"filename": "f$1.bin"})])
    responses.post(f"{API}/dfu/host/cancel", match=[matchers.query_param_matcher({"deviceUID": DEVICE})])
    c = client()
    c.queue_host_update(DEVICE, "f$1.bin")
    c.cancel_host_update(DEVICE)
    assert len(responses.calls) == 2


@responses.activate
def test_device_dfu_status_path():
    responses.get(f"{API}/devices/{DEVICE}/dfu/host/status", json={"dfu_in_progress": True})
    assert client().device_dfu_status(DEVICE) == {"dfu_in_progress": True}


@responses.activate
def test_retries_5xx_then_succeeds():
    url = f"{API}/devices/{DEVICE}/dfu/host/status"
    responses.get(url, status=503)
    responses.get(url, json={"dfu_in_progress": False})
    sleeps = []
    assert client(sleeps).device_dfu_status(DEVICE) == {"dfu_in_progress": False}
    assert sleeps == [1]


@responses.activate
def test_retries_connection_errors():
    url = f"{API}/devices/{DEVICE}/dfu/host/status"
    responses.get(url, body=requests.ConnectionError("reset by peer"))
    responses.get(url, json={"dfu_in_progress": False})
    assert client([]).device_dfu_status(DEVICE) == {"dfu_in_progress": False}


@responses.activate
def test_gives_up_after_retries():
    url = f"{API}/devices/{DEVICE}/dfu/host/status"
    for _ in range(4):
        responses.get(url, status=500, body="boom")
    with pytest.raises(NotehubError, match="after 4 attempts: 500: boom"):
        client([]).device_dfu_status(DEVICE)


@responses.activate
def test_4xx_raises_with_body():
    responses.post(f"{API}/dfu/host/update", status=403, body='{"err":"forbidden"}')
    with pytest.raises(NotehubError, match="403.*forbidden"):
        client().queue_host_update(DEVICE, "f.bin")
    assert len(responses.calls) == 1              # no retry on 4xx


@responses.activate
def test_purge_deletes_only_this_devices_test_images():
    responses.get(f"{API}/firmware", match=[matchers.query_param_matcher({"firmwareType": "host"})], json=[
        {"filename": "mine$1.bin", "info": {TEST_INFO_KEY: {"device": DEVICE, "run_id": "1"}}},
        {"filename": "other$2.bin", "info": {TEST_INFO_KEY: {"device": "dev:999"}}},
        {"filename": "product$3.bin", "info": {}},
        {"filename": "untagged$4.bin"},
    ])
    responses.delete(f"{API}/firmware/host/mine$1.bin", status=204)
    assert client().purge_test_images(DEVICE) == ["mine$1.bin"]


@responses.activate
def test_set_firmware_info():
    responses.post(f"{API}/firmware/host/f$1.bin",
                   match=[matchers.json_params_matcher({"info": {TEST_INFO_KEY: {"device": DEVICE}}})],
                   json={"filename": "f$1.bin"})
    client().set_firmware_info("f$1.bin", {TEST_INFO_KEY: {"device": DEVICE}})


@responses.activate
def test_retries_read_timeouts_and_wraps_them_when_exhausted():
    url = f"{API}/devices/{DEVICE}/dfu/host/status"
    responses.get(url, body=requests.ReadTimeout("read timed out"))
    responses.get(url, json={"dfu_in_progress": False})
    assert client([]).device_dfu_status(DEVICE) == {"dfu_in_progress": False}
    for _ in range(4):
        responses.get(url, body=requests.ReadTimeout("read timed out"))
    with pytest.raises(NotehubError, match="read timed out"):
        client([]).device_dfu_status(DEVICE)


@responses.activate
def test_rate_limit_honours_retry_after():
    url = f"{API}/devices/{DEVICE}/dfu/host/status"
    responses.get(url, status=429, headers={"Retry-After": "7"})
    responses.get(url, json={"dfu_in_progress": False})
    sleeps = []
    client(sleeps).device_dfu_status(DEVICE)
    assert sleeps == [7.0]


@responses.activate
def test_rate_limit_without_retry_after_backs_off_long_enough():
    url = f"{API}/devices/{DEVICE}/dfu/host/status"
    for _ in range(5):
        responses.get(url, status=429)
    responses.get(url, json={"dfu_in_progress": False})
    sleeps = []
    client(sleeps).device_dfu_status(DEVICE)
    assert sum(sleeps) >= 60                       # Notehub's limits need about a minute


# -- the Notecard's own firmware update --

@responses.activate
def test_queue_and_cancel_notecard_update_target_the_device():
    responses.post(f"{API}/dfu/notecard/update",
                   match=[matchers.query_param_matcher({"deviceUID": DEVICE}),
                          matchers.json_params_matcher({"filename": "notecard-11.3.2.17814$1.bin"})])
    responses.post(f"{API}/dfu/notecard/cancel", match=[matchers.query_param_matcher({"deviceUID": DEVICE})])
    c = client()
    c.queue_notecard_update(DEVICE, "notecard-11.3.2.17814$1.bin")
    c.cancel_notecard_update(DEVICE)
    assert len(responses.calls) == 2


@responses.activate
def test_device_notecard_dfu_status_path():
    responses.get(f"{API}/devices/{DEVICE}/dfu/notecard/status", json={"dfu_in_progress": True})
    assert client().device_notecard_dfu_status(DEVICE) == {"dfu_in_progress": True}
