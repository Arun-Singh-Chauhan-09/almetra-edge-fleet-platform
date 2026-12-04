# Drill 03: software or hardware?

Inject faults and check that each one reaches the right team.

```bash
make fault PORT=8082 FAULT=camera_unplugged        # -> Installations (CameraLinkDown)
make fault PORT=8083 FAULT=camera_pipeline_crash   # -> software on-call (CameraNoFramesLinkUp)
make fault PORT=8084 FAULT=disk_fill               # -> software (retention)
make fault PORT=8085 FAULT=disk_failing            # -> Installations (swap disk)
make fault PORT=8086 FAULT=gpu_fan_failure         # -> Installations (fan)
for p in 8082 8083 8084 8085 8086; do make -s triage PORT=$p; done
docker compose logs -f pager                       # after ~2 min: who got paged
make clear-faults
```

| Fault | Signal that decides | Verdict |
|---|---|---|
| camera_unplugged | `edge_camera_link_up == 0` | hardware |
| camera_pipeline_crash | link up, fps 0, restarts climbing | software |
| disk_fill | 97% used, SMART clean | software |
| disk_failing | SMART reallocated sectors > 0 | hardware |
| gpu_fan_failure | fan 0 rpm, 93 °C | hardware |
| gpu_xid_79 / gpu_xid_13 | Xid code | hardware / software |

## What I saw
_TODO: paste the triage output and the pager lines._
