"""Qualify actual owned Windows desktop loops in isolated native test processes.

Each requested case must execute exactly one test without a skip. Test success
alone is insufficient: the original JUnit, process exit and immutable checkout
identity must agree. Every stdout, stderr and partial case directory is retained.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

CASES = (
    "test_native_owned_desktop_loop_moves_and_casts_from_pixels",
    "test_native_owned_desktop_loop_zero_action_stop",
    "test_native_owned_desktop_loop_focus_loss_stops",
    "test_native_owned_desktop_loop_resize_stops",
    "test_native_owned_desktop_loop_slow_capture_stops",
    "test_native_owned_desktop_loop_stop_during_capture",
)
CASE_TIMEOUT_SECONDS = 120


def source_identity(root: Path) -> dict[str, Any]:
    def git(*arguments: str) -> str:
        return subprocess.check_output(["git", *arguments], cwd=root, text=True).strip()

    names = git("ls-files", "src", "scripts", "tests", ".github/workflows").splitlines()
    names.extend(("pyproject.toml", "requirements-dev.txt", "requirements-runtime.txt"))
    return {
        "commit": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "tracked_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "untracked_code": git(
            "ls-files",
            "--others",
            "--exclude-standard",
            "src",
            "scripts",
            "tests",
            ".github/workflows",
        ).splitlines(),
        "files_sha256": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in sorted(set(names))
        },
    }


def _write(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_case(root: Path, output: Path, name: str) -> dict[str, Any]:
    directory = output / name
    directory.mkdir()
    junit = directory / "junit.xml"
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        f"tests/test_owned_desktop_loop_windows.py::{name}",
        f"--junitxml={junit}",
    ]
    environment = dict(
        os.environ,
        MAPLE_OWNED_DESKTOP_EVIDENCE_DIR=str(directory / "evidence"),
        MAPLE_OWNED_DESKTOP_LOOP_WINDOWS="1",
    )
    receipt: dict[str, Any] = {
        "name": name,
        "command": command,
        "passed": False,
        "timeout_seconds": CASE_TIMEOUT_SECONDS,
        "driver_pid": None,
        "returncode": None,
        "timed_out": False,
        "forced_termination": False,
        "unknown_descendants": True,
    }
    started = time.monotonic_ns()
    with (
        (directory / "stdout.log").open("xb") as stdout,
        (directory / "stderr.log").open("xb") as stderr,
    ):
        process = subprocess.Popen(command, cwd=root, env=environment, stdout=stdout, stderr=stderr)
        receipt["driver_pid"] = process.pid
        try:
            receipt["returncode"] = process.wait(timeout=CASE_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            receipt["timed_out"] = True
            receipt["forced_termination"] = True
            # Cleanup targets only this retained Popen handle. It is never
            # counted as normal termination or proof about descendants.
            process.kill()
            try:
                receipt["returncode"] = process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                receipt["cleanup_wait_timed_out"] = True
    receipt["elapsed_seconds"] = (time.monotonic_ns() - started) / 1_000_000_000
    if junit.is_file():
        receipt["junit_sha256"] = hashlib.sha256(junit.read_bytes()).hexdigest()
        try:
            document = ET.parse(junit)
            tests = document.findall(".//testcase")
            failures = document.findall(".//failure")
            errors = document.findall(".//error")
            skipped = document.findall(".//skipped")
            receipt["junit"] = {
                "testcases": len(tests),
                "failures": len(failures),
                "errors": len(errors),
                "skipped": len(skipped),
                "names": [test.attrib.get("name") for test in tests],
            }
            receipt["passed"] = (
                receipt["returncode"] == 0
                and not receipt["timed_out"]
                and len(tests) == 1
                and tests[0].attrib.get("name") == name
                and not failures
                and not errors
                and not skipped
            )
        except (ET.ParseError, OSError) as exc:
            receipt["junit_error"] = type(exc).__name__
    _write(directory / "driver.json", receipt)
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("qualification requires an actual Windows desktop")
    root = Path(__file__).resolve().parents[1]
    output = args.output.absolute()
    output.mkdir(parents=True)
    report: dict[str, Any] = {
        "scope": "actual_windows_project_owned_desktop_visual_loop",
        "passed": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "source_before": source_identity(root),
        "cases": [],
    }
    destination = output / "native-owned-desktop-loop-report.json"
    _write(destination, report)
    try:
        if report["source_before"]["tracked_dirty"] or report["source_before"]["untracked_code"]:
            raise ValueError("native qualification requires a frozen clean checkout")
        for name in CASES:
            report["cases"].append(run_case(root, output, name))
            _write(destination, report)
        report["passed"] = all(case["passed"] for case in report["cases"])
    except Exception as exc:
        report["error_type"] = type(exc).__name__
        report["error"] = str(exc)
        report["passed"] = False
    finally:
        report["source_after"] = source_identity(root)
        if report["source_before"] != report["source_after"]:
            report["passed"] = False
            report["source_changed"] = True
        _write(destination, report)
    print(json.dumps({"passed": report["passed"], "report": str(destination)}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
