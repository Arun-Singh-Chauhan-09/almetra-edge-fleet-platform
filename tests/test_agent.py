import json
import threading
import urllib.request

from conftest import start, wait_terminal

from edgefleet import artifact_server
from edgefleet.build_release import build
from conftest import SPECS


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def rel(d):
    return {k: d[k] for k in ("version", "url", "sha256")}


def test_good_release_commits_into_other_slot(artifacts, make_device):
    _, releases, _ = artifacts
    a, url = make_device()
    assert a.status()["version"] == "1.0.0" and a.state["active_slot"] == "a"
    code, _ = post(f"{url}/update", rel(releases["1.1.0"]))
    assert code == 202
    assert wait_terminal(a) == "committed"
    st = a.status()
    assert st["version"] == "1.1.0"
    assert st["active_slot"] == "b"
    assert st["slots"] == {"a": "1.0.0", "b": "1.1.0"}
    assert st["components"]["nvidia_driver"] == "535.216.01"


def test_bad_release_rolls_back_on_device_by_itself(artifacts, make_device):
    _, releases, _ = artifacts
    a, url = make_device()
    post(f"{url}/update", rel(releases["1.2.0"]))
    assert wait_terminal(a) == "rolled_back"
    st = a.status()
    assert st["version"] == "1.0.0" and st["active_slot"] == "a"
    assert st["healthy"]
    assert "0.0 fps" in st["last_rollback_reason"]
    assert st["counters"]["rolled_back"] == 1


def test_checksum_mismatch_never_switches_slot(artifacts, make_device):
    _, releases, _ = artifacts
    a, url = make_device()
    bad = dict(rel(releases["1.1.0"]), sha256="0" * 64)
    post(f"{url}/update", bad)
    assert wait_terminal(a) == "failed"
    assert "sha256 mismatch" in a.state["update"]["error"]
    assert a.status()["version"] == "1.0.0" and a.state["active_slot"] == "a"


def test_update_is_idempotent(artifacts, make_device):
    _, releases, _ = artifacts
    a, url = make_device()
    post(f"{url}/update", rel(releases["1.1.0"]))
    wait_terminal(a)
    code, body = post(f"{url}/update", rel(releases["1.1.0"]))
    assert code == 200 and body["result"] == "already_on_version"


def test_download_resumes_after_connection_drop(tmp_path, make_device):
    """Uplink dies after 300 KB; the agent resumes with a Range request."""
    out = tmp_path / "flaky"
    srv = start(artifact_server.serve(out, host="127.0.0.1", port=0, drop_after=300 * 1024))
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    d = build(SPECS / "1.1.0.json", out, base, tmp_path / "rel", image_mb=1)
    a, url = make_device()
    post(f"{url}/update", rel(d))
    assert wait_terminal(a) == "committed"
    assert a.state["counters"]["download_retries"] >= 1
    srv.shutdown()


def test_unreachable_artifact_fails_safely(make_device):
    a, url = make_device()
    post(f"{url}/update", {"version": "9.9.9", "url": "http://127.0.0.1:1/x.tar.gz", "sha256": "a" * 64})
    assert wait_terminal(a) == "failed"
    assert a.status()["version"] == "1.0.0"


def test_state_survives_restart(artifacts, make_device, tmp_path):
    from edgefleet.agent import Agent
    _, releases, _ = artifacts
    a, url = make_device("dev-r")
    post(f"{url}/update", rel(releases["1.1.0"]))
    wait_terminal(a)
    again = Agent("dev-r", "test-site", tmp_path / "dev-r")
    assert again.status()["version"] == "1.1.0"


def test_manual_rollback_returns_to_previous_slot(artifacts, make_device):
    _, releases, _ = artifacts
    a, url = make_device()
    post(f"{url}/update", rel(releases["1.1.0"]))
    wait_terminal(a)
    code, body = post(f"{url}/rollback", {"reason": "wave halted"})
    assert code == 200 and body["version"] == "1.0.0"


def test_metrics_expose_fault_signals(make_device):
    a, url = make_device()
    post(f"{url}/fault", {"type": "camera_unplugged"})
    with urllib.request.urlopen(f"{url}/metrics") as r:
        text = r.read().decode()
    assert 'edge_camera_link_up{camera="cam-1"} 0' in text
    assert 'edge_camera_fps{camera="cam-1"} 0.0' in text
    assert "edge_healthy 0" in text
    code, _ = post(f"{url}/fault", {"type": "nonsense"})
    assert code == 400


def test_concurrent_update_requests_start_one_worker(artifacts, make_device):
    _, releases, _ = artifacts
    a, url = make_device()
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(post(f"{url}/update", rel(releases["1.1.0"]))[0]))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wait_terminal(a)
    assert a.state["counters"]["committed"] == 1
    assert set(codes) <= {200, 202}
