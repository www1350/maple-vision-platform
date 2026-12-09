"""Authored host observations test persistence; they are not actual UA02 results."""

import copy
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from maple_vision import environment_snapshot as producer
from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.catalog import canonical_json
from maple_vision.environment_snapshot import (
    EnvironmentSnapshotConflict,
    EnvironmentSnapshotWorkbench,
    checked_receipt,
    operation_command,
    safe_evidence,
)


def authored_command():
    return {
        "action": "capture_environment",
        "case_binding": {
            "ledger_id": "a" * 32,
            "case_session_id": uuid4().hex,
            "case_id": "UA02",
            "plan_sha256": "b" * 64,
            "binding_sha256": "c" * 64,
            "ledger_identity_sha256": "d" * 64,
        },
        "payload": {"confirmed": True},
    }


def authored_environment():
    return {
        "plan_sha256": "b" * 64,
        "observed": {
            "os": {
                "system": "Linux",
                "release": "authored",
                "version": "authored",
                "machine": "x86_64",
            },
            "python": {"implementation": "CPython", "version": "3.12.10"},
            "package": {
                "name": "maple-vision-platform",
                "version": "0.16.0",
                "fingerprint_sha256": "e" * 64,
            },
        },
        "resources": {
            "observed_at_utc": "2026-12-10T00:00:00.000Z",
            "scope": "workbench_host_snapshot_not_compatibility_or_reservation",
            "logical_cpu_count": {"value": 8, "source": "os.cpu_count", "unavailable_reason": None},
            "physical_memory_total_bytes": {
                "value": "17179869184",
                "source": "linux:sysconf.SC_PHYS_PAGES*SC_PAGE_SIZE",
                "unavailable_reason": None,
            },
            "workspace_free_bytes": {
                "value": "9223372036854775845",
                "source": "shutil.disk_usage(active_workspace).free",
                "unavailable_reason": None,
            },
        },
        "installed_wheel": None,
        "manifest_source_commit": None,
        "declared_requirements": {
            "minimum_supported_windows_environment": {
                "edition": "authored requirement",
                "builds": [10, None],
            },
            "minimum_free_storage": None,
            "installation_permissions": None,
            "installation_network_requirement": False,
        },
        "supported_combination_count": None,
        "live_compatibility_checked": False,
    }


def forbidden(*args, **kwargs):
    raise AssertionError("historical access must not verify current binding or probe the host")


@pytest.fixture
def service(tmp_path):
    calls, verifications = [], []
    value = authored_environment()

    def sample():
        calls.append(copy.deepcopy(value))
        return value

    def verify(binding):
        verifications.append(copy.deepcopy(binding))

    workbench = EnvironmentSnapshotWorkbench(
        tmp_path / "environment", sample, binding_verifier=verify
    )
    return workbench, value, calls, verifications


def reopen(workbench):
    return EnvironmentSnapshotWorkbench(workbench.root, forbidden, binding_verifier=forbidden)


def raw_files(root):
    return {
        str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


def test_constructor_missing_history_and_invalid_command_do_not_create_or_probe(service):
    workbench, _value, calls, verifications = service
    identity, command = uuid4().hex, authored_command()
    assert not workbench.root.exists()
    assert workbench.operation_receipt(identity, command) is None
    with pytest.raises(KeyError):
        workbench.read_snapshot(identity, command)
    command["payload"]["confirmed"] = 1
    with pytest.raises(ValueError):
        workbench.execute_operation(identity, command)
    assert calls == verifications == []
    assert not workbench.root.exists()


def test_fixed_snapshot_binds_actual_bytes_and_changed_counters_never_rewrite_it(service):
    workbench, value, calls, verifications = service
    identity, command = uuid4().hex, authored_command()
    receipt = workbench.execute_operation(identity, command)
    assert receipt["state"] == "completed" and receipt["snapshot_id"] == identity
    result = receipt["result"]
    saved = (workbench.root / "snapshots" / (identity + ".json")).read_bytes()
    assert result["bytes"] == len(saved)
    assert result["snapshot_sha256"] == hashlib.sha256(saved).hexdigest()
    assert result["snapshot"] == json.loads(saved)
    assert result["snapshot"]["case_binding"] == command["case_binding"]
    assert result["snapshot"]["resources"]["workspace_free_bytes"]["value"] == "9223372036854775845"
    assert receipt["evidence"]["snapshot_sha256"] == result["snapshot_sha256"]
    assert not {"observed", "resources", "case_binding", "snapshot"} & receipt["evidence"].keys()
    assert receipt["evidence"]["live_compatibility_checked"] is False
    assert result["snapshot"]["unverified"] == [
        "client",
        "character",
        "map",
        "display",
        "supported_combination",
    ]
    assert len(calls) == 1 and len(verifications) == 2
    value["resources"]["workspace_free_bytes"]["value"] = "0"
    before = raw_files(workbench.root)
    restarted = reopen(workbench)
    assert restarted.operation_receipt(identity, command) == receipt
    assert restarted.execute_operation(identity, command) == receipt
    assert restarted.read_snapshot(identity, command) == result["snapshot"]
    assert raw_files(workbench.root) == before
    other = workbench.execute_operation(uuid4().hex, authored_command())
    assert other["result"]["snapshot"]["resources"]["workspace_free_bytes"]["value"] == "0"
    assert (workbench.root / "snapshots" / (identity + ".json")).read_bytes() == saved
    assert len(calls) == 2 and len(verifications) == 4


def test_response_and_verifier_mutation_cannot_change_reserved_command_or_saved_snapshot(service):
    workbench, _value, _calls, _verifications = service
    identity, command = uuid4().hex, authored_command()
    original = copy.deepcopy(command)

    def mutate(binding):
        binding["plan_sha256"] = "f" * 64
        command["case_binding"]["binding_sha256"] = "1" * 64

    workbench._binding_verifier = mutate
    receipt = workbench.execute_operation(identity, command)
    saved = copy.deepcopy(receipt)
    receipt["result"]["snapshot"]["resources"].clear()
    receipt["evidence"]["snapshot_sha256"] = "0" * 64
    assert workbench.operation_receipt(identity, original) == saved
    with pytest.raises(EnvironmentSnapshotConflict):
        workbench.execute_operation(identity, command)


def test_real_current_environment_shape_is_accepted_without_a_support_claim(tmp_path):
    acceptance = AcceptanceWorkbench(tmp_path / "acceptance")
    request = authored_command()
    request["case_binding"]["plan_sha256"] = acceptance.ledger.plan_sha256
    # This is a real local host probe but the case binding is explicitly authored.
    workbench = EnvironmentSnapshotWorkbench(
        tmp_path / "environment",
        acceptance.current_environment,
        binding_verifier=lambda binding: None,
    )
    result = workbench.execute_operation(uuid4().hex, request)
    assert result["state"] == "completed"
    snapshot = result["result"]["snapshot"]
    assert snapshot["observed"]["package"]["name"] == "maple-vision-platform"
    assert snapshot["installed_wheel"] is None
    assert snapshot["live_compatibility_checked"] is snapshot["ready_for_user_acceptance"] is False
    assert acceptance.ledger.list_summaries()["pagination"]["total"] == 0


def test_verifier_runs_after_durable_reservation_without_holding_producer_write_lock(service):
    workbench, _value, calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    phases = []

    def verify(binding):
        pending = workbench.operation_receipt(identity, request)
        assert pending["state"] == "unknown"
        assert binding == request["case_binding"]
        with sqlite3.connect(workbench.database, timeout=0.05) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT command FROM environment_operations WHERE operation_id=?", (identity,)
            ).fetchone()
            assert row[0] == canonical_json(request)
        phases.append(len(calls))

    workbench._binding_verifier = verify
    assert workbench.execute_operation(identity, request)["state"] == "completed"
    assert phases == [0, 1]


@pytest.mark.parametrize("failure_phase", ["before", "after"])
def test_changed_binding_never_completes_or_resamples(service, failure_phase):
    workbench, _value, calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    phases = []

    def verify(binding):
        phases.append(1)
        if len(phases) == (1 if failure_phase == "before" else 2):
            raise ValueError("PRIVATE changed ledger binding /home/private")

    workbench._binding_verifier = verify
    receipt = workbench.execute_operation(identity, request)
    assert receipt["state"] == "failed" and receipt["error_code"] == "operation_conflict"
    assert receipt["result"] is receipt["snapshot_id"] is receipt["evidence"] is None
    assert "PRIVATE" not in canonical_json(receipt)
    assert len(calls) == (0 if failure_phase == "before" else 1)
    assert reopen(workbench).execute_operation(identity, request) == receipt
    assert not list((workbench.root / "snapshots").iterdir())


class Interrupted(BaseException):
    """An authored process interruption bypasses ordinary failed-operation handling."""


@pytest.mark.parametrize("phase", ["reserved", "sampled", "snapshots", "receipts"])
def test_persistent_interruption_at_each_boundary_stays_unknown_after_reopen(
    service, monkeypatch, phase
):
    workbench, _value, calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    original_publish = workbench._publish
    verifications = []

    def verify(binding):
        verifications.append(1)
        if (phase == "reserved" and len(verifications) == 1) or (
            phase == "sampled" and len(verifications) == 2
        ):
            raise Interrupted("authored crash")

    def publish(directory, *args):
        original_publish(directory, *args)
        if directory == phase:
            raise Interrupted("authored crash after fixed publication")

    monkeypatch.setattr(workbench, "_binding_verifier", verify)
    monkeypatch.setattr(workbench, "_publish", publish)
    with pytest.raises(Interrupted):
        workbench.execute_operation(identity, request)
    assert len(calls) == int(phase != "reserved")
    before = raw_files(workbench.root)
    restarted = reopen(workbench)
    pending = restarted.operation_receipt(identity, request)
    assert pending["state"] == "unknown" and pending["error_code"] == "operation_incomplete"
    assert pending["result"] is pending["snapshot_id"] is pending["evidence"] is None
    assert restarted.execute_operation(identity, request) == pending
    with pytest.raises(KeyError):
        restarted.read_snapshot(identity, request)
    assert raw_files(workbench.root) == before
    if phase == "receipts":
        assert (
            json.loads((workbench.root / "receipts" / (identity + ".json")).read_bytes())["state"]
            == "completed"
        )


@pytest.mark.parametrize("phase", ["reserved", "sampled", "snapshots", "receipts", "updated"])
def test_real_process_exit_preserves_committed_reservation_without_another_probe(tmp_path, phase):
    root, marker = tmp_path / "environment", tmp_path / "authored-probes"
    identity, request = uuid4().hex, authored_command()
    script = r"""
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from maple_vision.environment_snapshot import EnvironmentSnapshotWorkbench
root, marker, phase, identity = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5]
request, sample = json.loads(sys.argv[6]), json.loads(sys.argv[7])
verifications = []
def probe():
    with marker.open("ab") as stream:
        stream.write(b"one actual authored sampler invocation\n")
        stream.flush()
        os.fsync(stream.fileno())
    return sample
def verify(binding):
    verifications.append(1)
    if (phase == "reserved" and len(verifications) == 1) or (
        phase == "sampled" and len(verifications) == 2
    ):
        os._exit(73)
class InterruptedWorkbench(EnvironmentSnapshotWorkbench):
    def _publish(self, directory, *args):
        super()._publish(directory, *args)
        if directory == phase:
            os._exit(73)
    @contextmanager
    def _transaction(self, *, write=False):
        with super()._transaction(write=write) as connection:
            yield connection
            if phase == "updated" and write:
                row = connection.execute(
                    "SELECT receipt FROM environment_operations WHERE operation_id=?", (identity,)
                ).fetchone()
                if row is not None and json.loads(row[0])["state"] == "completed":
                    os._exit(73)
workbench = InterruptedWorkbench(root, probe, binding_verifier=verify)
workbench.execute_operation(identity, request)
raise AssertionError("authored interruption point was not reached")
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(Path(producer.__file__).resolve().parents[1]),
            str(root),
            str(marker),
            phase,
            identity,
            canonical_json(request),
            canonical_json(authored_environment()),
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 73, result.stderr.decode(errors="replace")
    assert not result.stderr
    original_marker = marker.read_bytes() if marker.exists() else b""
    assert original_marker.count(b"\n") == int(phase != "reserved")
    workbench = EnvironmentSnapshotWorkbench(root, forbidden, binding_verifier=forbidden)
    before = raw_files(root)
    pending = workbench.operation_receipt(identity, request)
    assert pending["state"] == "unknown" and pending["error_code"] == "operation_incomplete"
    assert raw_files(root) == before
    assert workbench.execute_operation(identity, request) == pending
    assert (marker.read_bytes() if marker.exists() else b"") == original_marker


def test_orphan_request_before_database_commit_blocks_reuse_and_second_case_capture(
    service, monkeypatch
):
    workbench, _value, calls, verifications = service
    identity, request = uuid4().hex, authored_command()
    original = workbench._publish

    def interrupted(directory, *args):
        original(directory, *args)
        if directory == "requests":
            raise Interrupted("authored request publication interruption")

    monkeypatch.setattr(workbench, "_publish", interrupted)
    with pytest.raises(Interrupted):
        workbench.execute_operation(identity, request)
    restarted = reopen(workbench)
    assert restarted.operation_receipt(identity, request) is None
    for operation_id in (identity, uuid4().hex):
        with pytest.raises(EnvironmentSnapshotConflict, match="already reserved"):
            restarted.execute_operation(operation_id, request)
    assert calls == verifications == []


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_concurrent_same_operation_has_one_sampler_and_pending_reader(service, journal_mode):
    workbench, value, _calls, _verifications = service
    workbench._initialize()
    with sqlite3.connect(workbench.database) as connection:
        assert (
            connection.execute("PRAGMA journal_mode=" + journal_mode).fetchone()[0].upper()
            == journal_mode
        )
    identity, request = uuid4().hex, authored_command()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def blocked():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return value

    workbench._sampler = blocked
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(workbench.execute_operation, identity, request)
        try:
            assert entered.wait(5)
            pending = reopen(workbench).execute_operation(identity, request)
            assert pending["state"] == "unknown" and calls == [1]
            with pytest.raises(EnvironmentSnapshotConflict, match="already reserved"):
                reopen(workbench).execute_operation(uuid4().hex, request)
        finally:
            release.set()
        assert future.result(timeout=5)["state"] == "completed"
    assert calls == [1]


def test_first_use_concurrent_initialization_reserves_only_one_operation(service):
    workbench, value, _calls, _verifications = service
    barrier, calls, verifications = threading.Barrier(4), [], []
    identity, request = uuid4().hex, authored_command()

    def sample():
        calls.append(1)
        return value

    def execute():
        independent = EnvironmentSnapshotWorkbench(
            workbench.root, sample, binding_verifier=lambda binding: verifications.append(1)
        )
        barrier.wait(timeout=5)
        return independent.execute_operation(identity, request)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [future.result(timeout=10) for future in [pool.submit(execute) for _ in range(4)]]
    assert len(calls) == 1 and len(verifications) == 2
    assert {result["state"] for result in results} <= {"unknown", "completed"}
    assert any(result["state"] == "completed" for result in results)
    assert reopen(workbench).operation_receipt(identity, request)["state"] == "completed"


@pytest.mark.parametrize("change", ["version", "uniqueness", "column"])
def test_unknown_storage_schema_is_never_migrated_by_read_or_retry(service, change):
    workbench, _value, calls, verifications = service
    identity, request = uuid4().hex, authored_command()
    workbench.execute_operation(identity, request)
    with sqlite3.connect(workbench.database) as connection:
        if change == "version":
            connection.execute("PRAGMA user_version=0")
        elif change == "column":
            connection.execute("ALTER TABLE environment_operations ADD COLUMN unknown TEXT")
        else:
            connection.execute("CREATE TABLE altered AS SELECT * FROM environment_operations")
            connection.execute("DROP TABLE environment_operations")
            connection.execute("ALTER TABLE altered RENAME TO environment_operations")
    before = raw_files(workbench.root)
    for method in (workbench.operation_receipt, workbench.execute_operation):
        with pytest.raises(EnvironmentSnapshotConflict):
            method(identity, request)
    assert raw_files(workbench.root) == before
    assert len(calls) == 1 and len(verifications) == 2


@pytest.mark.parametrize("artifact", ["requests", "snapshots", "receipts"])
@pytest.mark.parametrize("change", ["missing", "bytes", "symlink"])
def test_missing_changed_or_linked_originals_are_not_replaced(service, artifact, change):
    workbench, _value, calls, verifications = service
    identity, request = uuid4().hex, authored_command()
    workbench.execute_operation(identity, request)
    path = workbench.root / artifact / (identity + ".json")
    raw = path.read_bytes()
    path.unlink()
    if change == "bytes":
        path.write_bytes(raw + b" ")
    elif change == "symlink":
        external = workbench.root.parent / "external.json"
        external.write_bytes(raw)
        try:
            path.symlink_to(external)
        except OSError:
            pytest.skip("host does not permit an authored filesystem symlink")
    for method in (workbench.operation_receipt, workbench.execute_operation):
        with pytest.raises(ValueError):
            method(identity, request)
    assert len(calls) == 1 and len(verifications) == 2


@pytest.mark.parametrize("location", ["root", "snapshots", "database"])
def test_replaced_storage_identity_is_rejected_before_new_probe(service, location):
    workbench, _value, calls, verifications = service
    identity, request = uuid4().hex, authored_command()
    workbench.execute_operation(identity, request)
    path = (
        workbench.root
        if location == "root"
        else workbench.database
        if location == "database"
        else workbench.root / location
    )
    backup = path.with_name(path.name + "-original")
    path.rename(backup)
    if location == "database":
        shutil.copyfile(backup, path)
    else:
        shutil.copytree(backup, path)
    with pytest.raises(EnvironmentSnapshotConflict):
        workbench.operation_receipt(identity, request)
    assert len(calls) == 1 and len(verifications) == 2


def test_directory_replacement_during_sample_cannot_publish_to_the_new_path(service):
    workbench, value, calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    original_root = workbench.root.with_name("original-environment")

    def replace():
        calls.append(copy.deepcopy(value))
        workbench.root.rename(original_root)
        workbench.root.mkdir()
        return value

    workbench._sampler = replace
    with pytest.raises(EnvironmentSnapshotConflict):
        workbench.execute_operation(identity, request)
    assert list(workbench.root.iterdir()) == []
    assert len(calls) == 1
    old = EnvironmentSnapshotWorkbench(original_root, forbidden, binding_verifier=forbidden)
    assert old.operation_receipt(identity, request)["state"] == "unknown"


def test_symlink_parent_is_rejected_without_creating_files_or_sampling(tmp_path):
    target, link = tmp_path / "real", tmp_path / "link"
    target.mkdir()
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("host does not permit an authored directory symlink")
    with pytest.raises(ValueError):
        EnvironmentSnapshotWorkbench(link / "evidence", forbidden, binding_verifier=forbidden)
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("residual", ["orphan", "stage"])
def test_quota_counts_unregistered_originals_and_leftover_stages(service, monkeypatch, residual):
    workbench, _value, calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    workbench.execute_operation(identity, request)
    if residual == "orphan":
        with sqlite3.connect(workbench.database) as connection:
            connection.execute("DELETE FROM environment_operations")
        maximum = 1
    else:
        (workbench.root / "snapshots" / ".maple-write-interrupted").write_bytes(b"partial")
        maximum = 2
    monkeypatch.setattr(producer, "MAX_ENVIRONMENT_OPERATIONS", maximum)
    with pytest.raises(EnvironmentSnapshotConflict, match="capacity"):
        workbench.execute_operation(uuid4().hex, authored_command())
    assert len(calls) == 1


def test_storage_byte_quota_counts_leftovers_before_sampling(service, monkeypatch):
    workbench, _value, calls, verifications = service
    workbench._initialize()
    (workbench.root / "snapshots" / ".maple-write-interrupted").write_bytes(b"x" * 4096)
    size = sum(len(raw) for raw in raw_files(workbench.root).values())
    monkeypatch.setattr(
        producer,
        "MAX_STORE_BYTES",
        size + producer.MAX_SNAPSHOT_BYTES + 2 * producer.MAX_RECEIPT_BYTES - 1,
    )
    with pytest.raises(EnvironmentSnapshotConflict, match="capacity"):
        workbench.execute_operation(uuid4().hex, authored_command())
    assert calls == verifications == []


def test_orphan_case_cannot_capture_again_but_an_independent_case_still_can(service):
    workbench, _value, calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    workbench.execute_operation(identity, request)
    with sqlite3.connect(workbench.database) as connection:
        connection.execute("DELETE FROM environment_operations")
    with pytest.raises(EnvironmentSnapshotConflict, match="already reserved"):
        workbench.execute_operation(uuid4().hex, request)
    assert workbench.execute_operation(uuid4().hex, authored_command())["state"] == "completed"
    assert len(calls) == 2


@pytest.mark.parametrize("oversized", [False, True])
def test_snapshot_and_receipt_limits_fit_the_existing_case_storage_budget(service, oversized):
    from maple_vision.acceptance_observations import _json as case_json

    workbench, value, calls, verifications = service
    value["declared_requirements"]["minimum_supported_windows_environment"] = {
        "authored_notes": ["x" * 1024] * (32 if oversized else 28)
    }
    identity, request = uuid4().hex, authored_command()
    receipt = workbench.execute_operation(identity, request)
    if oversized:
        assert receipt["state"] == "failed" and receipt["error_code"] == "operation_invalid"
        assert receipt["snapshot_id"] is receipt["result"] is receipt["evidence"] is None
        assert not list((workbench.root / "snapshots").iterdir())
    else:
        assert receipt["state"] == "completed"
        assert 28_000 < receipt["result"]["bytes"] <= 32 << 10
        assert len(canonical_json(receipt).encode("utf-8")) <= 48 << 10
        assert json.loads(case_json(receipt)) == receipt
        assert len(case_json({"command": request, "receipt": receipt}).encode("utf-8")) < 64 << 10
    assert reopen(workbench).execute_operation(identity, request) == receipt
    assert len(calls) == 1 and len(verifications) == 2


def set_path(value, path, changed):
    for key in path[:-1]:
        value = value[key]
    value[path[-1]] = changed


@pytest.mark.parametrize(
    "path,changed",
    [
        (("extra",), "/PRIVATE/workspace"),
        (("plan_sha256",), "f" * 64),
        (("live_compatibility_checked",), True),
        (("supported_combination_count",), True),
        (("resources", "logical_cpu_count", "value"), True),
        (("resources", "workspace_free_bytes", "value"), 123),
        (("resources", "workspace_free_bytes", "value"), "00123"),
        (("resources", "physical_memory_total_bytes", "value"), "0"),
        (("resources", "workspace_free_bytes", "source"), "/PRIVATE/workspace"),
        (("resources", "logical_cpu_count", "unavailable_reason"), "PRIVATE OS error"),
        (("resources", "observed_at_utc"), "2026-15-01T00:00:00Z"),
        (("observed", "os", "private_path"), "/PRIVATE/workspace"),
        (("observed", "package", "fingerprint_sha256"), "not-a-digest"),
        (("observed", "os", "version"), "x" * 4096),
        (("manifest_source_commit",), "a" * 40),
        (("declared_requirements", "unexpected"), True),
        (("declared_requirements", "minimum_free_storage"), float("nan")),
    ],
)
def test_invalid_sample_has_only_redacted_failure_and_is_not_sampled_twice(service, path, changed):
    workbench, value, calls, verifications = service
    set_path(value, path, changed)
    identity, request = uuid4().hex, authored_command()
    receipt = workbench.execute_operation(identity, request)
    assert receipt["state"] == "failed"
    assert receipt["error_code"] in {"operation_conflict", "operation_invalid"}
    assert receipt["result"] is receipt["evidence"] is receipt["snapshot_id"] is None
    assert "PRIVATE" not in canonical_json(receipt)
    assert not list((workbench.root / "snapshots").iterdir())
    assert reopen(workbench).execute_operation(identity, request) == receipt
    assert len(calls) == 1 and len(verifications) == 2


@pytest.mark.parametrize(
    "exception,expected",
    [
        (KeyError("PRIVATE"), "operation_not_found"),
        (OSError("PRIVATE"), "operation_io_error"),
        (sqlite3.OperationalError("PRIVATE"), "operation_storage_error"),
        (ValueError("PRIVATE"), "operation_invalid"),
        (RuntimeError("PRIVATE"), "operation_failed"),
    ],
)
def test_sampler_failure_codes_never_save_original_exception_text(service, exception, expected):
    workbench, _value, _calls, _verifications = service

    def fail():
        raise exception

    workbench._sampler = fail
    identity, request = uuid4().hex, authored_command()
    receipt = workbench.execute_operation(identity, request)
    assert receipt["state"] == "failed" and receipt["error_code"] == expected
    assert "PRIVATE" not in canonical_json(receipt)
    assert reopen(workbench).execute_operation(identity, request) == receipt


def test_installed_wheel_and_unavailable_counters_preserve_exact_meaning(service):
    workbench, value, _calls, _verifications = service
    value["installed_wheel"] = {
        "name": "maple_vision_platform-0.16.0-py3-none-any.whl",
        "sha256": "f" * 64,
        "bytes": 12345,
    }
    value["manifest_source_commit"] = "1" * 40
    value["resources"]["physical_memory_total_bytes"] = {
        "value": None,
        "source": "unavailable",
        "unavailable_reason": "unsupported_platform",
    }
    value["resources"]["workspace_free_bytes"]["value"] = "0"
    receipt = workbench.execute_operation(uuid4().hex, authored_command())
    assert receipt["state"] == "completed"
    snapshot = receipt["result"]["snapshot"]
    assert snapshot["installed_wheel"] == value["installed_wheel"]
    assert snapshot["manifest_source_commit"] == "1" * 40
    assert snapshot["resources"] == value["resources"]
    assert snapshot["declared_requirements"] == value["declared_requirements"]
    assert snapshot["supported_combination_count"] is None


@pytest.mark.parametrize(
    "path,changed",
    [
        (("action",), "start"),
        (("practice_id",), None),
        (("payload", "confirmed"), 1),
        (("payload", "sampler"), "untrusted"),
        (("case_binding", "case_id"), "UA12"),
        (("case_binding", "case_session_id"), "../PRIVATE"),
        (("case_binding", "plan_sha256"), True),
        (("case_binding", "extra"), "PRIVATE"),
    ],
)
def test_strict_command_rejects_cross_adapter_and_extra_fields_before_reserving(
    service, path, changed
):
    workbench, _value, calls, verifications = service
    request = authored_command()
    set_path(request, path, changed)
    with pytest.raises(ValueError):
        workbench.execute_operation(uuid4().hex, request)
    assert not workbench.root.exists()
    assert calls == verifications == []


def reseal(receipt):
    receipt["receipt_sha256"] = hashlib.sha256(
        canonical_json(
            {key: value for key, value in receipt.items() if key != "receipt_sha256"}
        ).encode("utf-8")
    ).hexdigest()
    return receipt


@pytest.mark.parametrize(
    "path,changed",
    [
        (("schema_version",), True),
        (("snapshot_id",), "1" * 32),
        (("result", "bytes"), True),
        (("result", "snapshot", "plan_sha256"), "f" * 64),
        (("result", "snapshot", "case_binding", "case_session_id"), "1" * 32),
        (("result", "snapshot", "unverified"), []),
        (("evidence", "real_client_result"), True),
        (("evidence", "snapshot"), {"private": "PRIVATE"}),
        (("error_code",), "operation_incomplete"),
    ],
)
def test_rehashed_receipt_still_requires_exact_result_ownership_and_boundaries(
    service, path, changed
):
    workbench, _value, _calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    receipt = workbench.execute_operation(identity, request)
    set_path(receipt, path, changed)
    with pytest.raises(ValueError):
        checked_receipt(reseal(receipt), identity, request)


def test_rehashed_receipt_cannot_replace_the_actual_saved_snapshot(service):
    workbench, _value, _calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    receipt = workbench.execute_operation(identity, request)
    result = receipt["result"]
    result["snapshot"]["resources"]["workspace_free_bytes"]["value"] = "1"
    raw_snapshot = canonical_json(result["snapshot"]).encode("utf-8")
    for item in (result, receipt["evidence"]):
        item["snapshot_sha256"] = hashlib.sha256(raw_snapshot).hexdigest()
        item["bytes"] = len(raw_snapshot)
    raw = canonical_json(reseal(receipt)).encode("utf-8")
    (workbench.root / "receipts" / (identity + ".json")).write_bytes(raw)
    with sqlite3.connect(workbench.database) as connection:
        connection.execute(
            "UPDATE environment_operations SET receipt=?,receipt_sha256=? WHERE operation_id=?",
            (raw.decode("utf-8"), hashlib.sha256(raw).hexdigest(), identity),
        )
    with pytest.raises(EnvironmentSnapshotConflict, match="snapshot differs"):
        workbench.operation_receipt(identity, request)


@pytest.mark.parametrize("field", ["receipt", "case_key"])
def test_database_blob_values_are_rejected_without_coercion_or_new_probes(service, field):
    workbench, _value, calls, verifications = service
    identity, request = uuid4().hex, authored_command()
    workbench.execute_operation(identity, request)
    with sqlite3.connect(workbench.database) as connection:
        connection.execute(
            "UPDATE environment_operations SET " + field + "=? WHERE operation_id=?",
            (sqlite3.Binary(b"PRIVATE invalid database type"), identity),
        )
    with pytest.raises(EnvironmentSnapshotConflict):
        workbench.operation_receipt(identity, request)
    with pytest.raises(EnvironmentSnapshotConflict):
        workbench.execute_operation(identity, request)
    assert len(calls) == 1 and len(verifications) == 2


def test_codec_returns_detached_objects_and_rejects_cross_operation_receipts(service):
    workbench, _value, _calls, _verifications = service
    identity, request = uuid4().hex, authored_command()
    frozen, _raw = operation_command(request)
    frozen["payload"].clear()
    assert request["payload"] == {"confirmed": True}
    receipt = workbench.execute_operation(identity, request)
    evidence = safe_evidence(receipt["evidence"])
    evidence["ready_for_user_acceptance"] = True
    assert receipt["evidence"]["ready_for_user_acceptance"] is False
    assert safe_evidence(None) is None
    with pytest.raises(ValueError):
        checked_receipt(receipt, uuid4().hex, request)
    with pytest.raises(ValueError):
        checked_receipt(receipt, identity, authored_command())
