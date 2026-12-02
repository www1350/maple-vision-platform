"""Passive boundary checks; these never stand in for the real Windows gate."""

import json
import os
import sqlite3
import subprocess
import sys
import tracemalloc
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import verify_private_carrier_entry as gate


def authored_carrier(tmp_path):
    root = tmp_path / "载体 with spaces"
    root.mkdir()
    (root / "runtime").mkdir()
    (root / "runtime/python.exe").write_bytes(b"AUTHORED NONEXECUTABLE FIXTURE")
    (root / "launch.py").write_text("raise RuntimeError('must never be imported')\n")
    files = {name: gate.descriptor(root / name) for name in ("launch.py", "runtime/python.exe")}
    manifest = {
        "schema_version": 1,
        "scope": "fixed_location_offline_private_player_carrier_v1",
        "files": files,
        "directories": ["runtime"],
        "file_count": 2,
        "total_bytes": sum(row["bytes"] for row in files.values()),
        "product_qualified": False,
        "ready_for_user_acceptance": False,
        "clean_machine_verified": False,
    }
    raw = (json.dumps(manifest, sort_keys=True) + "\n").encode()
    (root / gate.MANIFEST).write_bytes(raw)
    sha = gate.digest(raw)
    (root / gate.ENTRY).write_bytes(gate.expected_entry(sha))
    return root, sha


def test_passive_checker_never_imports_authored_launcher(tmp_path):
    root, sha = authored_carrier(tmp_path)
    manifest, inventory = gate.check_materials(root, sha)
    assert manifest["ready_for_user_acceptance"] is False
    assert inventory["file_count"] == 4


@pytest.mark.parametrize(
    "change", ["extra_file", "changed_launcher", "changed_CMD", "wrong_approval"]
)
def test_passive_checker_rejects_material_mismatch(tmp_path, change):
    root, sha = authored_carrier(tmp_path)
    if change == "extra_file":
        (root / "unexpected.py").write_text("unapproved")
    elif change == "changed_launcher":
        (root / "launch.py").write_text("different source")
    elif change == "changed_CMD":
        with (root / gate.ENTRY).open("ab") as held:
            held.write(b"echo unexpected side effect\r\n")
    else:
        sha = "0" * 64
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(AssertionError):
        gate.check_materials(root, sha)
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_material_reader_uses_actual_small_length(tmp_path):
    path = tmp_path / "small.json"
    path.write_bytes(b'{"small":true,"bytes":27}\n')
    tracemalloc.start()
    try:
        raw = gate.read(path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert raw == path.read_bytes()
    assert peak < 4 * 1024 * 1024


def test_reader_accepts_stable_distinct_path_and_descriptor_ctime(tmp_path, monkeypatch):
    path = tmp_path / "different-api-times"
    path.write_bytes(b"actual fixture bytes")
    identity = path.stat()
    original_fstat = os.fstat

    def descriptor_time(fd):
        actual = original_fstat(fd)
        if (actual.st_dev, actual.st_ino) != (identity.st_dev, identity.st_ino):
            return actual
        values = {name: getattr(actual, name) for name in dir(actual) if name.startswith("st_")}
        values["st_ctime_ns"] += 1234567
        return SimpleNamespace(**values)

    monkeypatch.setattr(os, "fstat", descriptor_time)
    assert gate.read(path) == b"actual fixture bytes"


@pytest.mark.skipif(os.name == "nt", reason="actual POSIX ctime-only mutation contract")
def test_reader_retains_same_api_ctime_change_detection(tmp_path, monkeypatch):
    path = tmp_path / "actual-mutation"
    path.write_bytes(b"before")
    original_stat, original_open = path.stat(), Path.open

    class MutatingRead:
        def __init__(self, held):
            self.held = held

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.held.close()

        def fileno(self):
            return self.held.fileno()

        def read(self, size):
            raw = self.held.read(size)
            with original_open(path, "r+b") as writer:
                writer.write(b"after!")
                writer.flush()
                os.fsync(writer.fileno())
            os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            assert path.stat().st_ctime_ns != original_stat.st_ctime_ns
            return raw

    def patched_open(self, mode="r", *args, **kwargs):
        held = original_open(self, mode, *args, **kwargs)
        return MutatingRead(held) if self == path and mode == "rb" else held

    monkeypatch.setattr(Path, "open", patched_open)
    with pytest.raises(AssertionError, match="input changed"):
        gate.read(path)
    with original_open(path, "rb") as held:
        assert held.read() == b"after!"


def test_material_reader_rejects_hard_link(tmp_path):
    original, alias = tmp_path / "original", tmp_path / "alias"
    original.write_bytes(b"owned")
    try:
        os.link(original, alias)
    except OSError as error:
        pytest.skip("test filesystem cannot create a hard link: " + str(error))
    with pytest.raises(AssertionError):
        gate.read(alias)
    assert original.read_bytes() == b"owned"


def test_inventory_does_not_follow_linked_parent(tmp_path):
    real, linked = tmp_path / "real", tmp_path / "linked"
    real.mkdir()
    (real / "data").write_bytes(b"retained")
    try:
        linked.symlink_to(real, target_is_directory=True)
    except OSError as error:
        pytest.skip("test filesystem cannot create a symlink: " + str(error))
    with pytest.raises(AssertionError):
        gate.inventory(linked)
    assert (real / "data").read_bytes() == b"retained"


def test_CMD_entry_uses_explicit_unicode_spaced_path(tmp_path):
    command, entry = tmp_path / "cmd.exe", tmp_path / "中文 space" / gate.ENTRY
    value = gate.command_line(command, entry)
    assert value == f'"{command}" /d /v:off /s /c ""{entry}""'


@pytest.mark.parametrize("component", ['quote"', "percent%", "bang!", "line\n", "line\r"])
def test_CMD_path_rejects_interpretable_input_before_execution(tmp_path, component):
    with pytest.raises(AssertionError, match="unsafe CMD"):
        gate.command_line(tmp_path / "cmd.exe", tmp_path / component / gate.ENTRY)


@pytest.mark.parametrize("raw", [b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":Infinity}'])
def test_ambiguous_or_nonfinite_receipt_is_rejected(raw):
    with pytest.raises((AssertionError, ValueError)):
        gate.strict_json(raw)


@pytest.mark.parametrize("event_count", [0, 1])
def test_closed_state_checks_actual_SQLite_without_writing_it(tmp_path, event_count):
    state = tmp_path / "state"
    manager = state / "manager"
    manager.mkdir(parents=True)
    for name in ("releases", "workspaces", "snapshots"):
        (manager / name).mkdir()
    runtime = manager / "manager-runtime.sqlite"
    storage = manager / "manager.sqlite"
    with closing(sqlite3.connect(runtime)) as db, db:
        db.execute("CREATE TABLE events(revision INTEGER PRIMARY KEY,raw BLOB,sha256 TEXT)")
        db.execute("PRAGMA user_version=1")
        if event_count:
            db.execute("INSERT INTO events VALUES (1,?,?)", (b"unexpected operation", "authored"))
    active = {
        "schema_version": 1,
        "revision": 0,
        "release_id": None,
        "workspace_id": None,
        "nonce": "a" * 32,
    }
    raw = json.dumps(active).encode()
    with closing(sqlite3.connect(storage)) as db, db:
        db.execute("CREATE TABLE entries(kind TEXT,id TEXT,raw TEXT,sha256 TEXT)")
        db.execute("CREATE TABLE active(id INTEGER PRIMARY KEY,raw TEXT,sha256 TEXT)")
        db.execute("INSERT INTO active VALUES (1,?,?)", (raw.decode(), gate.digest(raw)))
        db.execute("PRAGMA user_version=1")
    before = {p.name: p.read_bytes() for p in (runtime, storage)}
    if event_count:
        with pytest.raises(AssertionError, match="implicitly"):
            gate.closed_initial_state(state)
    else:
        result = gate.closed_initial_state(state)
        assert result["events_count"] == result["entries_count"] == 0
        assert result["active"] == active
    assert {p.name: p.read_bytes() for p in (runtime, storage)} == before
    assert {p.name for p in manager.iterdir()} == {
        "releases",
        "workspaces",
        "snapshots",
        "manager-runtime.sqlite",
        "manager.sqlite",
    }


def test_closed_state_rejects_real_committed_WAL_without_checkpointing(tmp_path):
    live = tmp_path / "writer.sqlite"
    writer = sqlite3.connect(live)
    try:
        writer.execute("CREATE TABLE events(revision INTEGER PRIMARY KEY,raw BLOB,sha256 TEXT)")
        writer.execute("PRAGMA user_version=1")
        writer.commit()
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO events VALUES (1,?,?)", (b"committed real event", "fixture"))
        writer.commit()
        state = tmp_path / "closed-copy"
        manager = state / "manager"
        manager.mkdir(parents=True)
        copied = manager / "manager-runtime.sqlite"
        copied.write_bytes(live.read_bytes())
        Path(str(copied) + "-wal").write_bytes(Path(str(live) + "-wal").read_bytes())
    finally:
        writer.close()
    before = {p.name: p.read_bytes() for p in manager.iterdir()}
    with pytest.raises(AssertionError, match="sidecar"):
        gate.closed_initial_state(state)
    assert {p.name: p.read_bytes() for p in manager.iterdir()} == before
    # A separate owned verification copy proves the retained WAL has a real row.
    verification = tmp_path / "verification.sqlite"
    verification.write_bytes(before["manager-runtime.sqlite"])
    Path(str(verification) + "-wal").write_bytes(before["manager-runtime.sqlite-wal"])
    connection = sqlite3.connect(verification)
    try:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone() == (1,)
    finally:
        connection.close()
    assert {p.name: p.read_bytes() for p in manager.iterdir()} == before


@pytest.mark.parametrize("object_kind", ["filtered_view", "trigger", "sqliteXshadow"])
def test_closed_state_rejects_non_initial_database_objects(tmp_path, object_kind):
    state = tmp_path / "state"
    manager = state / "manager"
    manager.mkdir(parents=True)
    path = manager / "manager-runtime.sqlite"
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE events(revision INTEGER PRIMARY KEY,raw BLOB,sha256 TEXT)")
        connection.execute("PRAGMA user_version=1")
        if object_kind == "filtered_view":
            connection.execute("ALTER TABLE events RENAME TO hidden_events")
            connection.execute("INSERT INTO hidden_events VALUES (1,'committed','fixture')")
            connection.execute("CREATE VIEW events AS SELECT * FROM hidden_events WHERE 0")
        elif object_kind == "trigger":
            connection.execute(
                "CREATE TRIGGER no_insert BEFORE INSERT ON events BEGIN SELECT RAISE(IGNORE); END"
            )
        else:
            connection.execute("CREATE TABLE sqliteXshadow(payload TEXT)")
            connection.execute("INSERT INTO sqliteXshadow VALUES ('unexpected')")
        connection.commit()
    finally:
        connection.close()
    before = path.read_bytes()
    with pytest.raises(AssertionError, match="object schema"):
        gate.closed_initial_state(state)
    assert path.read_bytes() == before


@pytest.mark.skipif(os.name == "nt", reason="actual non-Windows refusal check")
def test_real_non_windows_CLI_never_claims_native_execution(tmp_path):
    root, sha = authored_carrier(tmp_path)
    forbidden = tmp_path / "unrelated-checkout"
    forbidden.mkdir()
    output = tmp_path / "actual-refusal"
    environment = dict(os.environ)
    environment.pop("MAPLE_DRIVER_EXIT_OBSERVATION", None)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            str(Path(gate.__file__).absolute()),
            "--carrier",
            str(root),
            "--manifest-sha256",
            sha,
            "--forbid-checkout",
            str(forbidden),
            "--output",
            str(output),
        ],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    report = json.loads((output / "private-carrier-entry-report.json").read_bytes())
    assert report["passed"] is False and report["actual_windows"] is False
    assert report["ready_for_user_acceptance"] is False
    assert "requires actual Windows" in report["error"]["detail"]
    assert not (output / "temporary").exists()
    assert not (root / gate.LOCATION).exists()
