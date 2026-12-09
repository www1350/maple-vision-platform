"""Actual small pytest children test the runner; these are not native/Tk evidence."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import verify_native_pytest_isolation as isolation


def fixture_case(tmp_path: Path, body: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    (tmp_path / "test_process.py").write_text(
        "import os\nfrom pathlib import Path\nimport pytest\nseen = []\n"
        "@pytest.mark.parametrize('part', ['first', 'second'])\n"
        "def test_process(part):\n"
        "    assert not seen, 'a previous parameter ran in this interpreter'\n"
        "    seen.append(part)\n"
        "    with Path('executed.txt').open('a', encoding='utf-8') as out:\n"
        "        out.write(f'{part} {os.getpid()}\\n')\n" + body,
        encoding="utf-8",
    )
    selectors = ("test_process.py::test_process",)
    expected = tuple(f"{selectors[0]}[{part}]" for part in ("first", "second"))
    return selectors, expected


def test_parameters_really_use_fresh_processes(tmp_path):
    selectors, expected = fixture_case(tmp_path, "")
    output = tmp_path / "receipts"
    assert isolation.run_cases(tmp_path, output, selectors, expected) == 0
    report = json.loads((output / "native-pytest-isolation.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    executed = (tmp_path / "executed.txt").read_text(encoding="utf-8").splitlines()
    assert [line.split()[0] for line in executed] == ["first", "second"]
    assert [int(line.split()[1]) for line in executed] == [r["pid"] for r in report["cases"]]
    assert len({r["pid"] for r in report["cases"]}) == 2
    assert all(r["exit_code"] == 0 and r["one_passed_case"] for r in report["cases"])
    assert len(list(output.glob("pytest-*.xml"))) == 2


@pytest.mark.parametrize(
    "receipt_name", ["native-pytest-isolation.json", "native-pytest-collection.json"]
)
def test_existing_receipt_is_unchanged_and_no_child_is_started(tmp_path, monkeypatch, receipt_name):
    selectors, expected = fixture_case(tmp_path, "")
    output = tmp_path / "receipts"
    output.mkdir()
    other = output / "other-step.txt"
    other.write_bytes(b"unrelated original artifact\r\n")
    assert isolation.run_cases(tmp_path, output, selectors, expected) == 0
    prior = (output / receipt_name).read_bytes()
    for path in output.iterdir():
        if path.name not in (receipt_name, other.name):
            path.unlink()
    executed = (tmp_path / "executed.txt").read_bytes()
    started = []

    def unexpected_child(*args, **kwargs):
        started.append(args)
        raise AssertionError("an existing receipt must prevent even collection")

    monkeypatch.setattr(isolation.subprocess, "Popen", unexpected_child)
    assert isolation.run_cases(tmp_path, output, selectors, expected) == 1
    assert started == []
    assert (output / receipt_name).read_bytes() == prior
    assert (tmp_path / "executed.txt").read_bytes() == executed
    assert other.read_bytes() == b"unrelated original artifact\r\n"


@pytest.mark.parametrize("mismatch", ["missing", "extra", "order", "duplicate"])
def test_collection_mismatch_stops_before_any_case(tmp_path, mismatch):
    selectors, expected = fixture_case(tmp_path, "")
    expected = {
        "missing": expected[:1],
        "extra": (*expected, "test_process.py::test_absent"),
        "order": expected[::-1],
        "duplicate": (*expected, expected[-1]),
    }[mismatch]
    output = tmp_path / "receipts"
    assert isolation.run_cases(tmp_path, output, selectors, expected) == 1
    assert not (tmp_path / "executed.txt").exists()
    report = json.loads((output / "native-pytest-isolation.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert report["cases"] == []
    assert "exactly match" in report["error"]


def test_first_failure_is_preserved_without_later_case_or_retry(tmp_path):
    selectors, expected = fixture_case(tmp_path, "    assert part != 'first', 'retained failure'\n")
    output = tmp_path / "receipts"
    assert isolation.run_cases(tmp_path, output, selectors, expected) == 1
    executed = (tmp_path / "executed.txt").read_text(encoding="utf-8").splitlines()
    assert len(executed) == 1 and executed[0].startswith("first ")
    report = json.loads((output / "native-pytest-isolation.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert len(report["cases"]) == 1
    assert report["cases"][0]["exit_code"] == 1
    assert "retained failure" in (output / report["cases"][0]["junit"]).read_text(encoding="utf-8")


def test_skipped_case_cannot_qualify_the_native_gate(tmp_path):
    selectors, expected = fixture_case(tmp_path, "    pytest.skip('no actual native case ran')\n")
    output = tmp_path / "receipts"
    assert isolation.run_cases(tmp_path, output, selectors, expected) == 1
    report = json.loads((output / "native-pytest-isolation.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert len(report["cases"]) == 1
    assert report["cases"][0]["exit_code"] == 0
    assert report["cases"][0]["one_passed_case"] is False


def test_actual_native_collection_matches_all_twelve_expected_cases(tmp_path):
    output = tmp_path / "collected.json"
    process = subprocess.run(
        [sys.executable, isolation.__file__, "--collect-json", str(output), *isolation.SELECTORS],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
    )
    assert process.returncode == 0
    collection = json.loads(output.read_text(encoding="utf-8"))
    assert collection["nodeids"] == list(isolation.EXPECTED_NODEIDS)
    assert len(collection["nodeids"]) == 12


def test_runtime_diagnostics_preserve_missing_file_and_do_not_repair(tmp_path, monkeypatch):
    tcl = tmp_path / "tcl8.6"
    tk = tmp_path / "tk8.6"
    tcl.mkdir()
    tk.mkdir()
    (tcl / "init.tcl").write_bytes(b"tcl original\r\n")
    (tk / "tk.tcl").write_bytes(b"tk original\r\n")
    monkeypatch.setenv("TCL_LIBRARY", str(tcl))
    monkeypatch.setenv("TK_LIBRARY", str(tk))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.tcl")}
    result = isolation.runtime_files()
    assert result["TK_LIBRARY"]["files"]["icons.tcl"] == {"exists": False}
    assert result["TK_LIBRARY"]["files"]["tk.tcl"]["bytes"] == len(b"tk original\r\n")
    assert {p: p.read_bytes() for p in tmp_path.rglob("*.tcl")} == before
