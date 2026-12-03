"""A green pytest process cannot substitute for actual native-case execution."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


def test_explicit_ground_fixture_does_not_collide_with_the_normal_player_catalog(tmp_path):
    from maple_vision.class_package import ClassPackage, load_class_package
    from maple_vision.owned_desktop_protocol import make_configuration
    from maple_vision.workbench import Workbench

    resources = Path(__file__).resolve().parents[1] / "src/maple_vision/resources/practice"
    ground = ClassPackage.from_manifest(make_configuration("1" * 32, "2" * 64)["class_package"])
    original = load_class_package(resources / "classes/throwing_star.json")
    assert ground.bindings.combat == "standing_throw" and ground.bindings.airborne is None
    assert original.bindings.airborne == "jump_throw"
    # The native-only variant deliberately shares the game's class_id. It
    # must be explicit content, outside the normal automatic class directory.
    assert ground.class_id == original.class_id == "throwing_star"
    assert not (resources / "classes/throwing_star_ground.json").exists()
    manager = Workbench(tmp_path / "normal-player", resources)
    try:
        assert manager.classes["throwing_star"].manifest() == original.manifest()
        assert set(manager.classes) == {"assassin", "dragon_knight", "cleric", "throwing_star"}
        assert "dead-forest-layered-hunt" in manager.missions
    finally:
        manager.close()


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
