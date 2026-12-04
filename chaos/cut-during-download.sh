#!/usr/bin/env bash
# Wait until a device is in the middle of downloading a release, then cut its
# uplink for N seconds. Used by drill 02.
#   chaos/cut-during-download.sh device-4 8084 30
set -euo pipefail

svc="${1:?usage: cut-during-download.sh <service> <port> <seconds>}"
port="${2:?usage: cut-during-download.sh <service> <port> <seconds>}"
secs="${3:-30}"

echo "waiting for $svc to pass 1 MB of its download..."
for _ in $(seq 1 300); do
  if curl -fsS --max-time 2 "http://localhost:${port}/status" | python3 -c '
import json, sys
u = json.load(sys.stdin)["update"]
sys.exit(0 if u["state"] == "downloading" and u["bytes"] > 1048576 else 1)'; then
    exec "$(dirname "$0")/cut-uplink.sh" "$svc" "$secs"
  fi
  sleep 1
done
echo "$svc never started downloading" >&2
exit 1
