#!/usr/bin/env bash
# Make one device's network behave like a bad factory uplink.
#   chaos/netem.sh device-3 flaky   # 20% loss, 300ms +-100ms delay
#   chaos/netem.sh device-3 slow    # 64 kbit/s
#   chaos/netem.sh device-3 clear
set -euo pipefail

svc="${1:?usage: netem.sh <service> <flaky|slow|clear>}"
profile="${2:?usage: netem.sh <service> <flaky|slow|clear>}"

tc_exec() { docker compose exec -T -u 0 "$svc" tc "$@"; }

tc_exec qdisc del dev eth0 root 2>/dev/null || true
case "$profile" in
  flaky) tc_exec qdisc add dev eth0 root netem loss 20% delay 300ms 100ms ;;
  slow)  tc_exec qdisc add dev eth0 root netem rate 64kbit ;;
  clear) ;;
  *) echo "unknown profile: $profile" >&2; exit 1 ;;
esac
echo "$svc: network profile '$profile'"
tc_exec qdisc show dev eth0
