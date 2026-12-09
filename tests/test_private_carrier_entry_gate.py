"""Passive boundary checks; these never stand in for the real Windows gate."""

import io
import json
import os
import sqlite3
import subprocess
import sys
import tracemalloc
from contextlib import closing
from pathlib import Path, PureWindowsPath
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


def test_system_CMD_file_boundary_accepts_real_hardlink_but_private_reads_stay_strict(tmp_path):
    # This exercises the file layer using inert bytes, not the Win32 API or CMD.
    command, alias = tmp_path / "cmd.exe", tmp_path / "component-copy"
    command.write_bytes(b"AUTHORED NONEXECUTABLE SYSTEM FILE FIXTURE")
    os.link(command, alias)
    assert command.stat().st_nlink == alias.stat().st_nlink == 2
    record = {}
    with gate.held_system_command(command, record):
        assert record["before"]["nlink"] == record["held_before"]["nlink"] == 2
        assert record["unchanged"] is False
    assert record["before"] == record["after"]
    assert record["held_before"] == record["held_after"]
    assert record["unchanged"] is True
    for path in (command, alias):
        with pytest.raises(AssertionError, match="private"):
            gate.plain(path)
        with pytest.raises(AssertionError, match="private"):
            gate.read(path)
    with pytest.raises(AssertionError, match="fixed absolute cmd.exe"):
        with gate.held_system_command(alias, {}):
            pytest.fail("a different hardlinked leaf cannot use the CMD file exception")


def test_system_command_is_anchored_to_API_directory_with_Windows_case_semantics():
    environment = {"SystemRoot": r"C:\WINDOWS", "COMSPEC": r"C:\WINDOWS\SYSTEM32\CMD.EXE"}
    assert gate.system_command_path(r"C:\Windows\System32", environment) == PureWindowsPath(
        r"C:\Windows\System32\cmd.exe"
    )


@pytest.mark.parametrize(
    "value",
    [
        "cmd.exe",
        r"C:Windows\System32\cmd.exe",
        r"\Windows\System32\cmd.exe",
        r"C:\Windows\System32\..\cmd.exe",
        r"C:\Windows\.\System32\cmd.exe",
        r"C:\Windows\\System32\cmd.exe",
        r"C:\Windows\System32\cmd.exe ",
        r"C:\Windows\System32\cmd.exe:stream",
        r"\\server\share\cmd.exe",
        r"\\?\C:\Windows\System32\cmd.exe",
        "C:\\Windows\\System32\\cmd.exe\0extra",
        r"C:\elsewhere\cmd.exe",
        r"C:\Windows\System32\other.exe",
    ],
)
def test_system_command_rejects_non_system_or_ambiguous_COMSPEC(value):
    with pytest.raises(AssertionError):
        gate.system_command_path(
            r"C:\Windows\System32", {"SYSTEMROOT": r"C:\Windows", "COMSPEC": value}
        )


@pytest.mark.parametrize(
    "environment",
    [
        {"SYSTEMROOT": r"C:\elsewhere", "COMSPEC": r"C:\Windows\System32\cmd.exe"},
        {"SYSTEMROOT": r"C:\Windows"},
        {
            "SYSTEMROOT": r"C:\Windows",
            "COMSPEC": r"C:\Windows\System32\cmd.exe",
            "ComSpec": r"C:\elsewhere\cmd.exe",
        },
    ],
)
def test_system_command_rejects_missing_ambiguous_or_unanchored_environment(environment):
    with pytest.raises(AssertionError):
        gate.system_command_path(r"C:\Windows\System32", environment)


@pytest.mark.parametrize("kind", ["directory", "empty", "missing", "file_parent"])
def test_system_command_file_layer_rejects_invalid_actual_files(tmp_path, kind):
    parent = tmp_path / "system"
    if kind == "file_parent":
        parent.write_bytes(b"not a directory")
    else:
        parent.mkdir()
    command = parent / "cmd.exe"
    if kind == "directory":
        command.mkdir()
    elif kind == "empty":
        command.touch()
    with pytest.raises((AssertionError, FileNotFoundError, NotADirectoryError)):
        with gate.held_system_command(command, {}):
            pytest.fail("invalid system command reached process creation")


@pytest.mark.parametrize("linked_parent", [False, True])
def test_system_command_rejects_real_leaf_and_ancestor_symlinks(tmp_path, linked_parent):
    real = tmp_path / "real"
    real.mkdir()
    (real / "cmd.exe").write_bytes(b"AUTHORED INERT BYTES")
    link = tmp_path / ("linked-system" if linked_parent else "cmd.exe")
    try:
        link.symlink_to(
            real if linked_parent else real / "cmd.exe", target_is_directory=linked_parent
        )
    except OSError as error:
        pytest.skip("test filesystem cannot create a symlink: " + str(error))
    with pytest.raises(AssertionError, match="link/reparse"):
        with gate.held_system_command(link / "cmd.exe" if linked_parent else link, {}):
            pytest.fail("linked system command reached process creation")


@pytest.mark.parametrize("reparse_parent", [False, True])
def test_system_command_rejects_authored_reparse_attribute(tmp_path, monkeypatch, reparse_parent):
    command = tmp_path / "cmd.exe"
    command.write_bytes(b"AUTHORED INERT BYTES")
    selected = tmp_path if reparse_parent else command
    original = Path.lstat

    def reparse(self):
        actual = original(self)
        if self != selected:
            return actual
        values = {name: getattr(actual, name) for name in dir(actual) if name.startswith("st_")}
        values["st_file_attributes"] = getattr(actual, "st_file_attributes", 0) | 0x400
        return SimpleNamespace(**values)

    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(AssertionError, match="link/reparse"):
        with gate.held_system_command(command, {}):
            pytest.fail("authored reparse metadata reached process creation")


def test_system_command_rejects_real_replacement_between_stat_and_open(tmp_path, monkeypatch):
    command, replacement = tmp_path / "cmd.exe", tmp_path / "replacement"
    command.write_bytes(b"SAME INERT BYTES")
    replacement.write_bytes(command.read_bytes())
    before = command.stat()
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    original = Path.open

    def replace_before_open(self, mode="r", *args, **kwargs):
        if self == command and mode == "rb":
            os.replace(replacement, command)
        return original(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replace_before_open)
    record = {}
    with pytest.raises(AssertionError, match="opened system command changed"):
        with gate.held_system_command(command, record):
            pytest.fail("replaced command reached process creation")
    assert record["before"]["inode"] != record["held_before"]["inode"]
    assert record["unchanged"] is False


@pytest.mark.parametrize("change", ["bytes", "new_hardlink"])
def test_system_command_rejects_actual_change_while_held(tmp_path, change):
    command = tmp_path / "cmd.exe"
    command.write_bytes(b"AUTHORED INERT BYTES")
    record = {}
    with pytest.raises(AssertionError, match="changed during process creation"):
        with gate.held_system_command(command, record):
            if change == "bytes":
                command.write_bytes(b"ACTUALLY DIFFERENT INERT BYTES")
            else:
                os.link(command, tmp_path / "new-component-link")
    assert record["unchanged"] is False
    assert record["before"] != record["after"]
    if change == "new_hardlink":
        assert record["before"]["nlink"] == 1 and record["after"]["nlink"] == 2


def test_system_command_post_check_failure_preserves_original_launch_error(tmp_path):
    command = tmp_path / "cmd.exe"
    command.write_bytes(b"AUTHORED INERT BYTES")
    original = OSError("authored Popen failure; no process was started")
    record = {}
    with pytest.raises(OSError) as observed:
        with gate.held_system_command(command, record):
            command.write_bytes(b"changed bytes")
            raise original
    assert observed.value is original
    assert "changed during process creation" in record["verification_error"]
    assert any("post-launch verification" in note for note in original.__notes__)
    assert record["unchanged"] is False


def test_system_command_close_error_preserves_original_launch_error(tmp_path, monkeypatch):
    command = tmp_path / "cmd.exe"
    command.write_bytes(b"AUTHORED INERT BYTES")
    original_open = Path.open
    opened = []

    class FailingClose:
        def __init__(self, held):
            self.held = held

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

        def fileno(self):
            return self.held.fileno()

        def close(self):
            self.held.close()
            raise OSError("authored file close failure after actual close")

    def open_command(self, mode="r", *args, **kwargs):
        held = original_open(self, mode, *args, **kwargs)
        if self == command and mode == "rb":
            opened.append(held)
            return FailingClose(held)
        return held

    monkeypatch.setattr(Path, "open", open_command)
    original = OSError("authored Popen failure; no process was started")
    record = {}
    with pytest.raises(OSError) as observed:
        with gate.held_system_command(command, record):
            raise original
    assert observed.value is original
    assert opened[0].closed
    assert "authored file close failure" in record["close_error"]
    assert any("file close" in note for note in original.__notes__)


@pytest.mark.parametrize("change_during_constructor", [False, True])
def test_start_retains_constructor_result_and_records_CMD_file_boundary(
    tmp_path, monkeypatch, change_during_constructor
):
    # An inert Popen stand-in checks ordering/retention only, never native success.
    command = tmp_path / "cmd.exe"
    command.write_bytes(b"AUTHORED INERT BYTES")
    pure_binding = gate.system_command_path
    environment = {"SYSTEMROOT": r"C:\Windows", "COMSPEC": r"C:\Windows\System32\cmd.exe"}

    def fixture_binding(directory, selected):
        assert pure_binding(directory, selected) == PureWindowsPath(environment["COMSPEC"])
        return command

    monkeypatch.setattr(gate, "system_command_path", fixture_binding)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    held = SimpleNamespace(pid=123, _handle=456, stdin=io.BytesIO())
    native = SimpleNamespace(
        system_directory=lambda: r"C:\Windows\System32",
        identity=lambda handle: {"pid": 123, "executable": str(command), "created_filetime": 789},
    )
    entry = gate.EntryProcess(native, tmp_path, tmp_path, "authored")

    def constructor(*args, **kwargs):
        assert entry.record["system_command_file"]["unchanged"] is False
        assert kwargs["executable"] == str(command) and kwargs["shell"] is False
        assert kwargs["env"] is environment and kwargs["cwd"] == tmp_path
        if change_during_constructor:
            command.write_bytes(b"changed during authored constructor")
        return held

    monkeypatch.setattr(subprocess, "Popen", constructor)
    try:
        if change_during_constructor:
            with pytest.raises(AssertionError, match="changed during process creation"):
                entry.start(environment)
            assert held.stdin.getvalue() == b""
        else:
            entry.start(environment)
            assert held.stdin.getvalue() == b"\r\n"
        assert entry.process is held
        assert entry.record["system_command_file"]["unchanged"] is not change_during_constructor
        assert entry.record["passed"] is False
    finally:
        entry.stdout.close()
        entry.stderr.close()


@pytest.mark.parametrize("result", ["valid", "zero", "capacity", "oversize", "short", "relative"])
def test_system_directory_API_response_is_bounded_without_running_Win32(result):
    native = object.__new__(gate.Windows)

    def check(success, label):
        if not success:
            raise OSError("authored Win32 failure: " + label)

    def query(buffer, capacity):
        assert capacity == len(buffer) == 32768
        buffer.value = "relative" if result == "relative" else r"C:\Windows\System32"
        return {
            "zero": 0,
            "capacity": capacity,
            "oversize": capacity + 1,
            "short": 2,
        }.get(result, len(buffer.value))

    native.check = check
    native.kernel = SimpleNamespace(GetSystemDirectoryW=query)
    if result == "valid":
        assert native.system_directory() == r"C:\Windows\System32"
    else:
        with pytest.raises((AssertionError, OSError)):
            native.system_directory()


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


@pytest.mark.parametrize("altered", [False, True])
def test_damage_exercise_keeps_original_and_checks_state_before_repair(tmp_path, altered):
    profile = tmp_path / "generated profile"
    state = profile / "bound"
    manager = state / "manager"
    manager.mkdir(parents=True)
    (manager / "empty-directory").mkdir()
    for name in ("manager.sqlite", "manager-runtime.sqlite"):
        with closing(sqlite3.connect(manager / name)) as db, db:
            db.execute("CREATE TABLE saved(value TEXT)")
            db.execute("INSERT INTO saved VALUES (?)", (name,))
    baseline = gate.inventory(profile)
    original_registry = (manager / "manager.sqlite").stat()
    evidence = tmp_path / "gate evidence"
    evidence.mkdir()
    seen = []

    def inspect(label, name):
        seen.append(label)
        assert gate.inventory(evidence / "profile-files") == baseline
        if name is None:
            assert gate.inventory(profile) == baseline
            return
        path = manager / name
        if label.startswith("missing"):
            assert not path.exists()
        else:
            assert path.is_file() and path.read_bytes() == b""
        if altered:
            (manager / "other.txt").write_bytes(b"unexpected state")

    if altered:
        with pytest.raises(AssertionError, match="rejected entry modified"):
            gate.exercise_damaged_profile_copy(profile, state, evidence, baseline, inspect)
        assert seen == ["missing-manager.sqlite"]
        assert not (manager / "manager.sqlite").exists()
        assert (manager / "other.txt").read_bytes() == b"unexpected state"
    else:
        gate.exercise_damaged_profile_copy(profile, state, evidence, baseline, inspect)
        assert seen == [
            "missing-manager.sqlite",
            "empty-manager.sqlite",
            "missing-manager-runtime.sqlite",
            "empty-manager-runtime.sqlite",
            "restored-profile",
        ]
        assert gate.inventory(profile) == baseline
    assert gate.inventory(evidence / "profile-files") == baseline
    retained = evidence / "profile-files/bound/manager/manager.sqlite"
    assert os.path.samestat(retained.stat(), original_registry)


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


def authored_window_observer(tmp_path, monkeypatch, *, blocked=None):
    """A clocked first-Map race; this does not execute any Win32 API."""
    clock = [0.0]
    monkeypatch.setattr(gate.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        gate.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    early, fitted = [44, 51, 1024, 768], [44, 11, 1024, 728]

    def windows(child):
        if blocked == "missing":
            return []
        return [
            {
                "hwnd": 123,
                "title": gate.TITLE,
                "class": "TkTopLevel",
                "rect": early if clock[0] < 0.2 or blocked == "outside" else fitted,
            }
        ]

    def readiness(child, window, *, timeout_ms):
        assert 1 <= timeout_ms <= 100
        inside = window["rect"] == fitted
        return {
            "window": window,
            "geometry": {
                "frame": window["rect"],
                "frame_inside_work_area": inside,
                "client_inside_work_area": inside,
                "work_area": [0, 0, 1024, 728],
            },
            "message_loop_responsive": clock[0] >= 0.4 and blocked != "unresponsive",
            "pending_frame_paint": clock[0] < 0.5 or blocked == "painting",
            "same_window_after_observation": blocked != "moving",
        }

    native = SimpleNamespace(exited=lambda _: False, windows=windows, readiness=readiness)
    entry = gate.EntryProcess(native, tmp_path, tmp_path, "authored-window-readiness")
    entry.child = {"handle": 12, "identity": {"pid": 34}}
    entry.record["started_monotonic"] = 0.0
    return entry, clock, early, fitted


def test_first_title_before_map_fit_and_paint_is_not_accepted_as_capture_ready(
    tmp_path, monkeypatch
):
    entry, clock, early, fitted = authored_window_observer(tmp_path, monkeypatch)
    try:
        window = entry.window(gate.TITLE)
        assert window["rect"] == fitted and clock[0] >= 0.8
        evidence = entry.record["window_readiness"]
        assert evidence["first"]["window"]["rect"] == early
        assert evidence["last"]["pending_frame_paint"] is False
        assert evidence["last"]["message_loop_responsive"] is True
        assert evidence["stable_samples"] >= 3 and evidence["stable_for_seconds"] >= 0.3
        assert entry.record["windows"] == [window]
        assert entry.record["passed"] is False  # A ready frame is not a passed entry gate.
    finally:
        entry.stdout.close()
        entry.stderr.close()


def test_final_readiness_probe_cannot_qualify_after_the_window_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "WINDOW_SECONDS", 1.0)
    entry, clock, _, _ = authored_window_observer(tmp_path, monkeypatch)
    original = entry.native.readiness

    def late_probe(*args, **kwargs):
        observed = original(*args, **kwargs)
        if clock[0] >= 0.8:
            clock[0] = 1.001
        return observed

    entry.native.readiness = late_probe
    try:
        with pytest.raises(TimeoutError):
            entry.window(gate.TITLE)
        assert entry.record["window_readiness"]["stable_samples"] >= 3
        assert entry.record["window_readiness"]["stable_for_seconds"] >= 0.3
        assert entry.record["windows"] == []
    finally:
        entry.stdout.close()
        entry.stderr.close()


@pytest.mark.parametrize("failure", ["child_exit", "geometry", "moved", "identity"])
def test_capture_failure_preserves_original_png_and_after_error_before_raising(tmp_path, failure):
    original = OSError("authored loss of owned window")
    before = {"frame": [44, 11, 1024, 728], "owner_pid": 123}
    window = {"hwnd": 456, "title": gate.TITLE, "rect": before["frame"]}
    native = object.__new__(gate.Windows)

    def windows(_):
        if failure == "child_exit":
            raise original
        return [] if failure == "identity" else [window]

    def geometry(*args):
        if failure == "geometry":
            raise original
        return {**before, "frame": [44, 51, 1024, 768]} if failure == "moved" else before

    native.windows, native.geometry = windows, geometry
    png = b"authored inert PNG stand-in; this check does not capture a desktop"
    output = tmp_path / "original.png"
    output.write_bytes(png)
    with pytest.raises((OSError, AssertionError)) as observed:
        native.capture_receipt({}, window, output, before, png)
    record = json.loads(output.with_suffix(".geometry.json").read_bytes())
    assert output.read_bytes() == png
    assert record["before"] == before and record["png"]["sha256"] == gate.digest(png)
    if failure in {"child_exit", "geometry"}:
        assert observed.value is original
        assert record["after_capture_error"]["type"] == "OSError" and record["after"] is None
        assert (record["windows_after"] is None) is (failure == "child_exit")
    else:
        assert record["after_capture_error"] is None
        assert record["geometry_stable_during_capture"] is (failure != "moved")
        assert record["same_window_after_capture"] is (failure != "identity")


@pytest.mark.parametrize("blocked", ["missing", "outside", "unresponsive", "painting", "moving"])
def test_window_never_ready_retains_failure_within_original_window_deadline(
    tmp_path, monkeypatch, blocked
):
    # The test clock shortens wall time only; the production deadline remains 300 s.
    monkeypatch.setattr(gate, "WINDOW_SECONDS", 1.0)
    entry, clock, _, _ = authored_window_observer(tmp_path, monkeypatch, blocked=blocked)
    try:
        with pytest.raises(TimeoutError, match="not ready before the deadline"):
            entry.window(gate.TITLE)
        assert 1.0 <= clock[0] < 1.1
        assert entry.record["windows"] == [] and entry.record["passed"] is False
        assert entry.record["terminate_used"] is entry.record["kill_used"] is False
        if blocked != "missing":
            assert entry.record["window_readiness"]["last"] is not None
    finally:
        entry.stdout.close()
        entry.stderr.close()
