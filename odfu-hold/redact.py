#!/usr/bin/env python3
"""Copies a run log with identifying details replaced, for committing as evidence.

    python redact.py results/<run>/run.log evidence/<case>-<run>.log

Replaces the device and product UIDs, the unit's ordering code, network details (SSID,
BSSID, IMEI/MAC, IP addresses, also inside status text, cell IDs), location (latitude,
longitude, place names, time zone), and local paths (a run folder keeps only
``results/<run>``).
"""
import re
import sys

FIELDS = ("ssid", "bssid", "imei", "iccid", "imsi", "ip", "gateway", "lat", "lon", "area", "country",
          "zone", "cid", "lac", "mcc", "mnc", "product", "host", "sn", "location",
          "ordering_code")
RULES = [
    (re.compile(r"dev:[0-9a-fA-F]+"), "dev:<device>"),
    (re.compile(r'"(%s)":("[^"]*"|-?[0-9.]+)' % "|".join(FIELDS)), r'"\1":"<redacted>"'),
    (re.compile(r"\b(com|app|org|net)\.[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+"), "<product>"),
    (re.compile(r"app:[0-9a-fA-F-]{36}"), "app:<project>"),
    (re.compile(r"\b(myip|gwip) \d{1,3}(\.\d{1,3}){3}\b"), r"\1 <ip>"),
    (re.compile(r"/(?:Users|home)/[^\s\"]*/(results/[^\s\"/]+)"), r"\1"),
    (re.compile(r"/(?:Users|home)/[^\s\"]*/"), "<path>/"),
]


def redact(text: str) -> str:
    for pattern, repl in RULES:
        text = pattern.sub(repl, text)
    return text


if __name__ == "__main__":
    src, dst = sys.argv[1:3]
    with open(src) as f, open(dst, "w") as g:
        g.write(redact(f.read()))
