#!/usr/bin/env bash
# One line per device: version, slot, update state, health.
set -euo pipefail

read -r -d '' FMT <<'PY' || true
import json, sys
s = json.load(sys.stdin)
u = s["update"]
why = "" if s["healthy"] else s["health_reason"]
print("%-18s v%-7s slot=%s  update=%-11s healthy=%-5s %s" % (
    s["device_id"], s["version"], s["active_slot"], u["state"], s["healthy"], why))
PY

for port in 8081 8082 8083 8084 8085 8086; do
  if body=$(curl -fsS --max-time 3 "http://localhost:${port}/status"); then
    printf '%s\n' "$body" | python3 -c "$FMT"
  else
    echo "localhost:${port}       UNREACHABLE"
  fi
done
