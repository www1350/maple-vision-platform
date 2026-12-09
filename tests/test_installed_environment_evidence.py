"""Installed-driver boundary tests with authored HTTP data, not installed runtime proof."""

import copy

import pytest
from fastapi.testclient import TestClient

from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.workbench_api import create_app
from scripts import verify_installed_player as driver

ORIGIN = "http://127.0.0.1"


def bridge(http, monkeypatch, workspace, fault=None):
    def request_json(origin, path, body=None):
        assert origin == ORIGIN
        reply = http.get(path) if body is None else http.post(path, json=body)
        assert reply.status_code < 400, reply.text
        value = reply.json()
        if path.endswith("/environment-snapshot"):
            if body is None and fault == "response":
                value["result"]["snapshot"]["resources"]["logical_cpu_count"]["value"] = 999
            elif body is not None and fault == "source_bytes":
                fixed = (
                    workspace
                    / "acceptance/environment-snapshots/snapshots"
                    / (value["result"]["snapshot_id"] + ".json")
                )
                fixed.write_bytes(fixed.read_bytes() + b"\n")
        return value

    monkeypatch.setattr(driver, "request_json", request_json)


def test_environment_driver_keeps_fixed_bytes_and_reads_after_service_reopen(tmp_path, monkeypatch):
    workspace, output = tmp_path / "workspace", tmp_path / "output"
    output.mkdir()
    original = AcceptanceWorkbench.current_environment
    samples = []

    def controlled_current_environment(service):
        value = copy.deepcopy(original(service))
        samples.append(len(samples) + 1)
        value["resources"]["observed_at_utc"] = f"2026-12-01T00:00:0{len(samples)}.000Z"
        value["resources"]["logical_cpu_count"] = {
            "value": 2 * len(samples),
            "source": "os.cpu_count",
            "unavailable_reason": None,
        }
        return value

    monkeypatch.setattr(AcceptanceWorkbench, "current_environment", controlled_current_environment)
    with TestClient(create_app(workspace), base_url=ORIGIN) as http:
        bridge(http, monkeypatch, workspace)
        evidence = driver.verify_installed_environment_case(ORIGIN, workspace, output)
        assert samples == [1]
        assert (
            evidence["fixed_response"]["result"]["snapshot"]["resources"]["logical_cpu_count"][
                "value"
            ]
            == 2
        )
        retained = output / evidence["retained_snapshot"]["file"]
        fixed = retained.read_bytes()
    with TestClient(create_app(workspace), base_url=ORIGIN) as reopened:
        bridge(reopened, monkeypatch, workspace)
        driver.verify_reopened_environment_case(ORIGIN, workspace, evidence)
        # One capture plus the driver's explicit current-environment read;
        # all history GETs and service construction made zero additional calls.
        assert samples == [1, 2]
        assert evidence["persisted_across_server_process_restart"] is True
        assert evidence["historical_get_did_not_change_store_bytes"] is True
        assert "logical_cpu_count" in evidence["separate_current_resource_values_changed"]
        assert retained.read_bytes() == fixed
        assert evidence["ready_for_user_acceptance"] is False


@pytest.mark.parametrize("fault", ["response", "source_bytes"])
def test_environment_driver_rejects_substituted_read_or_changed_raw_bytes(
    tmp_path, monkeypatch, fault
):
    workspace, output = tmp_path / "workspace", tmp_path / "output"
    output.mkdir()
    with TestClient(create_app(workspace), base_url=ORIGIN) as http:
        bridge(http, monkeypatch, workspace, fault)
        expected = "history read changed" if fault == "response" else "actual saved bytes"
        with pytest.raises(ValueError, match=expected):
            driver.verify_installed_environment_case(ORIGIN, workspace, output)
    assert list(output.iterdir()) == []
