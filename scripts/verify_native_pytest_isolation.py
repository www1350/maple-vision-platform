"""Collect the complete native case set, then run each node once in a fresh Python."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

NATIVE_FILE = "tests/test_owned_window_windows.py"
# Keep the original seven-function order and pytest's actual parameter order.
FUNCTION_CASES = (
    ("test_native_external_window_capture_focus_and_resume", (None,)),
    ("test_native_external_window_pixels_feed_player_visible_observation", (None,)),
    (
        "test_native_continuous_readonly_observation_capture_and_focus_stop",
        ("frame_limit-fixture", "frame_limit-onnx", "focus_lost-fixture", "focus_lost-onnx"),
    ),
    (
        "test_native_workbench_readonly_observation_lifecycle",
        ("frame_limit", "manual_stop", "focus_lost"),
    ),
    (
        "test_native_preview_distinguishes_same_title_windows_and_preserves_confirmation",
        (None,),
    ),
    ("test_windows_first_use_replay", (None,)),
    ("test_player_can_export_their_own_trial", (None,)),
)
SELECTORS = tuple(f"{NATIVE_FILE}::{name}" for name, _ in FUNCTION_CASES)
EXPECTED_NODEIDS = tuple(
    f"{NATIVE_FILE}::{name}" + (f"[{case}]" if case is not None else "")
    for name, cases in FUNCTION_CASES
    for case in cases
)


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def runtime_files() -> dict:
    """Diagnostic reads only: do not repair or replace a staged Tcl/Tk resource."""
    result = {}
    for variable, names in (
        ("TCL_LIBRARY", ("init.tcl",)),
        ("TK_LIBRARY", ("tk.tcl", "icons.tcl")),
    ):
        directory = os.environ.get(variable)
        files = {}
        if directory:
            for name in names:
                try:
                    data = (Path(directory) / name).read_bytes()
                except FileNotFoundError:
                    files[name] = {"exists": False}
                except OSError as exc:
                    files[name] = {"read_error": type(exc).__name__, "errno": exc.errno}
                else:
                    files[name] = {
                        "exists": True,
                        "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
        result[variable] = {"directory": directory, "files": files}
    return result


def collect_json(path: Path, selectors: list[str]) -> int:
    import pytest

    class CollectedNodes:
        nodeids: list[str] = []

        def pytest_collection_finish(self, session):
            self.nodeids = [item.nodeid for item in session.items]

    collector = CollectedNodes()
    exit_code = int(pytest.main(["--collect-only", "-q", *selectors], plugins=[collector]))
    write_json(path, {"pid": os.getpid(), "exit_code": exit_code, "nodeids": collector.nodeids})
    return exit_code


def one_passed_case(path: Path) -> bool:
    try:
        document = ET.parse(path)
    except (OSError, ET.ParseError):
        return False
    cases = list(document.iter("testcase"))
    return len(cases) == 1 and all(
        cases[0].find(tag) is None for tag in ("failure", "error", "skipped")
    )


def run_cases(
    root: Path,
    output: Path,
    selectors: tuple[str, ...] = SELECTORS,
    expected: tuple[str, ...] = EXPECTED_NODEIDS,
) -> int:
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / "native-pytest-isolation.json"
    collection_path = output / "native-pytest-collection.json"
    if any(path.exists() or path.is_symlink() for path in (report_path, collection_path)):
        print("Refusing existing native pytest isolation receipts.", file=sys.stderr, flush=True)
        return 1
    report = {
        "schema_version": 1,
        "scope": "native_pytest_process_isolation",
        "passed": False,
        "expected_nodeids": list(expected),
        "runtime_before": runtime_files(),
        "runtime_after": None,
        "collection": {},
        "cases": [],
    }

    def run(command: list[str], receipt: dict) -> int:
        receipt.update(command=command, state="starting")
        write_json(report_path, report)
        print("Native pytest process: " + json.dumps(command), flush=True)
        # Inherit the original stdout/stderr into the CI log. Never retry or kill.
        with subprocess.Popen(command, cwd=root) as process:
            receipt.update(pid=process.pid, state="running")
            write_json(report_path, report)
            exit_code = process.wait()
        receipt.update(exit_code=exit_code, state="exited")
        write_json(report_path, report)
        return exit_code

    try:
        exit_code = run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--collect-json",
                str(collection_path),
                *selectors,
            ],
            report["collection"],
        )
        if exit_code:
            return exit_code if 0 < exit_code < 256 else 1
        collected = json.loads(collection_path.read_text(encoding="utf-8"))
        report["collection"]["result"] = collected
        if (
            collected.get("exit_code") != 0
            or collected.get("nodeids") != list(expected)
            or len(set(expected)) != len(expected)
            or not expected
        ):
            report["error"] = "collected node IDs do not exactly match the expected ordered set"
            return 1
        for index, nodeid in enumerate(expected, 1):
            case_name = nodeid.rsplit("::", 1)[-1].replace("[", "-").replace("]", "")
            junit = output / f"pytest-{case_name}.xml"
            # A prior receipt must never stand in for this process's result.
            if junit.exists():
                report["error"] = f"refusing an existing case JUnit: {junit.name}"
                return 1
            receipt = {"index": index, "nodeid": nodeid, "junit": junit.name}
            report["cases"].append(receipt)
            exit_code = run(
                [sys.executable, "-m", "pytest", "-q", nodeid, f"--junitxml={junit}"],
                receipt,
            )
            receipt["one_passed_case"] = one_passed_case(junit)
            if exit_code:
                return exit_code if 0 < exit_code < 256 else 1
            if not receipt["one_passed_case"]:
                report["error"] = "case process did not preserve exactly one passing JUnit case"
                return 1
        report["passed"] = True
        return 0
    except (OSError, ValueError) as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        report["runtime_after"] = runtime_files()
        write_json(report_path, report)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect-json", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("selectors", nargs="*", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect_json is not None:
        return collect_json(args.collect_json, args.selectors)
    if args.selectors:
        parser.error("the native case set is fixed")
    root = Path(__file__).resolve().parents[1]
    return run_cases(root, root / "artifacts")


if __name__ == "__main__":
    raise SystemExit(main())
