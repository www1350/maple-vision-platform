"""Authored failure paths with real cleanup receipts and SQLite evidence capture.

These checks exercise the engineering driver's exit boundary; they do not install
an application, start a native window, or establish Windows qualification.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import verify_installed_profile_activation as driver


class AuthoredNative:
    def __init__(self, cleanup_error=None, screenshot_error=None):
        self.cleanup_calls = 0
        self.cleanup_error = cleanup_error
        self.screenshot_error = screenshot_error
        self.screenshots = []
        self.ui_thread = threading.get_ident()
        self.root = object()
        self.window = object()
        self.dialog_evidence = []
        self.controller = SimpleNamespace(
            closed=False,
            busy=False,
            status={"scope": "authored_exit_boundary", "runtime": {"state": "stopped"}},
            error_detail="original authored UI detail",
            tasks=SimpleNamespace(closed=False, _pool=SimpleNamespace(_threads=[])),
        )
        self.service = SimpleNamespace(_closed=False, runtime=SimpleNamespace(child=None))

    def cleanup_after_failure(self):
        self.cleanup_calls += 1
        if self.cleanup_error is not None:
            raise self.cleanup_error
        self.controller.closed = self.controller.tasks.closed = self.service._closed = True
        self.root = self.window = None

    def screenshot(self, name):
        self.screenshots.append(name)
        if self.screenshot_error is not None:
            raise self.screenshot_error


@pytest.fixture
def evidence_case(tmp_path):
    root = tmp_path / "authored-manager"
    output = tmp_path / "outside-artifacts"
    root.mkdir()
    output.mkdir()
    release = "a" * 32
    original_event = b'{ "scope": "authored", "event": "installation_failed" }\n'
    with closing(sqlite3.connect(root / "manager.sqlite")) as database:
        database.execute("CREATE TABLE entries(kind TEXT, id TEXT)")
        database.execute("INSERT INTO entries VALUES ('releases', ?)", (release,))
        database.commit()
    with closing(sqlite3.connect(root / "manager-runtime.sqlite")) as database:
        database.execute("CREATE TABLE events(revision INTEGER, raw BLOB, sha256 TEXT)")
        database.execute(
            "INSERT INTO events VALUES (1, ?, ?)",
            (original_event, hashlib.sha256(original_event).hexdigest()),
        )
        database.commit()
    required_receipt = f"releases/{release}/receipt.json"
    log = "runtime/operations/authored-install/install.log"
    originals = {
        required_receipt: b'{ "scope": "authored-release-receipt" }\n',
        f"releases/{release}/bundle/manifest.json": b'{ "scope": "authored-manifest" }\n',
        log: b"authored original installation failure, not an accepted release\n",
    }
    for name, raw in originals.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return SimpleNamespace(
        root=root,
        output=output,
        originals=originals,
        event=original_event,
        required_receipt=required_receipt,
        log=log,
    )


def retained_records(case, report):
    summary = report["manager_evidence"]
    raw = (case.output / summary["index_path"]).read_bytes()
    assert len(raw) == summary["index_bytes"]
    assert hashlib.sha256(raw).hexdigest() == summary["index_sha256"]
    index = json.loads(raw)
    rows = {row["source_path"]: row for row in index["files"]}
    for name, row in rows.items():
        saved = (case.output / row["artifact_path"]).read_bytes()
        assert len(saved) == row["bytes"]
        assert hashlib.sha256(saved).hexdigest() == row["sha256"]
        if name in case.originals:
            assert saved == case.originals[name]
    with closing(
        sqlite3.connect(case.output / rows["manager-runtime.sqlite"]["artifact_path"])
    ) as database:
        assert database.execute("SELECT raw FROM events ORDER BY revision").fetchall() == [
            (case.event,)
        ]
    return index, rows


def test_success_cleans_once_and_retains_original_records_after_source_is_gone(evidence_case):
    case, native, report = evidence_case, AuthoredNative(), {"passed": True}
    result = driver.finalize_native(native, case.root, case.output, report, None)
    assert result is None and report["passed"] is True and native.cleanup_calls == 1
    cleanup = json.loads((case.output / "native-cleanup.json").read_bytes())
    assert cleanup == report["cleanup"]
    assert cleanup["completed"] is True
    assert cleanup["facts"]["controller_closed"] is True
    assert cleanup["facts"]["service_closed"] is True
    assert cleanup["facts"]["root_released"] is True
    shutil.rmtree(case.root)
    index, rows = retained_records(case, report)
    assert index["complete"] is True and index["capture_state"] == "completed"
    assert case.log in rows and case.required_receipt in rows


def test_cleanup_failure_cannot_turn_pending_success_into_pass(evidence_case):
    case, report = evidence_case, {"passed": True}
    error = RuntimeError("authored cleanup refused")
    native = AuthoredNative(cleanup_error=error)
    result = driver.finalize_native(native, case.root, case.output, report, None)
    assert result is error and report["passed"] is False and native.cleanup_calls == 1
    cleanup = json.loads((case.output / "native-cleanup.json").read_bytes())
    assert cleanup["completed"] is False
    assert cleanup["error"]["detail"] == "authored cleanup refused"
    assert cleanup["facts"]["controller_closed"] is False
    assert report["cleanup_error"]["type"] == "RuntimeError"
    index, _ = retained_records(case, report)
    assert index["complete"] is True
    assert index["capture_state"] == "after_failure_cleanup_attempt"


def test_existing_cleanup_receipt_is_not_overwritten_or_used_to_retry_cleanup(evidence_case):
    case, native, report = evidence_case, AuthoredNative(), {"passed": True}
    receipt = case.output / "native-cleanup.json"
    original = b"independent existing cleanup receipt must remain unchanged\n"
    receipt.write_bytes(original)
    result = driver.finalize_native(native, case.root, case.output, report, None)
    assert isinstance(result, FileExistsError)
    assert report["passed"] is False and native.cleanup_calls == 1
    assert receipt.read_bytes() == original
    assert report["cleanup_error"]["type"] == "FileExistsError"
    index, _ = retained_records(case, report)
    assert index["complete"] is True


def test_operation_failure_survives_cleanup_receipt_and_capture_failures(
    evidence_case, monkeypatch
):
    case, report = evidence_case, {"passed": True}
    operation = ValueError("authored first installation failure")
    cleanup = RuntimeError("authored secondary cleanup failure")
    native = AuthoredNative(
        cleanup_error=cleanup, screenshot_error=OSError("authored screenshot failure")
    )
    original_open = Path.open

    def fail_selected_reads(path, *args, **kwargs):
        if path == case.output / "native-cleanup.json":
            raise PermissionError("authored cleanup receipt write failure")
        if path == case.root / case.log:
            raise OSError("authored installation log read failure")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_selected_reads)
    result = driver.finalize_native(native, case.root, case.output, report, operation)
    assert result is operation and report["passed"] is False and native.cleanup_calls == 1
    assert report["operation_error"]["type"] == "ValueError"
    assert report["operation_error"]["detail"] == "authored first installation failure"
    assert report["failure_state"]["error"] == "ValueError: authored first installation failure"
    assert report["failure_state"]["artifact_errors"] == [
        {"operation": "failure_screenshot", "error": "authored screenshot failure"}
    ]
    assert report["cleanup_error"]["detail"] == "authored secondary cleanup failure"
    assert "authored cleanup receipt write failure" in report["cleanup_error"]["traceback"]
    assert report["evidence_error"]["type"] == "AssertionError"
    shutil.rmtree(case.root)
    index, rows = retained_records(case, report)
    assert index["complete"] is False and case.required_receipt in rows
    assert case.log not in rows
    assert index["artifact_errors"] == [
        {
            "source_path": case.log,
            "operation": "original_bytes",
            "error_type": "OSError",
            "error": "authored installation log read failure",
        }
    ]


def test_missing_registered_receipt_makes_otherwise_successful_capture_fail(evidence_case):
    case, native, report = evidence_case, AuthoredNative(), {"passed": True}
    (case.root / case.required_receipt).unlink()
    result = driver.finalize_native(native, case.root, case.output, report, None)
    assert isinstance(result, AssertionError)
    assert "complete manager evidence capture failed" in str(result)
    assert native.cleanup_calls == 1 and report["passed"] is False
    assert report["cleanup"]["completed"] is True
    index, rows = retained_records(case, report)
    assert case.log in rows and index["complete"] is False
    assert {
        "source_path": case.required_receipt,
        "required": True,
        "reason": "not_found",
    } in index["missing_paths"]


def test_capture_directory_failure_retains_first_error_and_cleanup_receipt(evidence_case):
    case, native, report = evidence_case, AuthoredNative(), {"passed": True}
    operation = RuntimeError("authored primary operation failure")
    obstruction = case.output / "manager-evidence"
    original = b"unrelated existing artifact\n"
    obstruction.write_bytes(original)
    result = driver.finalize_native(native, case.root, case.output, report, operation)
    assert result is operation and report["passed"] is False and native.cleanup_calls == 1
    assert obstruction.read_bytes() == original
    assert report["evidence_error"]["type"] in {"FileExistsError", "NotADirectoryError"}
    assert json.loads((case.output / "native-cleanup.json").read_bytes())["completed"] is True


def test_failed_constructor_without_native_object_still_retains_manager_evidence(evidence_case):
    case, report = evidence_case, {"passed": True}
    operation = RuntimeError("authored manager constructor failed after writing records")
    result = driver.finalize_native(None, case.root, case.output, report, operation)
    assert result is operation and report["passed"] is False
    assert not (case.output / "native-cleanup.json").exists()
    index, rows = retained_records(case, report)
    assert index["complete"] is True and case.log in rows
    assert index["capture_state"] == "after_failure_cleanup_attempt"
