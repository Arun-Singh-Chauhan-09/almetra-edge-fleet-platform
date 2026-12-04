# Runbook

Start every investigation with the same question: **software or hardware?**
It decides who acts: the software on-call (roll back, restart, fix config) or
the Installations team (site visit, cable, camera, disk, fan).

```bash
python -m edgefleet.triage http://<device>:8080    # or: make triage PORT=8083
```

## Decision tree

```
Is the whole site unreachable?
 ├─ yes → SiteUplinkDown: uplink, switch, VPN or power at the plant. Not the devices.
 └─ no → Is this one device unreachable?
     ├─ yes → EdgeDeviceOffline: power, cable, or the device hung (watchdog?)
     └─ no → Did it start right after an update?
         ├─ yes → software first: check last_rollback_reason, stop the rollout
         └─ no → Look at the component:
             camera: link down → hardware      | link up, 0 fps → software
             disk:   SMART errors → hardware   | full, SMART clean → software (retention/logs)
             GPU:    fan 0 rpm + hot → hardware | Xid 79/48/74 → hardware | Xid 13/31/43 → software
```

---

## SiteUplinkDown
All devices at one site stopped answering at the same time. Per-device alerts
at that site are inhibited.
1. Check the WireGuard peer for that site: last handshake time.
2. Ask the site contact whether the plant network, switch or power is down.
3. Nothing to do on the devices: they keep inspecting locally and an update in
   progress finishes or rolls back on its own. Deferred devices are picked up
   by the next rollout run.

## EdgeDeviceOffline
One device is unreachable for 5 minutes while the rest of its site is fine.
1. Check when it was last seen and whether an update was in progress (Grafana
   "Release per device", controller report).
2. If the VPN shows a recent handshake but no metrics: the agent died. The
   systemd unit restarts it; check `journalctl -u edge-agent`.
3. No handshake at all: power or cable. Ask Installations to check the device on site.

## CameraLinkDown  → Installations
No link to the camera (cable, PoE port, switch, or the camera itself).
1. Was the line being rebuilt or cleaned? Cameras get knocked.
2. Installations: check the cable and PoE, then swap the camera.
3. Software can't fix this. Don't roll anything back.

## CameraNoFramesLinkUp  → software on-call
The camera is reachable but the capture pipeline delivers 0 fps.
1. Did this start after an update? Then it's the release: check `UpdateRolledBack`
   and the device's `last_rollback_reason`. (Drill 01 is exactly this.)
2. Look at `edge_camera_pipeline_restarts_total`: a climbing counter is a
   crash loop. Read the capture logs.
3. No restarts and no update: stream config or the camera view itself (lens
   covered, lighting). Ask the site for a photo.

## UpdateRolledBack
A device rejected a release during its trial boot and went back to the old slot.
1. **Stop the rollout** if it is still running (the controller halts on its own
   when the wave is over budget).
2. `curl http://<device>:8080/status | jq .last_rollback_reason`
3. Compare the release's components with the last good one: driver, kernel and
   app versions. Rebuild a fixed release instead of retrying the same one.

## DiskWillFillSoon  → software
Disk above 90% or filling within 6 hours, SMART clean.
1. Find what is growing (`du -xh / | sort -h | tail`): usually recordings or logs.
2. Fix the retention or rotation setting, then free space. journald and Docker
   logs are capped by Ansible; if they are the cause, that config drifted.

## DiskWearingOut  → Installations
SMART reallocated sectors above zero.
1. Ship recordings and state off the device first.
2. Plan a swap with the site. A worn disk gets worse; don't wait for it to fail.

## GpuOverheating  → Installations (check fan first)
1. Fan at 0 rpm with a high temperature: the fan has failed. Lower the load or
   stop inference to protect the GPU, and send Installations.
2. Fan spinning normally: check the room (cabinet in direct sun, blocked
   vents) or a load change in the last release.

## GpuXidError
NVIDIA Xid errors from the kernel log.
- **79** (fell off the bus), **48** (double-bit ECC), **74** (NVLink): hardware.
  Replace the module.
- **13, 31, 43**: usually the application or the driver/CUDA combination. If it
  began after a release, roll back.

## FleetVersionDrift
More than two releases have been live in the fleet for a day.
1. Run the controller for the current release again: deferred devices update,
   up-to-date devices are skipped.
2. Devices that keep failing to update: check their uplink (`edge_update_download_retries_total`).
