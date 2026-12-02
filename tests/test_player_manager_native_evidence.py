"""Authored evidence/encoding regressions with real SQLite, no installation or native GUI."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import verify_player_version_manager_native as driver


def test_unchanged_previous_bundle_accepts_its_real_crlf_wheel_metadata():
    previous = Path(__file__).parent / "fixtures/releases/MapleVision-0.13.0-A.zip"
    manifest, payload = driver.bundle_payload(previous)
    wheel = payload[manifest["package"]["wheel"]]
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        metadata_name = next(
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        )
        metadata = archive.read(metadata_name)
    assert b"\r\nVersion: 0.13.0\r\n" in metadata
    assert manifest["package"]["version"] == "0.13.0"


def test_wheel_metadata_version_rejects_duplicate_version_headers():
    metadata = (
        b"Metadata-Version: 2.4\r\nName: example\r\nVersion: 0.13.0\r\nVersion: 0.14.0\r\n\r\n"
    )
    with pytest.raises(AssertionError, match="ambiguous distribution version"):
        driver.wheel_metadata_version(metadata)


@contextmanager
def authored_manager(parent):
    """Retain committed WAL rows while an unrelated uncommitted row remains open."""
    with tempfile.TemporaryDirectory(dir=parent, prefix="authored-source-") as temporary:
        root = Path(temporary) / "manager"
        root.mkdir()
        connections = []
        expected = {}
        try:
            registry = sqlite3.connect(root / "manager.sqlite")
            journal = sqlite3.connect(root / "manager-runtime.sqlite")
            connections.extend((registry, journal))
            for database in connections:
                database.execute("PRAGMA journal_mode=WAL")
                database.execute("PRAGMA wal_autocheckpoint=0")
            registry.execute(
                "CREATE TABLE entries(kind TEXT NOT NULL,id TEXT NOT NULL,"
                "raw TEXT NOT NULL,sha256 TEXT NOT NULL,PRIMARY KEY(kind,id))"
            )
            registry.execute(
                "CREATE TABLE active(id INTEGER PRIMARY KEY,raw TEXT NOT NULL,sha256 TEXT NOT NULL)"
            )
            journal.execute(
                "CREATE TABLE events(revision INTEGER PRIMARY KEY,"
                "raw BLOB NOT NULL,sha256 TEXT NOT NULL)"
            )
            for kind, identity in (
                ("releases", "a" * 32),
                ("releases", "b" * 32),
                ("workspaces", "c" * 32),
                ("snapshots", "d" * 32),
            ):
                receipt = (
                    '{ "scope": "authored-retention-fixture", "kind": "'
                    + kind
                    + '", "id": "'
                    + identity
                    + '" }\n'
                ).encode()
                registry.execute(
                    "INSERT INTO entries VALUES (?,?,?,?)",
                    (kind, identity, receipt.decode(), hashlib.sha256(receipt).hexdigest()),
                )
                expected[f"{kind}/{identity}/receipt.json"] = receipt
                if kind == "releases":
                    expected[f"releases/{identity}/bundle/manifest.json"] = (
                        b'{ "scope": "authored-manifest-only" }\n'
                    )
            raw_events = []
            for number in range(1, 42):
                raw = (
                    '{ "scope": "authored-retention-fixture", "revision": '
                    + str(number)
                    + ', "kind": "'
                    + ("original_installation_failed" if number == 1 else "later_step")
                    + '" }\n'
                ).encode()
                raw_events.append(raw)
                journal.execute(
                    "INSERT INTO events VALUES (?,?,?)",
                    (number, raw, hashlib.sha256(raw).hexdigest()),
                )
            registry.commit()
            journal.commit()
            assert Path(str(root / "manager-runtime.sqlite") + "-wal").stat().st_size > 0
            journal.execute(
                "INSERT INTO events VALUES (1000,?,?)",
                (b"uncommitted must not be copied", "not-committed"),
            )
            failure_path = f"releases/{'a' * 32}/bundle/manager-install-failure.json"
            log_path = f"runtime/operations/{'e' * 32}/install/install.log"
            expected.update(
                {
                    failure_path: (
                        b'{ "scope": "authored", "error_code": "CalledProcessError", '
                        b'"original": true }\n'
                    ),
                    f"releases/{'b' * 32}/bundle/installation.json": (
                        b'{ "scope": "authored", "installed": true }\n'
                    ),
                    log_path: b"authored original pip failure bytes\n",
                    f"runtime/operations/{'e' * 32}/install/phase.json": (
                        b'{ "scope": "authored-phase" }\n'
                    ),
                    f"runtime/instances/{'f' * 32}/launch.json": (
                        b'{ "scope": "authored-launch" }\n'
                    ),
                    f"runtime/instances/{'f' * 32}/exit.json": b'{ "scope": "authored-exit" }\n',
                    f"runtime/instances/{'f' * 32}/child.log": b"authored child log\n",
                }
            )
            for name, raw in expected.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
            for name in (
                f"releases/{'a' * 32}/bundle/.venv/do-not-copy.json",
                f"workspaces/{'c' * 32}/data/do-not-copy.json",
                f"snapshots/{'d' * 32}/data/do-not-copy.log",
            ):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"excluded authored payload\n")
            yield root, expected, raw_events, (failure_path, log_path)
        finally:
            for database in connections:
                database.rollback()
                database.close()


def assert_saved(output, receipt, expected, raw_events):
    index_raw = (output / receipt["index_path"]).read_bytes()
    assert hashlib.sha256(index_raw).hexdigest() == receipt["index_sha256"]
    assert len(index_raw) == receipt["index_bytes"]
    index = json.loads(index_raw)
    files = {row["source_path"]: row for row in index["files"]}
    assert set(files) == {*expected, "manager.sqlite", "manager-runtime.sqlite"}
    for name, row in files.items():
        raw = (output / row["artifact_path"]).read_bytes()
        assert len(raw) == row["bytes"] and hashlib.sha256(raw).hexdigest() == row["sha256"]
        assert ".venv" not in name and "/data/" not in name
        if name in expected:
            assert raw == expected[name] and row["method"] == "original_bytes"
        else:
            assert row["method"] == "sqlite_consistent_backup"
    with closing(
        sqlite3.connect(output / files["manager-runtime.sqlite"]["artifact_path"])
    ) as journal:
        assert journal.execute("SELECT raw FROM events ORDER BY revision").fetchall() == [
            (raw,) for raw in raw_events
        ]
    with closing(sqlite3.connect(output / files["manager.sqlite"]["artifact_path"])) as registry:
        assert registry.execute("SELECT count(*) FROM entries").fetchone() == (4,)


def test_success_retains_committed_wal_and_index_after_temporary_source_deletion(tmp_path):
    output = tmp_path / "outside-evidence"
    output.mkdir()
    with authored_manager(tmp_path) as (root, expected, raw_events, required):
        receipt = driver.preserve_manager_evidence(
            root, output, required_paths=required, capture_state="authored_success_fixture"
        )
        assert receipt["complete"] and not receipt["artifact_errors"]
    assert not root.exists()
    assert_saved(output, receipt, expected, raw_events)


def test_failure_retains_original_error_and_full_journal_after_source_deletion(tmp_path):
    output = tmp_path / "outside-evidence"
    output.mkdir()
    with authored_manager(tmp_path) as (root, expected, raw_events, required):
        try:
            raise RuntimeError("明确自制的原始操作错误，不能被证据保存覆盖")
        except RuntimeError as error:
            report = driver.preserve_failure(None, root, output, error, required_paths=required)
        assert report["error"] == "RuntimeError: 明确自制的原始操作错误，不能被证据保存覆盖"
        assert report["manager_evidence"]["complete"]
    assert not root.exists()
    assert_saved(output, report["manager_evidence"], expected, raw_events)
    assert (
        json.loads((output / "native-version-manager-failure.json").read_bytes())["error"]
        == report["error"]
    )


@pytest.mark.parametrize("sqlite_collision", ["database", "sidecars"])
def test_collector_preserves_independent_files_in_a_new_capture(
    tmp_path, monkeypatch, sqlite_collision
):
    output = tmp_path / "outside-evidence"
    output.mkdir()
    with authored_manager(tmp_path) as (root, expected, _, required):
        original_mkdir = Path.mkdir
        independent = {}
        inserted = False

        def mkdir_with_independent_writer(path, *args, **kwargs):
            nonlocal inserted
            original_mkdir(path, *args, **kwargs)
            if inserted or path.parent != output / "manager-evidence":
                return
            inserted = True
            names = [required[1], required[1] + "-journal"]
            if sqlite_collision == "database":
                names.append("manager.sqlite")
            else:
                names.extend("manager.sqlite" + suffix for suffix in ("-journal", "-shm", "-wal"))
            for name in names:
                destination = path / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                independent[destination] = b"independent authored bytes: " + name.encode()
                with destination.open("xb") as stream:
                    stream.write(independent[destination])

        # Install actual competing files as soon as the new capture directory exists.
        monkeypatch.setattr(Path, "mkdir", mkdir_with_independent_writer)
        result = driver.preserve_manager_evidence(
            root, output, required_paths=required, capture_state="authored_destination_collision"
        )
        assert not result["complete"]
        assert {error["source_path"] for error in result["artifact_errors"]} == {
            required[1],
            "manager.sqlite",
        }
        assert all(error["error_type"] == "FileExistsError" for error in result["artifact_errors"])
        assert all(path.read_bytes() == raw for path, raw in independent.items())
        index = json.loads((output / result["index_path"]).read_bytes())
        files = {row["source_path"]: row for row in index["files"]}
        assert "manager.sqlite" not in files and required[1] not in files
        assert (output / files[required[0]]["artifact_path"]).read_bytes() == expected[required[0]]
        assert "manager-runtime.sqlite" in files
        assert not list((output / result["index_path"]).parent.glob(".staging-*"))


def test_missing_required_failure_receipt_prevents_complete_evidence(tmp_path):
    output = tmp_path / "outside-evidence"
    output.mkdir()
    with authored_manager(tmp_path) as (root, _expected, _raw_events, required):
        (root / required[0]).unlink()
        receipt = driver.preserve_manager_evidence(
            root, output, required_paths=required, capture_state="authored_missing_artifact_fixture"
        )
        assert receipt["complete"] is False
        assert {"source_path": required[0], "required": True, "reason": "not_found"} in receipt[
            "missing_paths"
        ]


def test_copy_error_is_reported_without_replacing_original_failure(tmp_path, monkeypatch):
    output = tmp_path / "outside-evidence"
    output.mkdir()
    with authored_manager(tmp_path) as (root, _expected, _raw_events, required):
        original_open = Path.open

        def unavailable(path, *args, **kwargs):
            if path == root / required[1]:
                raise PermissionError("authored copy failure")
            return original_open(path, *args, **kwargs)

        with monkeypatch.context() as context:
            context.setattr(Path, "open", unavailable)
            try:
                raise ValueError("authored original operation failure")
            except ValueError as error:
                report = driver.preserve_failure(None, root, output, error, required_paths=required)
        assert report["error"] == "ValueError: authored original operation failure"
        assert report["manager_evidence"]["complete"] is False
        assert any(
            row.get("error_type") == "PermissionError" and row.get("source_path") == required[1]
            for row in report["artifact_errors"]
        )


def test_external_legacy_input_and_completed_zip_survive_temporary_source_cleanup(tmp_path):
    """Authored raw-input retention; this is not an installed A import or native GUI proof."""
    output = tmp_path / "outside-legacy-evidence"
    output.mkdir()
    with tempfile.TemporaryDirectory(dir=tmp_path, prefix="authored-legacy-") as temporary:
        source = Path(temporary) / "旧工作台 数据"
        source.mkdir()
        (source / "empty-retained-directory").mkdir()
        with closing(sqlite3.connect(source / "sessions.sqlite")) as db:
            db.execute("CREATE TABLE authored_record(value TEXT)")
            db.execute("INSERT INTO authored_record VALUES ('原始数据字节')")
            db.commit()
        (source / "owner.sqlite").write_bytes(b"")
        feedback = source / "acceptance/feedback/exports/complete.zip"
        feedback.parent.mkdir(parents=True)
        with zipfile.ZipFile(feedback, "w") as archive:
            archive.writestr("authored.json", b'{"scope":"retention-only"}\n')
        expected = {
            path.relative_to(source).as_posix(): path.read_bytes()
            for path in source.rglob("*")
            if path.is_file()
        }
        receipt = driver.preserve_legacy_source(source, output)
        assert receipt["complete"] and receipt["errors"] == []
        assert {row["source_path"] for row in receipt["files"]} == set(expected)
    assert not source.exists()
    retained = output / "source-retained"
    assert (retained / "empty-retained-directory").is_dir()
    for row in receipt["files"]:
        raw = (retained / row["source_path"]).read_bytes()
        assert raw == expected[row["source_path"]]
        assert len(raw) == row["bytes"] and hashlib.sha256(raw).hexdigest() == row["sha256"]
    assert json.loads((output / "source-preservation.json").read_bytes()) == receipt


def test_external_legacy_retention_does_not_follow_a_link_to_unowned_bytes(tmp_path):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    output.mkdir()
    outside = tmp_path / "unowned"
    outside.mkdir()
    sentinel = outside / "sentinel.json"
    sentinel.write_bytes(b'{"scope":"unowned-not-to-copy"}\n')
    link = source / "unexpected-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip(
            "host cannot create this authored symlink; native Windows tests a real junction"
        )
    receipt = driver.preserve_legacy_source(source, output)
    assert receipt["complete"] is False
    assert receipt["files"] == []
    assert receipt["errors"][0]["source_path"] == "unexpected-link"
    assert "link or reparse point" in receipt["errors"][0]["error"]
    assert sentinel.read_bytes() == b'{"scope":"unowned-not-to-copy"}\n'
    assert not (output / "source-retained/unexpected-link").exists()


def test_external_legacy_retention_reports_change_and_keeps_other_original_files(
    tmp_path, monkeypatch
):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    output.mkdir()
    changing, stable = source / "changed.json", source / "stable.json"
    changing.write_bytes(b'{"authored":1}\n')
    stable.write_bytes(b'{"authored":"preserved"}\n')
    original_read = Path.read_bytes

    def mutate_after_read(path):
        raw = original_read(path)
        if path == changing:
            path.write_bytes(b'{"authored":"changed during retention"}\n')
        return raw

    with monkeypatch.context() as context:
        context.setattr(Path, "read_bytes", mutate_after_read)
        receipt = driver.preserve_legacy_source(source, output)
    assert receipt["complete"] is False
    assert receipt["errors"][0]["source_path"] == "changed.json"
    assert "changed during preservation" in receipt["errors"][0]["error"]
    assert [row["source_path"] for row in receipt["files"]] == ["stable.json"]
    assert not (output / "source-retained/changed.json").exists()
    assert (output / "source-retained/stable.json").read_bytes() == stable.read_bytes()


def test_cp1252_entry_streams_preserve_wait_progress_as_utf8(monkeypatch):
    """Run main→wait's real print with authored idle state, without constructing Tk."""
    controller = SimpleNamespace(
        busy=True,
        notice="正在安装独立环境并切换；中文进度必须完整保留。",
        error="",
        error_detail="",
        status_current=True,
        status={"authored_encoding_probe": True},
    )
    native = driver.NativeManager.__new__(driver.NativeManager)
    native._controller = controller
    native.beats = 0
    native._last_progress = time.monotonic() - 21

    def pump():
        native.beats += 1
        controller.busy = False

    native.pump = pump

    def verify(_args):
        native.wait()
        return {"passed": True, "versions": [], "scope": "authored_encoding_probe"}

    stdout_bytes, stderr_bytes = io.BytesIO(), io.BytesIO()
    with (
        io.TextIOWrapper(stdout_bytes, encoding="cp1252", errors="strict") as stdout,
        io.TextIOWrapper(stderr_bytes, encoding="cp1252", errors="strict") as stderr,
    ):
        with monkeypatch.context() as context:
            context.setattr(driver, "verify", verify)
            context.setattr(sys, "stdout", stdout)
            context.setattr(sys, "stderr", stderr)
            context.setattr(
                sys,
                "argv",
                [
                    "probe",
                    "--previous-bundle",
                    "authored-A.zip",
                    "--candidate-dir",
                    "authored-B",
                    "--output",
                    "authored-output",
                    "--forbid-checkout",
                    "authored-checkout",
                ],
            )
            code = driver.main()
            stdout.flush()
            stderr.flush()
            assert code == 0
            assert stdout.encoding == stderr.encoding == "utf-8"
            assert controller.notice in stdout_bytes.getvalue().decode("utf-8")
