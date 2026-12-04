"""Edge device agent.

Runs on every (simulated) factory edge device. It owns three jobs:

1. Updates with A/B slots. A new release is downloaded into the slot that is
   NOT running, checked against its sha256, then the device "boots" into it on
   trial. If the health check fails during the trial, the agent switches back
   to the old slot by itself. The controller does not need to be reachable for
   this, which matters on factory networks.
2. Resumable downloads. Factory uplinks drop. The agent keeps the partial file
   and continues with an HTTP Range request instead of starting again.
3. Health and fault signals. It exposes /status (JSON) and /metrics
   (Prometheus text). The signals are chosen so a human or triage.py can tell a
   software fault from a hardware fault.

Everything here is simulated: there is no real camera, GPU or bootloader. The
release bundle carries a "simulate" block that decides how the new version
behaves (for example a GPU driver that breaks the camera pipeline).

Standard library only, so the code can be read top to bottom.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("edge-agent")

CAMERAS = ("cam-1", "cam-2")
MIN_CAMERA_FPS = 10.0
MAX_INFERENCE_MS = 100.0
CHUNK = 64 * 1024

BASELINE_MANIFEST = {
    "version": "1.0.0",
    "components": {
        "inference-app": "1.0.0",
        "model": "defect-net-2026.09",
        "os_image": "ubuntu-22.04.4-edge.1",
        "kernel": "5.15.0-119",
        "nvidia_driver": "535.161.08",
    },
    "simulate": {"camera_fps": 25, "inference_ms": 42, "crash_on_start": False},
}

FAULTS = (
    "camera_unplugged",       # cable or camera dead: link down, 0 fps
    "camera_pipeline_crash",  # link up, capture process keeps restarting
    "disk_fill",              # logs or recordings filling the disk
    "disk_failing",           # SMART reallocated sectors rising
    "gpu_fan_failure",        # fan at 0 rpm, GPU hot
    "gpu_xid_79",             # NVIDIA Xid 79: GPU fell off the bus (hardware)
    "gpu_xid_13",             # NVIDIA Xid 13: graphics engine exception (usually app/driver)
)


class UpdateError(Exception):
    pass


class Agent:
    def __init__(
        self,
        device_id: str,
        site: str,
        state_dir: Path,
        trial_seconds: float = 6.0,
        trial_checks: int = 3,
        download_attempts: int = 10,
        backoff_cap: float = 30.0,
    ) -> None:
        self.device_id = device_id
        self.site = site
        self.state_dir = Path(state_dir)
        self.trial_seconds = trial_seconds
        self.trial_checks = trial_checks
        self.download_attempts = download_attempts
        self.backoff_cap = backoff_cap
        self.lock = threading.Lock()
        self.worker: threading.Thread | None = None
        self.started = time.time()
        self.faults: set[str] = set()
        self.pipeline_restarts = {cam: 0 for cam in CAMERAS}
        self.state = self._load_or_init_state()

    # ------------------------------------------------------------------ state
    def _state_file(self) -> Path:
        return self.state_dir / "state.json"

    def _load_or_init_state(self) -> dict:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self._state_file().exists():
            return json.loads(self._state_file().read_text())
        slot_a = self.state_dir / "slots" / "a"
        slot_a.mkdir(parents=True, exist_ok=True)
        (slot_a / "manifest.json").write_text(json.dumps(BASELINE_MANIFEST))
        state = {
            "active_slot": "a",
            "slots": {"a": BASELINE_MANIFEST["version"], "b": None},
            "update": {"state": "idle", "target": None, "error": None, "bytes": 0},
            "counters": {"committed": 0, "rolled_back": 0, "failed": 0, "download_retries": 0},
            "last_rollback_reason": None,
        }
        self._write_state(state)
        return state

    def _write_state(self, state: dict) -> None:
        # write-then-rename so a power cut never leaves a half-written state file
        tmp = self._state_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        os.replace(tmp, self._state_file())

    def _save(self) -> None:
        self._write_state(self.state)

    @staticmethod
    def other(slot: str) -> str:
        return "b" if slot == "a" else "a"

    def active_manifest(self) -> dict:
        path = self.state_dir / "slots" / self.state["active_slot"] / "manifest.json"
        return json.loads(path.read_text())

    # ---------------------------------------------------------------- signals
    def signals(self) -> dict:
        """Current health signals, from the running release plus any injected faults."""
        sim = self.active_manifest().get("simulate", {})
        crashed = bool(sim.get("crash_on_start"))
        base_fps = 0.0 if crashed else float(sim.get("camera_fps", 25))
        cameras = []
        for cam in CAMERAS:
            link_up = True
            fps = base_fps
            if cam == "cam-1" and "camera_unplugged" in self.faults:
                link_up, fps = False, 0.0
            if cam == "cam-1" and "camera_pipeline_crash" in self.faults:
                fps = 0.0
                self.pipeline_restarts[cam] += 1
            if base_fps == 0.0 and not crashed:
                # release-level camera break (e.g. driver/userspace mismatch):
                # the camera is fine, the software can't read it
                self.pipeline_restarts[cam] += 1
            cameras.append(
                {"id": cam, "fps": fps, "link_up": link_up, "pipeline_restarts": self.pipeline_restarts[cam]}
            )
        xid = 79 if "gpu_xid_79" in self.faults else 13 if "gpu_xid_13" in self.faults else None
        gpu_fan_dead = "gpu_fan_failure" in self.faults
        return {
            "app_running": not crashed,
            "cameras": cameras,
            "inference_ms": None if crashed else float(sim.get("inference_ms", 40)),
            "disk": {
                "used_ratio": 0.97 if "disk_fill" in self.faults else 0.41,
                "smart_reallocated_sectors": 120 if "disk_failing" in self.faults else 0,
            },
            "gpu": {
                "temp_c": 93.0 if gpu_fan_dead else 61.0,
                "fan_rpm": 0 if gpu_fan_dead else 2400,
                "last_xid": xid,
                "driver": self.active_manifest()["components"].get("nvidia_driver"),
            },
        }

    def healthy(self, sig: dict | None = None) -> tuple[bool, str]:
        sig = sig or self.signals()
        if not sig["app_running"]:
            return False, "inference app not running"
        for cam in sig["cameras"]:
            if cam["fps"] < MIN_CAMERA_FPS:
                return False, f"{cam['id']} at {cam['fps']} fps (min {MIN_CAMERA_FPS})"
        if sig["inference_ms"] is not None and sig["inference_ms"] > MAX_INFERENCE_MS:
            return False, f"inference {sig['inference_ms']} ms (max {MAX_INFERENCE_MS})"
        return True, "ok"

    def status(self) -> dict:
        sig = self.signals()
        ok, reason = self.healthy(sig)
        manifest = self.active_manifest()
        return {
            "device_id": self.device_id,
            "site": self.site,
            "version": manifest["version"],
            "components": manifest["components"],
            "active_slot": self.state["active_slot"],
            "slots": self.state["slots"],
            "update": self.state["update"],
            "counters": self.state["counters"],
            "last_rollback_reason": self.state["last_rollback_reason"],
            "healthy": ok,
            "health_reason": reason,
            "faults": sorted(self.faults),
            "signals": sig,
            "uptime_seconds": round(time.time() - self.started, 1),
        }

    # ---------------------------------------------------------------- updates
    def start_update(self, version: str, url: str, sha256: str) -> tuple[int, dict]:
        with self.lock:
            upd = self.state["update"]
            if self.active_manifest()["version"] == version and upd["state"] in ("idle", "committed"):
                return 200, {"result": "already_on_version", "version": version}
            if self.worker and self.worker.is_alive():
                if upd["target"] == version:
                    return 202, {"result": "in_progress", "version": version}
                return 409, {"result": "busy", "target": upd["target"]}
            self.state["update"] = {"state": "downloading", "target": version, "error": None, "bytes": 0}
            self._save()
            self.worker = threading.Thread(target=self._run_update, args=(version, url, sha256), daemon=True)
            self.worker.start()
        return 202, {"result": "accepted", "version": version}

    def _set_update(self, **fields) -> None:
        with self.lock:
            self.state["update"].update(fields)
            self._save()

    def _run_update(self, version: str, url: str, sha256: str) -> None:
        inactive = self.other(self.state["active_slot"])
        slot_dir = self.state_dir / "slots" / inactive
        part = self.state_dir / f"download-{version}.part"
        try:
            self._download(url, part)
            self._set_update(state="verifying")
            digest = sha256_file(part)
            if digest != sha256:
                part.unlink(missing_ok=True)
                raise UpdateError(f"sha256 mismatch: got {digest[:12]}, want {sha256[:12]}")
            self._set_update(state="installing")
            install_bundle(part, slot_dir)
            part.unlink(missing_ok=True)
            manifest = json.loads((slot_dir / "manifest.json").read_text())
            if manifest.get("version") != version:
                raise UpdateError(f"bundle says version {manifest.get('version')}, expected {version}")
        except Exception as exc:  # download/verify/install failed: active slot untouched
            log.error("update %s failed before switch: %s", version, exc)
            with self.lock:
                self.state["update"].update(state="failed", error=str(exc))
                self.state["counters"]["failed"] += 1
                self._save()
            return
        self._trial_boot(inactive, version)

    def _trial_boot(self, new_slot: str, version: str) -> None:
        old_slot = self.state["active_slot"]
        with self.lock:
            self.state["slots"][new_slot] = version
            self.state["active_slot"] = new_slot  # "reboot" into the new slot on trial
            self.state["update"].update(state="trial", error=None)
            self._save()
        log.info("trial boot into slot %s (%s)", new_slot, version)
        interval = self.trial_seconds / max(self.trial_checks, 1)
        for _ in range(self.trial_checks):
            time.sleep(interval)
            ok, reason = self.healthy()
            if not ok:
                self._rollback(old_slot, f"trial health check failed on {version}: {reason}")
                return
        with self.lock:
            self.state["update"].update(state="committed")
            self.state["counters"]["committed"] += 1
            self._save()
        log.info("committed %s in slot %s", version, new_slot)

    def _rollback(self, to_slot: str, reason: str) -> None:
        with self.lock:
            self.state["active_slot"] = to_slot
            self.state["update"].update(state="rolled_back", error=reason)
            self.state["counters"]["rolled_back"] += 1
            self.state["last_rollback_reason"] = reason
            self._save()
        log.warning("rolled back to slot %s: %s", to_slot, reason)

    def manual_rollback(self, reason: str) -> tuple[int, dict]:
        """Controller asks to go back to the previous slot (wave halted)."""
        if self.worker and self.worker.is_alive():
            return 409, {"result": "busy"}
        prev = self.other(self.state["active_slot"])
        if self.state["slots"].get(prev) is None:
            return 409, {"result": "no_previous_slot"}
        self._rollback(prev, reason)
        return 200, {"result": "rolled_back", "version": self.active_manifest()["version"]}

    def _download(self, url: str, part: Path) -> None:
        """Download with retry, exponential backoff and HTTP Range resume."""
        delay = 1.0
        for attempt in range(1, self.download_attempts + 1):
            have = part.stat().st_size if part.exists() else 0
            req = urllib.request.Request(url)
            if have:
                req.add_header("Range", f"bytes={have}-")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    mode = "ab" if have and resp.status == 206 else "wb"
                    if mode == "wb":
                        have = 0
                    with open(part, mode) as fh:
                        while True:
                            chunk = resp.read(CHUNK)
                            if not chunk:
                                break
                            fh.write(chunk)
                            have += len(chunk)
                            self.state["update"]["bytes"] = have
                expected = resp.headers.get("X-Total-Length")
                if expected and have < int(expected):
                    raise ConnectionError(f"short read {have}/{expected}")
                return
            except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, OSError) as exc:
                with self.lock:
                    self.state["counters"]["download_retries"] += 1
                    self._save()
                log.warning("download attempt %d failed at %d bytes: %s", attempt, have, exc)
                if attempt == self.download_attempts:
                    raise UpdateError(f"download failed after {attempt} attempts: {exc}") from exc
                time.sleep(delay)
                delay = min(delay * 2, self.backoff_cap)

    # ----------------------------------------------------------------- faults
    def inject_fault(self, fault: str) -> tuple[int, dict]:
        if fault == "clear":
            self.faults.clear()
            return 200, {"faults": []}
        if fault not in FAULTS:
            return 400, {"error": f"unknown fault {fault}", "known": list(FAULTS)}
        self.faults.add(fault)
        return 200, {"faults": sorted(self.faults)}

    # ---------------------------------------------------------------- metrics
    def metrics(self) -> str:
        st = self.status()
        sig = st["signals"]
        lines = [
            "# HELP edge_release_info Release running on the active slot.",
            "# TYPE edge_release_info gauge",
            f'edge_release_info{{version="{st["version"]}",slot="{st["active_slot"]}",'
            f'nvidia_driver="{st["components"].get("nvidia_driver")}",kernel="{st["components"].get("kernel")}"}} 1',
            "# TYPE edge_healthy gauge",
            f"edge_healthy {int(st['healthy'])}",
            "# TYPE edge_app_running gauge",
            f"edge_app_running {int(sig['app_running'])}",
            "# TYPE edge_update_in_progress gauge",
            f"edge_update_in_progress {int(st['update']['state'] in ('downloading', 'verifying', 'installing', 'trial'))}",
            "# TYPE edge_update_committed_total counter",
            f"edge_update_committed_total {st['counters']['committed']}",
            "# TYPE edge_update_rollbacks_total counter",
            f"edge_update_rollbacks_total {st['counters']['rolled_back']}",
            "# TYPE edge_update_failed_total counter",
            f"edge_update_failed_total {st['counters']['failed']}",
            "# TYPE edge_update_download_retries_total counter",
            f"edge_update_download_retries_total {st['counters']['download_retries']}",
            "# TYPE edge_camera_fps gauge",
        ]
        for cam in sig["cameras"]:
            lines.append(f'edge_camera_fps{{camera="{cam["id"]}"}} {cam["fps"]}')
        lines.append("# TYPE edge_camera_link_up gauge")
        for cam in sig["cameras"]:
            lines.append(f'edge_camera_link_up{{camera="{cam["id"]}"}} {int(cam["link_up"])}')
        lines.append("# TYPE edge_camera_pipeline_restarts_total counter")
        for cam in sig["cameras"]:
            lines.append(f'edge_camera_pipeline_restarts_total{{camera="{cam["id"]}"}} {cam["pipeline_restarts"]}')
        lines += [
            "# TYPE edge_inference_latency_ms gauge",
            f"edge_inference_latency_ms {sig['inference_ms'] if sig['inference_ms'] is not None else 'NaN'}",
            "# TYPE edge_disk_used_ratio gauge",
            f"edge_disk_used_ratio {sig['disk']['used_ratio']}",
            "# TYPE edge_disk_smart_reallocated_sectors gauge",
            f"edge_disk_smart_reallocated_sectors {sig['disk']['smart_reallocated_sectors']}",
            "# TYPE edge_gpu_temperature_celsius gauge",
            f"edge_gpu_temperature_celsius {sig['gpu']['temp_c']}",
            "# TYPE edge_gpu_fan_rpm gauge",
            f"edge_gpu_fan_rpm {sig['gpu']['fan_rpm']}",
            "# TYPE edge_gpu_last_xid gauge",
            f"edge_gpu_last_xid {sig['gpu']['last_xid'] or 0}",
        ]
        return "\n".join(lines) + "\n"


# -------------------------------------------------------------------- helpers
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def install_bundle(bundle: Path, slot_dir: Path) -> None:
    """Unpack a release tarball into a slot, refusing unsafe paths."""
    if slot_dir.exists():
        shutil.rmtree(slot_dir)
    slot_dir.mkdir(parents=True)
    with tarfile.open(bundle, "r:gz") as tar:
        for member in tar.getmembers():
            target = (slot_dir / member.name).resolve()
            if not str(target).startswith(str(slot_dir.resolve())) or not (member.isfile() or member.isdir()):
                raise UpdateError(f"unsafe entry in bundle: {member.name}")
        tar.extractall(slot_dir, filter="data")  # members also checked above
    if not (slot_dir / "manifest.json").exists():
        raise UpdateError("bundle has no manifest.json")


# ----------------------------------------------------------------- HTTP layer
def make_handler(agent: Agent):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quieter access log
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, code: int, body, content_type: str = "application/json") -> None:
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json_body(self) -> dict:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length) or b"{}")

        def do_GET(self):
            if self.path == "/status":
                self._send(200, agent.status())
            elif self.path == "/metrics":
                self._send(200, agent.metrics(), "text/plain; version=0.0.4")
            elif self.path == "/healthz":
                self._send(200, {"ok": True})  # process alive; NOT the same as healthy
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            try:
                body = self._json_body()
            except json.JSONDecodeError:
                return self._send(400, {"error": "invalid json"})
            if self.path == "/update":
                missing = [k for k in ("version", "url", "sha256") if not body.get(k)]
                if missing:
                    return self._send(400, {"error": f"missing {missing}"})
                code, resp = agent.start_update(body["version"], body["url"], body["sha256"])
            elif self.path == "/rollback":
                code, resp = agent.manual_rollback(body.get("reason", "requested by controller"))
            elif self.path == "/fault":
                code, resp = agent.inject_fault(body.get("type", ""))
            else:
                code, resp = 404, {"error": "not found"}
            self._send(code, resp)

    return Handler


def serve(agent: Agent, host: str = "0.0.0.0", port: int = 8080) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(agent))


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    agent = Agent(
        device_id=os.environ.get("DEVICE_ID", "edge-dev"),
        site=os.environ.get("SITE", "lab"),
        state_dir=Path(os.environ.get("STATE_DIR", "/var/lib/edge-agent")),
        trial_seconds=float(os.environ.get("TRIAL_SECONDS", "6")),
    )
    port = int(os.environ.get("PORT", "8080"))
    log.info("edge agent %s (%s) on :%d running %s", agent.device_id, agent.site, port, agent.active_manifest()["version"])
    serve(agent, port=port).serve_forever()


if __name__ == "__main__":
    main()
