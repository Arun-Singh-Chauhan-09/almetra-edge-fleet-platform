import pytest

from edgefleet.agent import Agent
from edgefleet.triage import triage


@pytest.fixture
def agent(tmp_path):
    return Agent("dev-t", "site", tmp_path / "t")


def verdicts(agent):
    return {(f.component, f.verdict) for f in triage(agent.status())}


def test_healthy_device_has_no_findings(agent):
    assert triage(agent.status()) == []


@pytest.mark.parametrize("fault,expected", [
    ("camera_unplugged", ("cam-1", "hardware")),
    ("camera_pipeline_crash", ("cam-1", "software")),
    ("disk_fill", ("disk", "software")),
    ("disk_failing", ("disk", "hardware")),
    ("gpu_fan_failure", ("gpu", "hardware")),
    ("gpu_xid_79", ("gpu", "hardware")),
    ("gpu_xid_13", ("gpu", "software")),
])
def test_fault_is_classified(agent, fault, expected):
    agent.inject_fault(fault)
    assert expected in verdicts(agent)


def test_failing_disk_wins_over_full_disk(agent):
    agent.inject_fault("disk_fill")
    agent.inject_fault("disk_failing")
    assert ("disk", "hardware") in verdicts(agent)
    assert ("disk", "software") not in verdicts(agent)
