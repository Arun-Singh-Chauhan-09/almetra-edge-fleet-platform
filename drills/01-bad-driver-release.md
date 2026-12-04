# Drill 01: a GPU driver release that breaks the cameras

## Scenario
Release 1.2.0 upgrades the NVIDIA driver to 550.x but leaves out the matching
camera userspace library. The inference app starts fine; every camera delivers
0 fps. If this reached the whole fleet, every inspection line would stop.

## Run it
```bash
make up
make rollout-good      # whole fleet on 1.1.0
make rollout-bad       # 1.2.0
make status
```

## Expected
- device-1 (canary) downloads 1.2.0 into its inactive slot, boots into it on
  trial, sees `cam-1 at 0.0 fps`, and switches back to 1.1.0 **by itself**.
- The controller sees `rolled_back`, the canary wave is over its 0% budget, it
  **halts**: the early and broad waves are never started.
- `UpdateRolledBack` pages the software on-call. `CameraNoFramesLinkUp` does
  not fire: the bad trial lasted seconds, under its 2-minute `for`. If it did,
  Alertmanager inhibits it, because the rollback is the cause and the camera
  alert a symptom.
- Devices 2–6 never downloaded 1.2.0.

## Fix
Release 1.3.0 ships the driver and the camera library together. `make rollout-fix`.

## Lessons
- The driver, kernel and camera stack are one unit. They are released and
  pinned together; Ansible holds the packages so nothing upgrades on its own.
- The health check has to test what the customer cares about (frames from
  every camera), not just "the process is running". 1.2.0 would have passed a
  process check.

## What I saw
_TODO: paste the controller report and `make status` output after running the drill._
