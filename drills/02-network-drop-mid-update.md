# Drill 02: the factory uplink drops in the middle of a download

## Scenario
device-4 is downloading an 8 MB bundle over a slow uplink (256 KB/s, so about
30 s). After 1 MB its network goes completely dead for 30 seconds: a switch
reboot, a VPN flap or a pulled cable.

## Run it
Start from a fleet on 1.1.0 (`make rollout-good`), then:
```bash
make drill-network-drop      # rolls out 1.3.0 and cuts device-4 during its download
docker compose logs device-4 | grep -E "attempt|trial|committed"
curl -s localhost:8084/status | jq '.counters, .update'
```

## Expected
- The agent's download fails, it keeps the partial file and retries with
  backoff (1, 2, 4, 8 … s).
- When the network returns it sends `Range: bytes=<offset>-` and continues
  from where it stopped instead of starting again. `download_retries` > 0.
- The sha256 matches, the trial boot passes, 1.3.0 is committed.
- The controller loses contact while polling and keeps polling; it does not
  count device-4 as failed. If the outage were longer than the update timeout,
  device-4 would be reported as `deferred` and picked up on the next run.
- Nothing happens to the active slot until the full bundle is verified.

## Lessons
- On factory networks "unreachable" is normal and must not fail a rollout.
- Resume matters more as bundles grow: a 2 GB OS image over a weak uplink
  might never finish if every drop restarts it.

## What I saw
_TODO: paste the agent log lines and the final counters._
