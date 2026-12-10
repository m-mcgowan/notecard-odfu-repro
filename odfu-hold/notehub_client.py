"""The Notehub API calls the test needs.

Endpoints and operation IDs are from the Notehub OpenAPI spec
(blues/notehub-js openapi.yaml). Authentication is a personal access token.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional
from urllib.parse import quote

import requests

BASE_URL = "https://api.notefile.net"
TEST_INFO_KEY = "dfu_race_test"     # firmware `info` key that marks images this test uploaded


class NotehubError(Exception):
    pass


class NotehubClient:
    def __init__(self, token: str, project: str, session: Optional[requests.Session] = None,
                 base_url: str = BASE_URL, sleep: Callable[[float], None] = time.sleep,
                 retries: int = 3, timeout_s: float = 60.0):
        self.project = project
        self._auth = {"Authorization": f"Bearer {token}"}
        self._session = session or requests.Session()
        self._base = base_url.rstrip("/")
        self._sleep = sleep
        self._retries = retries
        self._timeout = timeout_s

    # -- plumbing ------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self._base}/v1/projects/{self.project}{path}"

    RATE_LIMIT_WAITS = 6          # extra attempts allowed for 429s, on top of `retries`

    def _request(self, method: str, path: str, *, params: Optional[dict] = None,
                 json_body: Any = None, data: Optional[bytes] = None,
                 headers: Optional[dict] = None) -> Any:
        last = ""
        rate_limited = 0
        attempt = 0
        while True:
            try:
                rsp = self._session.request(method, self._url(path), params=params, json=json_body,
                                            data=data, headers={**self._auth, **(headers or {})},
                                            timeout=self._timeout)
            except requests.RequestException as exc:     # connection errors, read timeouts, ...
                last = f"{type(exc).__name__}: {exc}"
            else:
                if rsp.status_code == 429 and rate_limited < self.RATE_LIMIT_WAITS:
                    # Notehub's rate limits need tens of seconds, not the 5xx backoff.
                    rate_limited += 1
                    wait = rsp.headers.get("Retry-After")
                    self._sleep(float(wait) if wait and wait.replace(".", "", 1).isdigit()
                                else min(60.0, 15.0 * rate_limited))
                    continue
                if rsp.status_code == 429 or rsp.status_code >= 500:
                    last = f"{rsp.status_code}: {rsp.text[:500]}"
                elif not rsp.ok:
                    raise NotehubError(f"{method} {path} -> {rsp.status_code}: {rsp.text[:500]}")
                else:
                    return rsp.json() if rsp.content else None
            if attempt >= self._retries:
                raise NotehubError(f"{method} {path} failed after {attempt + 1} attempts: {last}")
            self._sleep(2 ** attempt)
            attempt += 1

    @staticmethod
    def _fw(name: str) -> str:
        # Stored names contain '$' (name$timestamp.bin); keep it literal.
        return quote(name, safe="$")

    # -- firmware (UploadFirmware, GetFirmwareInfo, UpdateFirmware, DeleteFirmware) --

    def upload_host_firmware(self, name: str, data: bytes, version: str, notes: str = "") -> dict:
        return self._request("PUT", f"/firmware/host/{self._fw(name)}",
                             params={"version": version, "notes": notes}, data=data,
                             headers={"Content-Type": "application/octet-stream"})

    def list_firmware(self, **filters: str) -> list[dict]:
        return self._request("GET", "/firmware", params={"firmwareType": "host", **filters}) or []

    def set_firmware_info(self, stored_name: str, info: dict) -> dict:
        return self._request("POST", f"/firmware/host/{self._fw(stored_name)}", json_body={"info": info})

    def delete_firmware(self, stored_name: str) -> None:
        self._request("DELETE", f"/firmware/host/{self._fw(stored_name)}")

    def purge_test_images(self, device: str) -> list[str]:
        """Delete every host image this test uploaded for `device`."""
        removed = []
        for fw in self.list_firmware():
            tag = (fw.get("info") or {}).get(TEST_INFO_KEY) or {}
            if tag.get("device") == device:
                self.delete_firmware(fw["filename"])
                removed.append(fw["filename"])
        return removed

    # -- DFU (PerformDfuAction, GetDeviceDfuStatus, GetDeviceDfuHistory) --------

    def queue_host_update(self, device: str, stored_name: str) -> None:
        self._request("POST", "/dfu/host/update", params={"deviceUID": device},
                      json_body={"filename": stored_name})

    def cancel_host_update(self, device: str) -> None:
        self._request("POST", "/dfu/host/cancel", params={"deviceUID": device})

    def device_dfu_status(self, device: str) -> dict:
        return self._request("GET", f"/devices/{device}/dfu/host/status") or {}

    def device_dfu_history(self, device: str) -> dict:
        return self._request("GET", f"/devices/{device}/dfu/host/history") or {}

    # -- the Notecard's own firmware (PerformDfuAction, GetDeviceDfuStatus) ------

    def queue_notecard_update(self, device: str, filename: str) -> None:
        self._request("POST", "/dfu/notecard/update", params={"deviceUID": device},
                      json_body={"filename": filename})

    def cancel_notecard_update(self, device: str) -> None:
        self._request("POST", "/dfu/notecard/cancel", params={"deviceUID": device})

    def device_notecard_dfu_status(self, device: str) -> dict:
        return self._request("GET", f"/devices/{device}/dfu/notecard/status") or {}
