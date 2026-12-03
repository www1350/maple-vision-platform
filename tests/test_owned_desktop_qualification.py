"""A green pytest process cannot substitute for actual native-case execution."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("fixture_source", "passed", "cases", "skips", "failures"),
    [
        ("def test_gate():\n    assert True\n", True, 1, 0, 0),
        ("import pytest\ndef test_gate():\n    pytest.skip('unavailable')\n", False, 1, 1, 0),
        ("def test_gate():\n    assert False, 'intentional driver fixture'\n", False, 1, 0, 1),
        (
            "import pytest\n@pytest.mark.parametrize('item', [1, 2])\n"
            "def test_gate(item):\n    assert item\n",
            False,
            2,
            0,
            0,
        ),
    ],
    ids=("one_actual_case", "zero_exit_skip", "failed_case", "changed_denominator"),
)
def test_native_driver_requires_one_executed_passing_case(
    tmp_path, fixture_source, passed, cases, skips, failures
):
    script = Path(__file__).resolve().parents[1] / "scripts/verify_owned_desktop_loop.py"
    specification = importlib.util.spec_from_file_location("native_owned_qualification", script)
    assert specification is not None and specification.loader is not None
    driver = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(driver)
    fixture = tmp_path / "driver-fixture"
    (fixture / "tests").mkdir(parents=True)
    (fixture / "tests/test_owned_desktop_loop_windows.py").write_text(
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
