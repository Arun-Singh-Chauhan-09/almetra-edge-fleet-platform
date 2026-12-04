"""Software or hardware? A first-pass triage from a device's /status.

    python -m edgefleet.triage http://localhost:8081
    python -m edgefleet.triage status.json

The point is to decide who acts next: the software on-call (rollback, restart,
fix config) or the Installations team (site visit, cable, camera, disk, fan).
Rules are ordered from strongest evidence to weakest; the first match wins
per finding, and every finding says WHY.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from dataclasses import dataclass


@dataclass
class Finding:
    component: str
    verdict: str  # software | hardware | check-on-site
    reason: str
    next_step: str


# NVIDIA Xid codes we treat as hardware. 79 = GPU fell off the bus,
# 48 = double-bit ECC error, 74 = NVLink error.
HARDWARE_XIDS = {48, 74, 79}


def triage(status: dict) -> list[Finding]:
    sig = status["signals"]
    findings: list[Finding] = []

    if not sig["app_running"]:
        findings.append(Finding(
            "inference-app", "software",
            f"app not running on release {status['version']}",
            "check service logs; if it started after an update, roll back the release",
        ))

    for cam in sig["cameras"]:
        if cam["fps"] >= 10:
            continue
        if not cam["link_up"]:
            findings.append(Finding(
                cam["id"], "hardware",
                "no link to the camera (cable, PoE, switch port or camera itself)",
                "ask Installations to check cable/PoE and swap the camera if the link stays down",
            ))
        elif cam["pipeline_restarts"] > 0:
            findings.append(Finding(
                cam["id"], "software",
                f"link is up but the capture pipeline restarted {cam['pipeline_restarts']} times",
                "read capture logs; if this began after an update or driver change, roll back",
            ))
        else:
            findings.append(Finding(
                cam["id"], "check-on-site",
                "link up, no restarts, but no frames (lens covered, lighting, wrong stream config?)",
                "ask the site for a photo of the camera view; compare stream config with the last good one",
            ))

    disk = sig["disk"]
    if disk["smart_reallocated_sectors"] > 0:
        findings.append(Finding(
            "disk", "hardware",
            f"SMART reallocated sectors = {disk['smart_reallocated_sectors']}: the disk is wearing out",
            "schedule a disk swap; make sure recordings and state are shipped off the device first",
        ))
    elif disk["used_ratio"] >= 0.9:
        findings.append(Finding(
            "disk", "software",
            f"disk {disk['used_ratio']:.0%} full with healthy SMART: retention or log rotation problem",
            "find the biggest directories, fix retention/log rotation, then free space",
        ))

    gpu = sig["gpu"]
    if gpu["fan_rpm"] == 0 and gpu["temp_c"] >= 85:
        findings.append(Finding(
            "gpu", "hardware",
            f"fan at 0 rpm and GPU at {gpu['temp_c']}°C",
            "reduce load or stop inference to protect the GPU; Installations to replace the fan or unit",
        ))
    if gpu["last_xid"]:
        hw = gpu["last_xid"] in HARDWARE_XIDS
        findings.append(Finding(
            "gpu", "hardware" if hw else "software",
            f"NVIDIA Xid {gpu['last_xid']} with driver {gpu['driver']}",
            "RMA/replace the module" if hw else "check app + driver/CUDA combination; roll back if recent change",
        ))
    return findings


def load(src: str) -> dict:
    if src.startswith("http"):
        with urllib.request.urlopen(f"{src.rstrip('/')}/status", timeout=5) as resp:
            return json.loads(resp.read())
    with open(src) as fh:
        return json.load(fh)


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) != 1:
        print(__doc__)
        return 1
    status = load(argv[0])
    findings = triage(status)
    print(f"{status['device_id']} ({status['site']}) running {status['version']}")
    if not findings:
        print("  no findings: device looks healthy")
        return 0
    for f in findings:
        print(f"  [{f.verdict.upper():<13}] {f.component}: {f.reason}")
        print(f"  {'':<15} next: {f.next_step}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
