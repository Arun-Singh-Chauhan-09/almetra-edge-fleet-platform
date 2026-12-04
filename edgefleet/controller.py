"""Fleet rollout controller: canary, then staged waves, with health gates.

    python -m edgefleet.controller --release releases/1.1.0.json \
        --inventory fleet/inventory.yml --plan fleet/rollout-plan.yml

Rules it follows:
- Waves run in order (canary -> early -> broad). A wave only starts when the
  previous one passed its health gate after a soak period.
- A device that is unreachable is DEFERRED, not failed. Factory networks drop;
  the next run of the controller picks the device up. Re-running is safe
  because devices already on the target version are skipped.
- If a wave has more failures than its budget, the controller HALTS: devices in
  that wave that took the new version are rolled back, and later waves are
  never touched.
- The device decides its own rollback during the trial boot. The controller
  only adds a second line of defence (soak check + halt).

Exit codes: 0 = done, 2 = halted on a bad release, 3 = finished but some
devices were deferred.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import yaml

log = logging.getLogger("controller")
TERMINAL = {"committed", "rolled_back", "failed"}


@dataclass
class Device:
    id: str
    url: str
    ring: str
    site: str = ""


@dataclass
class Wave:
    name: str
    ring: str
    soak_seconds: float = 0
    max_failure_ratio: float = 0.0


@dataclass
class DeviceResult:
    device: str
    outcome: str  # skipped | committed | rolled_back | failed | deferred | unhealthy_after_soak | timeout
    detail: str = ""


@dataclass
class WaveResult:
    name: str
    results: list[DeviceResult] = field(default_factory=list)
    halted: bool = False

    def count(self, *outcomes: str) -> int:
        return sum(1 for r in self.results if r.outcome in outcomes)


class DeviceClient:
    def __init__(self, timeout: float = 5.0, attempts: int = 3, backoff: float = 1.0):
        self.timeout = timeout
        self.attempts = attempts
        self.backoff = backoff

    def _call(self, method: str, url: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
        delay = self.backoff
        for attempt in range(1, self.attempts + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as exc:  # device answered with an error code
                return exc.code, json.loads(exc.read() or b"{}")
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                if attempt == self.attempts:
                    raise
                time.sleep(delay)
                delay *= 2
        raise RuntimeError("unreachable")

    def status(self, dev: Device) -> dict:
        return self._call("GET", f"{dev.url}/status")[1]

    def update(self, dev: Device, release: dict) -> tuple[int, dict]:
        body = {k: release[k] for k in ("version", "url", "sha256")}
        return self._call("POST", f"{dev.url}/update", body)

    def rollback(self, dev: Device, reason: str) -> tuple[int, dict]:
        return self._call("POST", f"{dev.url}/rollback", {"reason": reason})


class Controller:
    def __init__(
        self,
        devices: list[Device],
        waves: list[Wave],
        client: DeviceClient | None = None,
        update_timeout: float = 180,
        poll_interval: float = 2,
        parallelism: int = 10,
    ):
        self.devices = devices
        self.waves = waves
        self.client = client or DeviceClient()
        self.update_timeout = update_timeout
        self.poll_interval = poll_interval
        self.parallelism = parallelism

    def run(self, release: dict) -> list[WaveResult]:
        version = release["version"]
        results: list[WaveResult] = []
        for wave in self.waves:
            members = [d for d in self.devices if d.ring == wave.ring]
            log.info("wave %s: %d device(s) -> %s", wave.name, len(members), version)
            wr = WaveResult(wave.name)
            with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
                wr.results = list(pool.map(lambda d: self._update_one(d, release), members))
            if wave.soak_seconds and wr.count("committed"):
                log.info("wave %s: soaking %ss before gate", wave.name, wave.soak_seconds)
                time.sleep(wave.soak_seconds)
            self._soak_check(wr, members, version)
            results.append(wr)
            if self._over_budget(wr, wave):
                wr.halted = True
                log.error("wave %s over failure budget: HALT and roll back", wave.name)
                self._rollback_wave(wr, members, version)
                break
        return results

    def _update_one(self, dev: Device, release: dict) -> DeviceResult:
        version = release["version"]
        try:
            st = self.client.status(dev)
            if st["version"] == version and st["update"]["state"] in ("idle", "committed"):
                return DeviceResult(dev.id, "skipped", "already on target")
            code, resp = self.client.update(dev, release)
        except Exception as exc:  # unreachable before we started: defer, don't fail
            return DeviceResult(dev.id, "deferred", f"unreachable: {exc}")
        if code == 200:
            return DeviceResult(dev.id, "skipped", resp.get("result", ""))
        if code not in (202,):
            return DeviceResult(dev.id, "failed", f"update rejected: {code} {resp}")
        return self._wait(dev, version)

    def _wait(self, dev: Device, version: str) -> DeviceResult:
        deadline = time.time() + self.update_timeout
        last_err = ""
        while time.time() < deadline:
            try:
                st = self.client.status(dev)
                upd = st["update"]
                if upd["target"] == version and upd["state"] in TERMINAL:
                    return DeviceResult(dev.id, upd["state"], upd.get("error") or "")
            except Exception as exc:  # lost contact mid-update; the device carries on alone
                last_err = str(exc)
            time.sleep(self.poll_interval)
        if last_err:
            return DeviceResult(dev.id, "deferred", f"lost contact during update: {last_err}")
        return DeviceResult(dev.id, "timeout", f"no terminal state in {self.update_timeout}s")

    def _soak_check(self, wr: WaveResult, members: list[Device], version: str) -> None:
        by_id = {d.id: d for d in members}
        for r in wr.results:
            if r.outcome != "committed":
                continue
            try:
                st = self.client.status(by_id[r.device])
            except Exception as exc:
                r.outcome, r.detail = "deferred", f"unreachable at soak check: {exc}"
                continue
            if st["version"] != version or not st["healthy"]:
                r.outcome = "unhealthy_after_soak"
                r.detail = f"version={st['version']} healthy={st['healthy']} ({st['health_reason']})"

    @staticmethod
    def _over_budget(wr: WaveResult, wave: Wave) -> bool:
        bad = wr.count("rolled_back", "failed", "unhealthy_after_soak", "timeout")
        attempted = len(wr.results) - wr.count("skipped", "deferred")
        if attempted == 0:
            return False
        return bad / attempted > wave.max_failure_ratio

    def _rollback_wave(self, wr: WaveResult, members: list[Device], version: str) -> None:
        by_id = {d.id: d for d in members}
        for r in wr.results:
            if r.outcome in ("committed", "unhealthy_after_soak"):
                try:
                    code, _ = self.client.rollback(by_id[r.device], f"wave {wr.name} halted on {version}")
                    r.detail += f" | controller rollback: {code}"
                except Exception as exc:
                    r.detail += f" | controller rollback failed: {exc}"


# ------------------------------------------------------------------ loading
def load_inventory(path: Path) -> list[Device]:
    data = yaml.safe_load(path.read_text())
    return [Device(**d) for d in data["devices"]]


def load_plan(path: Path) -> tuple[list[Wave], dict]:
    data = yaml.safe_load(path.read_text())
    return [Wave(**w) for w in data["waves"]], data.get("settings", {})


def exit_code(results: list[WaveResult]) -> int:
    if any(w.halted for w in results):
        return 2
    if any(r.outcome in ("deferred", "timeout") for w in results for r in w.results):
        return 3
    return 0


def print_report(results: list[WaveResult], version: str) -> None:
    print(f"\nRollout report for {version}")
    print(f"{'WAVE':<8} {'DEVICE':<22} {'OUTCOME':<22} DETAIL")
    for w in results:
        for r in w.results:
            print(f"{w.name:<8} {r.device:<22} {r.outcome:<22} {r.detail[:90]}")
        if w.halted:
            print(f"{w.name:<8} >>> HALTED: later waves not started")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Staged rollout of an edge release")
    ap.add_argument("--release", type=Path, required=True)
    ap.add_argument("--inventory", type=Path, default=Path("fleet/inventory.yml"))
    ap.add_argument("--plan", type=Path, default=Path("fleet/rollout-plan.yml"))
    ap.add_argument("--report", type=Path, help="write a JSON report here")
    args = ap.parse_args(argv)
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")

    release = json.loads(args.release.read_text())
    waves, settings = load_plan(args.plan)
    ctl = Controller(
        load_inventory(args.inventory),
        waves,
        update_timeout=settings.get("update_timeout_seconds", 180),
        poll_interval=settings.get("poll_interval_seconds", 2),
    )
    results = ctl.run(release)
    print_report(results, release["version"])
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(
            {"version": release["version"], "waves": [
                {"name": w.name, "halted": w.halted, "results": [r.__dict__ for r in w.results]} for w in results
            ]}, indent=2))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
