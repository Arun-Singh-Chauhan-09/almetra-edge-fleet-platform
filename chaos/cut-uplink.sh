#!/usr/bin/env bash
# Drop ALL traffic from one device for N seconds, then restore it.
# Simulates a factory uplink outage (switch reboot, VPN flap, cable pulled).
#   chaos/cut-uplink.sh device-4 30
set -euo pipefail

svc="${1:?usage: cut-uplink.sh <service> <seconds>}"
secs="${2:-30}"

docker compose exec -T -u 0 "$svc" tc qdisc replace dev eth0 root netem loss 100%
echo "$(date +%T) $svc: uplink DOWN for ${secs}s"
sleep "$secs"
docker compose exec -T -u 0 "$svc" tc qdisc del dev eth0 root
echo "$(date +%T) $svc: uplink UP"
