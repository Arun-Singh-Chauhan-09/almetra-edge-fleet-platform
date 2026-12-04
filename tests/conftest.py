import json
import threading
import time
from pathlib import Path

import pytest

from edgefleet import agent as agent_mod
from edgefleet import artifact_server
from edgefleet.build_release import build

SPECS = Path(__file__).resolve().parent.parent / "releases" / "specs"


def start(server):
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


@pytest.fixture
def artifacts(tmp_path):
    """Build small (1 MB) bundles and serve them. Returns (base_url, releases)."""
    out = tmp_path / "artifacts"
    server = start(artifact_server.serve(out, host="127.0.0.1", port=0))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    releases = {}
    for spec in SPECS.glob("*.json"):
        d = build(spec, out, base, tmp_path / "releases", image_mb=1)
        releases[d["version"]] = d
    yield base, releases, out
    server.shutdown()


@pytest.fixture
def make_device(tmp_path):
    """Factory: start an agent with fast trial timings. Returns (agent, url)."""
    servers = []

    def _make(device_id="dev-1", ring_dir=None):
        a = agent_mod.Agent(device_id, "test-site", tmp_path / (ring_dir or device_id),
                            trial_seconds=0.3, trial_checks=3, download_attempts=4, backoff_cap=0.2)
        srv = start(agent_mod.serve(a, host="127.0.0.1", port=0))
        servers.append(srv)
        return a, f"http://127.0.0.1:{srv.server_address[1]}"

    yield _make
    for s in servers:
        s.shutdown()


def wait_terminal(a, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if a.state["update"]["state"] in ("committed", "rolled_back", "failed"):
            return a.state["update"]["state"]
        time.sleep(0.05)
    raise AssertionError(f"no terminal state: {json.dumps(a.state['update'])}")
