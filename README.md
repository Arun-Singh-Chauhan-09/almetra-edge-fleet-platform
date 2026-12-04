# almetra-edge-fleet-platform

[![ci](https://github.com/Arun-Singh-Chauhan-09/almetra-edge-fleet-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/Arun-Singh-Chauhan-09/almetra-edge-fleet-platform/actions/workflows/ci.yml)

Owning the software on a fleet of edge devices in customer factories, once a
device is online: updating components, OS, kernel and GPU driver; rolling out
through a canary and staged waves; rolling back over unreliable factory
networks; and monitoring that tells a software fault from a hardware fault.

> **Not affiliated with Almetra.** This is a personal proof-of-work project
> written for my application to the *DevOps Engineer – Edge & System* role. All
> devices, cameras, GPUs and customer sites are simulated. — Arun Singh Chauhan

## What it does

```
            releases/<ver>.json (version, url, sha256)
                          |
                 +--------v---------+        +------------------+
                 |  rollout         |  HTTP  |  artifact server |  (S3 in production)
                 |  controller      |        |  Range + throttle|
                 +--------+---------+        +---------^--------+
        canary -> early -> broad, health gate          | resumable download
                          |                            |
   +----------------------v----------------------------+----------------+
   | factory network (flaky: tc netem loss / delay / full outage)        |
   |  device-1 (canary)  device-2/3 (early)  device-4/5/6 (broad)        |
   |  each: edge agent  ->  slot A | slot B  -> trial boot -> commit     |
   |                                       \-> health fails -> rollback  |
   +------------------------------+--------------------------------------+
                                  | /metrics
           Prometheus -> Alertmanager -> owner=platform     -> software on-call
                                       -> owner=installations -> site / hardware team
```

| Part | Where | What it shows |
|---|---|---|
| Edge agent | `edgefleet/agent.py` | A/B slots, sha256 check, trial boot with automatic rollback **on the device**, resumable downloads with backoff, fault signals |
| Rollout controller | `edgefleet/controller.py` | canary → early → broad, soak + health gate, halt and roll back a wave, offline devices **deferred** instead of failed, safe to re-run |
| Triage | `edgefleet/triage.py` | "software or hardware?" with the reason and the next step |
| Monitoring | `monitoring/` | 10 alerts routed by `owner`, inhibition for a dead site uplink, promtool unit tests, Grafana dashboard |
| Flaky network | `chaos/` | `tc netem` loss/delay, full uplink cut in the middle of a download |
| Provisioning | `provisioning/` | cloud-init first boot (no secrets in the image), Ansible baseline that **holds kernel and NVIDIA packages** so they only change through the release path |
| Central systems | `terraform/` | S3 + KMS for bundles, IoT thing group per ring, least-privilege device policy, certificate → short-lived AWS credentials (role alias), CloudWatch, SNS |
| Greengrass mapping | `greengrass/` | the same rollout expressed as a Greengrass v2 component + canary deployment with automatic rollback |

## Quick start

Needs Docker with Compose v2 and Python 3.10+ (standard library only for the tests, plus `pyyaml` and `pytest`).

```bash
make test            # 24 tests, no Docker needed
make up              # build bundles 1.1.0 / 1.2.0 / 1.3.0, start 6 devices + monitoring
make status          # version, slot, update state and health per device
make rollout-good    # 1.1.0: canary -> early -> broad
make rollout-bad     # 1.2.0: broken GPU driver, must stop at the canary
make rollout-fix     # 1.3.0: the fix
```

Grafana: http://localhost:3000 (dashboard "Edge fleet"), Prometheus :9090, Alertmanager :9093.
`docker compose logs -f pager` shows who got paged.

## Design decisions

**The device rolls itself back, not the controller.** After installing into the
inactive slot the agent boots into it *on trial* and runs health checks (app
running, every camera ≥ 10 fps, inference < 100 ms). If a check fails it
switches back by itself. On a factory network the controller may not be
reachable at that moment, so the decision has to be local. On real hardware
this is the bootloader's boot counter (RAUC, Mender, SWUpdate, or A/B on
Jetson); here it is a state file written with write-then-rename so a power cut
can't corrupt it.

**Unreachable is not failed.** A device that doesn't answer is marked
`deferred` and doesn't count against the wave's failure budget. Otherwise one
plant with a bad uplink would block a good release for the whole fleet. The
next run picks it up; re-running is safe because devices already on the target
are skipped. `FleetVersionDrift` alerts if devices stay behind for a day.

**OS, kernel and GPU driver are one release, pinned together.** The 1.2.0
incident (drill 01) is a driver upgrade without the matching camera library:
the app runs, the cameras give 0 fps. Ansible holds the kernel and NVIDIA
packages and unattended upgrades are off, so nothing changes outside the
release path.

**Alerts say who acts.** `CameraLinkDown` (no link → cable, PoE, camera) goes
to Installations; `CameraNoFramesLinkUp` (link up, 0 fps → capture software)
goes to the software on-call. `SiteUplinkDown` inhibits the per-device alerts
at that site so one dead switch is one page, not twenty.

**Downloads resume.** Bundles are fetched with HTTP Range; the partial file is
kept between attempts, with exponential backoff capped at 30 s. The sha256 is
checked before anything touches the inactive slot.

## Drills

| Drill | What breaks | Expected |
|---|---|---|
| [01 bad driver release](drills/01-bad-driver-release.md) | 1.2.0 ships a GPU driver without its camera library | canary rolls back by itself, controller halts, 5 devices untouched |
| [02 uplink cut mid-download](drills/02-network-drop-mid-update.md) | device-4's network drops for 30 s during its download | agent retries with backoff, resumes from the byte it stopped at, commits |
| [03 software or hardware](drills/03-software-or-hardware.md) | camera unplugged vs capture crash, full disk vs failing disk, dead GPU fan | each one routed to the right team |

## Runbook

[RUNBOOK.md](RUNBOOK.md) has one section per alert, starting with the
software-or-hardware decision.

## What is real and what is simulated

| Real (runs, tested) | Simulated or code-only |
|---|---|
| Agent, controller, triage, artifact server: real HTTP, real downloads, real sha256, real tarball install | Cameras, GPU, disk, SMART and Xid values come from the release's `simulate` block and injected faults |
| A/B slot switching and rollback logic | The bootloader: slots are directories, "reboot" is switching the active slot |
| Network faults with `tc netem` in containers | Real factory networks, VPN (WireGuard is configured in cloud-init/Ansible, not run) |
| Prometheus, Alertmanager, Grafana, alert unit tests | Paging: a stub prints who would be paged |
| Terraform: `fmt` + `validate` in CI | Not applied to an AWS account |
| Greengrass recipe and deployment | Not deployed; shows how the rings map to thing groups |

No NVIDIA hardware was used. The GPU parts model the signals (`nvidia-smi`
temperature and fan, Xid codes from the kernel log) that a real agent would read.

## Layout

```
edgefleet/      agent, controller, triage, artifact server, release builder, pager stub
fleet/          inventory (rings) and rollout plan (waves, budgets, soak)
releases/       release specs and the descriptors the controller rolls out
monitoring/     Prometheus, alert rules + tests, Alertmanager routing, Grafana
chaos/          netem, uplink cut, fleet status, CI end-to-end script
provisioning/   cloud-init first boot, Ansible baseline + agent role
terraform/      AWS central systems for the fleet
greengrass/     Greengrass v2 component recipe and canary deployment
drills/         failure drills written up as incident notes
tests/          unit and integration tests (real HTTP servers on localhost)
```

## License

MIT
