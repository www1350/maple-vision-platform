"""Authored execution-boundary tests; no private archive or runtime work is used."""

from __future__ import annotations

import importlib.util
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_saved_text_geometry import PRIVATE_SENTINEL, authored, encoded, pack, sha

REPOSITORY = Path(__file__).resolve().parents[1]
RUNNER_PATH = REPOSITORY / "scripts/audit_saved_actor_text_geometry.py"
SPEC = importlib.util.spec_from_file_location("authored_saved_geometry_runner", RUNNER_PATH)
assert SPEC is not None and SPEC.loader is not None
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


@dataclass(frozen=True)
class AuditCase:
    source_root: Path
    archive_path: Path
    freeze_path: Path
    output_dir: Path
    run_claim_path: Path

    def run(self, **changes):
        arguments = {
            "source_root": self.source_root,
            "archive_path": self.archive_path,
            "freeze_path": self.freeze_path,
            "output_dir": self.output_dir,
        }
        arguments.update(changes)
        return runner.run_saved_audit(**arguments)


def rebind(case: AuditCase) -> dict:
    """Freeze an authored fixture after a deliberate synthetic source change."""
    sources = {name: sha((case.source_root / name).read_bytes()) for name in runner.FROZEN_FILES}
    freeze = {
        "schema_version": 1,
        "kind": "saved_actor_text_geometry_implementation_freeze",
        "independent_review_completed": True,
        "authored_tests_passed": True,
        "remotely_published": True,
        "implementation_commit": "a" * 40,
        "implementation_tree": "b" * 40,
        "protocol_local_registration_commit": "c" * 40,
        "protocol_remote_commit": "d" * 40,
        "protocol_tree": "e" * 40,
        "source_files_sha256": sources,
        "protocol_sha256": sources[runner.PROTOCOL],
        "parent_protocol_sha256": sources[runner.PARENT_PROTOCOL],
        "output_directory": str(case.output_dir),
        "run_claim_path": str(case.run_claim_path),
    }
    case.freeze_path.write_bytes(encoded(freeze))
    return freeze


@pytest.fixture
def audit_case(tmp_path):
    case = AuditCase(
        source_root=tmp_path / "authored-source",
        archive_path=tmp_path / "authored-records.zip",
        freeze_path=tmp_path / "authored-freeze.json",
        output_dir=tmp_path / "authored-result",
        run_claim_path=tmp_path / "authored-run-claim.json",
    )
    for name in runner.FROZEN_FILES:
        destination = case.source_root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((REPOSITORY / name).read_bytes())
    fixture = authored()
    case.archive_path.write_bytes(pack(fixture))
    (case.source_root / runner.PROTOCOL).write_bytes(encoded(fixture["scope"]))
    (case.source_root / runner.PARENT_PROTOCOL).write_bytes(fixture["parent"])
    rebind(case)
    return case


def install_reader(case: AuditCase, source: str) -> None:
    (case.source_root / runner.READER).write_text(source, encoding="utf-8")
    rebind(case)


def read_json(path: Path):
    return json.loads(path.read_bytes())


def snapshots(paths):
    return {
        path: (
            path.read_bytes(),
            path.stat().st_ino,
            path.stat().st_size,
            path.stat().st_mtime_ns,
        )
        for path in paths
    }


def test_capture_identity_uses_stable_windows_fields_without_weakening_posix_ctime():
    before = SimpleNamespace(
        st_dev=1,
        st_ino=2,
        st_size=3,
        st_mtime_ns=4,
        st_ctime_ns=5,
    )
    read_touched_ctime = SimpleNamespace(
        st_dev=1,
        st_ino=2,
        st_size=3,
        st_mtime_ns=4,
        st_ctime_ns=6,
    )
    assert runner._identity(before, platform="nt") == runner._identity(
        read_touched_ctime, platform="nt"
    )
    assert runner._identity(before, platform="posix") != runner._identity(
        read_touched_ctime, platform="posix"
    )


def assert_failed_receipt(case: AuditCase, *, reason: str, stage: str, blocked: int) -> dict:
    receipt = read_json(case.output_dir / "failure-receipt.json")
    assert receipt["status"] == "failed_and_stopped"
    assert receipt["failure_reason"] == reason
    assert receipt["failure_stage"] == stage
    assert receipt["runtime_guard_blocked_operations"] == blocked
    assert receipt["actual_saved_data_audit_runs"] == 1
    assert receipt["automatic_retry_authorized"] is False
    assert receipt["private_exception_text_exported"] is False
    assert not (case.output_dir / "execution-receipt.json").exists()
    assert not (case.output_dir / "private-diagnostic.json").exists()
    assert not (case.output_dir / "public-summary.json").exists()
    return receipt


def test_success_binds_published_bytes_without_modifying_any_original(audit_case):
    case = audit_case
    originals = snapshots(
        [case.archive_path, case.freeze_path]
        + [case.source_root / name for name in runner.FROZEN_FILES]
    )
    result = case.run()
    assert result == read_json(case.output_dir / "execution-receipt.json")
    assert result["status"] == "completed"
    assert result["reader_status"] == "completed"
    assert result["actual_saved_data_audit_runs"] == 1
    assert result["runtime_guard_blocked_operations"] == 0
    assert result["input_bytes_and_identity_unchanged_before_after"] is True
    assert result["frozen_source_bytes_and_identity_unchanged_before_after"] is True
    assert result["diagnostic_calls"] and set(result["diagnostic_calls"].values()) == {0}
    assert result["archive_sha256"] == sha(case.archive_path.read_bytes())
    assert result["archive_bytes"] == case.archive_path.stat().st_size
    assert result["implementation_freeze_sha256"] == sha(case.freeze_path.read_bytes())
    assert read_json(case.output_dir / "run-started.json")["status"] == "started"
    assert (case.output_dir / "implementation-freeze.json").read_bytes() == (
        case.freeze_path.read_bytes()
    )
    assert set(result["outputs"]) == {"private-diagnostic.json", "public-summary.json"}
    for name, binding in result["outputs"].items():
        output = (case.output_dir / name).read_bytes()
        assert binding == {"sha256": sha(output), "bytes": len(output)}
    public_raw = (case.output_dir / "public-summary.json").read_bytes()
    public = json.loads(public_raw)
    assert public["channels"]["primary"]["crop_records"] == 1
    assert public["channels"]["oracle"]["crop_records"] == 2
    assert public["reference"]["exact_text_nonnull"] == 0
    assert public["pixel_evidence"]["status"] == "unavailable_in_archive"
    assert public["ready_for_user_acceptance"] is False
    assert PRIVATE_SENTINEL.encode() not in public_raw
    assert PRIVATE_SENTINEL.encode() not in encoded(result)
    assert PRIVATE_SENTINEL.encode() in (case.output_dir / "private-diagnostic.json").read_bytes()
    assert snapshots(originals) == originals
    assert case.run_claim_path.is_file()


def test_repeat_cannot_replace_existing_output_or_claim(audit_case):
    case = audit_case
    case.run()
    written = snapshots([case.run_claim_path, *case.output_dir.iterdir()])
    with pytest.raises(ValueError, match="output directory already exists"):
        case.run()
    assert snapshots(written) == written


def test_different_output_directory_is_rejected_before_start(audit_case):
    alternative = audit_case.output_dir.with_name("different-authored-result")
    with pytest.raises(ValueError):
        audit_case.run(output_dir=alternative)
    assert not alternative.exists()
    assert not audit_case.output_dir.exists()
    assert not audit_case.run_claim_path.exists()


@pytest.mark.parametrize("claim", [None, "relative-claim.json", "same_output", "within_output"])
def test_durable_claim_must_be_absolute_and_outside_the_output(audit_case, claim):
    freeze = read_json(audit_case.freeze_path)
    if claim == "same_output":
        claim = str(audit_case.output_dir)
    elif claim == "within_output":
        claim = str(audit_case.output_dir / "claim.json")
    freeze["run_claim_path"] = claim
    audit_case.freeze_path.write_bytes(encoded(freeze))
    with pytest.raises(ValueError, match="durable run claim"):
        audit_case.run()
    assert not audit_case.output_dir.exists()
    assert not audit_case.run_claim_path.exists()


@pytest.mark.parametrize("failure", [False, True], ids=["completed", "failed"])
def test_durable_claim_blocks_retry_after_output_directory_is_removed(audit_case, failure):
    case = audit_case
    if failure:
        install_reader(
            case,
            "def audit_saved_actor_text_archive(*args):\n"
            "    raise ValueError('authored validation failure')\n",
        )
        with pytest.raises(runner.AuditRunFailure):
            case.run()
    else:
        case.run()
    claim = snapshots([case.run_claim_path])
    shutil.rmtree(case.output_dir)
    with pytest.raises(FileExistsError):
        case.run()
    assert snapshots(claim) == claim
    assert not case.output_dir.exists()


def test_failure_receipt_never_copies_private_exception_text(audit_case):
    case = audit_case
    install_reader(
        case,
        f"def audit_saved_actor_text_archive(*args):\n    raise ValueError({PRIVATE_SENTINEL!r})\n",
    )
    with pytest.raises(runner.AuditRunFailure) as caught:
        case.run()
    assert PRIVATE_SENTINEL not in str(caught.value)
    assert_failed_receipt(
        case,
        reason="saved_input_or_execution_validation_failed",
        stage="reader_validation",
        blocked=0,
    )
    for output in [case.run_claim_path, *case.output_dir.iterdir()]:
        assert PRIVATE_SENTINEL.encode() not in output.read_bytes()


@pytest.mark.parametrize("name", runner.FROZEN_FILES)
def test_any_frozen_source_drift_is_rejected_before_start(audit_case, name):
    path = audit_case.source_root / name
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="source differs"):
        audit_case.run()
    assert not audit_case.output_dir.exists()
    assert not audit_case.run_claim_path.exists()


def test_rebound_runner_source_must_still_equal_the_executed_runner(audit_case):
    path = audit_case.source_root / runner.RUNNER
    path.write_bytes(path.read_bytes() + b"\n# Authored different runner bytes.\n")
    rebind(audit_case)
    with pytest.raises(ValueError, match="executed runner differs"):
        audit_case.run()
    assert not audit_case.output_dir.exists()
    assert not audit_case.run_claim_path.exists()


def test_archive_drift_is_rejected_before_start(audit_case):
    audit_case.archive_path.write_bytes(audit_case.archive_path.read_bytes() + b"authored drift")
    with pytest.raises(ValueError, match="archive differs"):
        audit_case.run()
    assert not audit_case.output_dir.exists()
    assert not audit_case.run_claim_path.exists()


@pytest.mark.parametrize(
    "key",
    ["independent_review_completed", "authored_tests_passed", "remotely_published"],
)
@pytest.mark.parametrize("value", [False, 1, "true"])
def test_each_freeze_gate_requires_literal_true(audit_case, key, value):
    freeze = read_json(audit_case.freeze_path)
    freeze[key] = value
    audit_case.freeze_path.write_bytes(encoded(freeze))
    with pytest.raises(ValueError, match="gate is incomplete"):
        audit_case.run()
    assert not audit_case.output_dir.exists()
    assert not audit_case.run_claim_path.exists()


@pytest.mark.parametrize("target", ["archive", "freeze", "reader", "root", "output_parent"])
def test_symlink_input_or_output_parent_is_rejected_before_start(audit_case, target, tmp_path):
    case = audit_case
    arguments = {}
    if target == "output_parent":
        actual = tmp_path / "actual-parent"
        actual.mkdir()
        link = tmp_path / "linked-parent"
        arguments["output_dir"] = link / "authored-result"
        freeze = read_json(case.freeze_path)
        freeze["output_directory"] = str(arguments["output_dir"])
        case.freeze_path.write_bytes(encoded(freeze))
    else:
        link = {
            "archive": case.archive_path,
            "freeze": case.freeze_path,
            "reader": case.source_root / runner.READER,
            "root": case.source_root,
        }[target]
        actual = link.with_name(link.name + "-actual")
        link.rename(actual)
    try:
        link.symlink_to(actual, target_is_directory=actual.is_dir())
    except OSError as exc:
        pytest.skip(f"OS did not allow creating the authored symlink: {exc}")
    with pytest.raises(ValueError, match="symlink"):
        case.run(**arguments)
    assert not case.output_dir.exists()
    assert not case.run_claim_path.exists()
    if target == "output_parent":
        assert not (actual / "authored-result").exists()


@pytest.mark.parametrize("marker", ["junction", "reparse_attributes"])
@pytest.mark.parametrize("target", ["source_ancestor", "output_parent", "claim_parent"])
def test_windows_link_markers_are_rejected_before_output_or_claim_creation(
    audit_case, monkeypatch, tmp_path, marker, target
):
    case = audit_case
    output = case.output_dir
    claim = case.run_claim_path
    if target == "source_ancestor":
        marked = case.source_root / "src"
    else:
        marked = tmp_path / f"separate-{target}"
        marked.mkdir()
        freeze = read_json(case.freeze_path)
        if target == "output_parent":
            output = marked / "authored-result"
            freeze["output_directory"] = str(output)
        else:
            claim = marked / "authored-run-claim.json"
            freeze["run_claim_path"] = str(claim)
        case.freeze_path.write_bytes(encoded(freeze))

    observed = []
    original_is_junction = Path.is_junction
    original_lstat = Path.lstat

    def marked_is_junction(path):
        if path == marked:
            if marker == "junction":
                observed.append(path)
                return True
            return False
        return original_is_junction(path)

    def marked_lstat(path, *args, **kwargs):
        state = original_lstat(path, *args, **kwargs)
        if path == marked and marker == "reparse_attributes":
            observed.append(path)
            # Reparse bit plus an unrelated Windows archive bit: equality is insufficient.
            return SimpleNamespace(st_mode=state.st_mode, st_file_attributes=0x400 | 0x20)
        return state

    monkeypatch.setattr(Path, "is_junction", marked_is_junction)
    monkeypatch.setattr(Path, "lstat", marked_lstat)
    with pytest.raises(ValueError, match="junction|reparse"):
        case.run(output_dir=output)
    assert observed
    assert not output.exists()
    assert not claim.exists()
    assert not case.output_dir.exists()
    assert not case.run_claim_path.exists()


@pytest.mark.parametrize(
    "operation",
    [
        "import subprocess",
        "import socket",
        "import torch",
        "import onnxruntime",
        "import maple_vision.selector",
        "import sys; sys.audit('subprocess.Popen', None, None, None, None)",
        "import sys; sys.audit('socket.connect', None, None)",
        "import sys; sys.audit('os.system', b'authored-audit-event-only')",
        "import sys; sys.audit('ctypes.dlopen', 'authored-audit-event-only')",
    ],
)
def test_runtime_blocks_forbidden_imports_and_events_without_executing_them(audit_case, operation):
    install_reader(
        audit_case,
        "def audit_saved_actor_text_archive(*args):\n"
        f"    {operation}\n"
        "    raise AssertionError('forbidden operation was not blocked')\n",
    )
    with pytest.raises(runner.AuditRunFailure):
        audit_case.run()
    assert_failed_receipt(
        audit_case,
        reason="passive_operation_blocked",
        stage="reader_validation",
        blocked=1,
    )


@pytest.mark.parametrize(
    "operation",
    ["import torch", "import sys; sys.audit('socket.connect', None, None)"],
)
def test_reader_cannot_hide_a_caught_runtime_block_and_publish_success(audit_case, operation):
    install_reader(
        audit_case,
        "def audit_saved_actor_text_archive(*args):\n"
        "    try:\n"
        f"        {operation}\n"
        "    except Exception:\n"
        "        pass\n"
        "    return {'private_diagnostic': {}, 'public_summary': "
        "{'status': 'completed', 'diagnostic_calls': {'new_model_calls': 0}}}\n",
    )
    with pytest.raises(runner.AuditRunFailure):
        audit_case.run()
    assert_failed_receipt(
        audit_case,
        reason="passive_operation_blocked",
        stage="reader_validation",
        blocked=1,
    )


@pytest.mark.parametrize("target", ["archive", "freeze", "reader"])
def test_post_capture_drift_fails_before_result_publication(audit_case, monkeypatch, target):
    case = audit_case
    path = {
        "archive": case.archive_path,
        "freeze": case.freeze_path,
        "reader": case.source_root / runner.READER,
    }[target]
    capture = runner._capture
    injected = False

    def capture_then_change(selected, limit):
        nonlocal injected
        captured = capture(selected, limit)
        if Path(selected) == path and not injected:
            path.write_bytes(captured[0] + b"\n")
            injected = True
        return captured

    monkeypatch.setattr(runner, "_capture", capture_then_change)
    with pytest.raises(runner.AuditRunFailure):
        case.run()
    assert injected
    assert_failed_receipt(
        case,
        reason="saved_input_or_execution_validation_failed",
        stage="post_capture_binding",
        blocked=0,
    )
    assert case.run_claim_path.is_file()
