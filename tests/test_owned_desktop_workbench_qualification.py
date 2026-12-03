"""Driver denominator checks and a real TCP harness check without native claims."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(
    ("fixture_source", "passed", "cases", "skips", "failures"),
    [
        ("def test_gate():\n    assert True\n", True, 1, 0, 0),
        ("import pytest\ndef test_gate():\n    pytest.skip('unavailable')\n", False, 1, 1, 0),
        ("def test_gate():\n    assert False, 'retained driver fixture'\n", False, 1, 0, 1),
        (
            "import pytest\n@pytest.mark.parametrize('item', [1, 2])\n"
            "def test_gate(item):\n    assert item\n",
            False,
            2,
            0,
            0,
        ),
    ],
    ids=("one_executed_case", "zero_exit_skip", "failed_case", "changed_denominator"),
)
def test_http_native_driver_requires_exactly_one_executed_passing_case(
    tmp_path, fixture_source, passed, cases, skips, failures
):
    script = Path(__file__).resolve().parents[1] / "scripts/verify_owned_desktop_workbench.py"
    specification = importlib.util.spec_from_file_location("native_http_qualification", script)
    assert specification is not None and specification.loader is not None
    driver = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(driver)
    fixture = tmp_path / "driver-fixture"
    (fixture / "tests").mkdir(parents=True)
    (fixture / "tests/test_owned_desktop_workbench_windows.py").write_text(
        fixture_source, encoding="utf-8"
    )
    output = tmp_path / "driver-result"
    output.mkdir()
    result = driver.run_case(fixture, output, "test_gate")
    assert result["passed"] is passed
    assert result["timed_out"] is False and result["forced_termination"] is False
    assert result["junit"]["testcases"] == cases
    assert result["junit"]["skipped"] == skips
    assert result["junit"]["failures"] == failures
    assert (output / "test_gate/stdout.log").is_file()
    assert (output / "test_gate/stderr.log").is_file()
    assert (output / "test_gate/driver.json").is_file()


def test_native_http_harness_uses_real_tcp_and_root_lease_without_launching_practice(
    tmp_path, monkeypatch
):
    import test_owned_desktop_workbench_windows as native

    monkeypatch.setattr(
        native,
        "ObservedNativeBackend",
        lambda **_: SimpleNamespace(frames=[], release=threading.Event()),
    )
    case = native.NativeHTTPCase(tmp_path, monkeypatch)
    try:
        case.start_server()
        response = case.request("GET", "/api/owned-desktop-practice")
        assert response.json()["sessions"] == [] and case.loops == []
        case.lock_probe(expected_locked=True)
        case.finish_server()
        case.lock_probe(expected_locked=False)
        assert case.report["server_exits"] == [
            {"thread_alive": False, "errors": [], "lifespan_failed": False}
        ]
    finally:
        case.cleanup()
