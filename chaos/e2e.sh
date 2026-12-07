#!/usr/bin/env bash
# End-to-end check used by CI: good release, bad release (must halt at canary),
# fixed release. Expects `docker compose up -d` to be running.
set -uo pipefail

rollout() {
  docker compose run --rm controller --release "releases/$1.json" --report "reports/e2e-$1.json"
}
expect() {
  local want=$1 ver=$2
  rollout "$ver"; local got=$?
  if [ "$got" -ne "$want" ]; then
    echo "FAIL: rollout $ver exited $got, expected $want"; exit 1
  fi
  echo "PASS: rollout $ver exited $got as expected"
}

for _ in $(seq 1 30); do
  curl -fsS http://localhost:8086/healthz >/dev/null 2>&1 && break
  sleep 2
done

expect 0 1.1.0   # whole fleet moves to 1.1.0
expect 2 1.2.0   # canary rolls itself back, controller halts
canary=$(curl -fsS http://localhost:8081/status | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
[ "$canary" = "1.1.0" ] || { echo "FAIL: canary on $canary after halt"; exit 1; }
other=$(curl -fsS http://localhost:8086/status | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
[ "$other" = "1.1.0" ] || { echo "FAIL: broad device touched by bad release ($other)"; exit 1; }
echo "PASS: bad release stayed on the canary"
expect 0 1.3.0   # fixed release goes everywhere
chaos/fleet-status.sh
