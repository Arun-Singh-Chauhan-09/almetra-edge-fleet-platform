from edgefleet.controller import Controller, Device, DeviceClient, Wave, exit_code

WAVES = [
    Wave("canary", "canary", soak_seconds=0, max_failure_ratio=0.0),
    Wave("early", "early", soak_seconds=0, max_failure_ratio=0.0),
    Wave("broad", "broad", soak_seconds=0, max_failure_ratio=0.34),
]


def fleet(make_device):
    rings = ["canary", "early", "early", "broad", "broad", "broad"]
    agents, devices = [], []
    for i, ring in enumerate(rings, 1):
        a, url = make_device(f"dev-{i}")
        agents.append(a)
        devices.append(Device(f"dev-{i}", url, ring))
    return agents, devices


def controller(devices):
    return Controller(devices, WAVES, client=DeviceClient(timeout=2, attempts=2, backoff=0.05),
                      update_timeout=20, poll_interval=0.1)


def test_good_release_reaches_whole_fleet(artifacts, make_device):
    _, releases, _ = artifacts
    agents, devices = fleet(make_device)
    results = controller(devices).run(releases["1.1.0"])
    assert [w.name for w in results] == ["canary", "early", "broad"]
    assert all(a.status()["version"] == "1.1.0" for a in agents)
    assert exit_code(results) == 0


def test_bad_release_halts_at_canary_and_rest_untouched(artifacts, make_device):
    _, releases, _ = artifacts
    agents, devices = fleet(make_device)
    results = controller(devices).run(releases["1.2.0"])
    assert len(results) == 1 and results[0].halted
    assert results[0].results[0].outcome == "rolled_back"
    assert all(a.status()["version"] == "1.0.0" for a in agents)
    assert all(a.state["counters"]["rolled_back"] == 0 for a in agents[1:])  # never even tried
    assert exit_code(results) == 2


def test_offline_device_is_deferred_not_failed(artifacts, make_device):
    _, releases, _ = artifacts
    agents, devices = fleet(make_device)
    devices[4] = Device("dev-5", "http://127.0.0.1:1", "broad")  # unplugged uplink
    results = controller(devices).run(releases["1.1.0"])
    broad = results[2]
    assert not broad.halted
    assert {r.device: r.outcome for r in broad.results}["dev-5"] == "deferred"
    assert exit_code(results) == 3


def test_rerun_skips_devices_already_on_target(artifacts, make_device):
    _, releases, _ = artifacts
    _, devices = fleet(make_device)
    ctl = controller(devices)
    ctl.run(releases["1.1.0"])
    second = ctl.run(releases["1.1.0"])
    assert all(r.outcome == "skipped" for w in second for r in w.results)


def test_fixed_release_after_incident(artifacts, make_device):
    _, releases, _ = artifacts
    agents, devices = fleet(make_device)
    ctl = controller(devices)
    assert exit_code(ctl.run(releases["1.2.0"])) == 2
    assert exit_code(ctl.run(releases["1.3.0"])) == 0
    assert all(a.status()["version"] == "1.3.0" for a in agents)
