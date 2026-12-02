"""Verification cost with real receipts, SQLite, and an instrumented native read."""

import ctypes
import hashlib
import os
import sqlite3
from contextlib import closing
from ctypes import wintypes
from types import SimpleNamespace

import pytest
from test_player_manager_programs import fresh
from test_player_manager_programs import programs as programs


def test_removed_status_uses_one_history_snapshot_and_rechecks_each_event(
    programs, tmp_path, monkeypatch
):
    _, release, bundle, _, _, inventory = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(bundle, release)
    op = "b" * 32
    result = programs.remove_programs(bundle, release, expected_plan=plan, operation_id=op)
    assert result["state"] == "removed" and result["events"] == len(inventory["entries"])
    events = sorted((bundle / programs.REMOVALS / op / "events").iterdir())
    assert len(events) == result["events"] > 5

    connections = []
    connect = sqlite3.connect

    def counted(*args, **kwargs):
        db = connect(*args, **kwargs)
        statements = []
        db.set_trace_callback(statements.append)
        connections.append(statements)
        return db

    monkeypatch.setattr(sqlite3, "connect", counted)
    assert programs.program_status(bundle, release)["state"] == "removed"
    history_reads = [
        statements
        for statements in connections
        if any("program-removals/" in sql or "FROM operations ORDER" in sql for sql in statements)
    ]
    assert len(history_reads) == 1
    events[len(events) // 2].write_bytes(b'{"changed":"after first status"}')
    assert programs.program_status(bundle, release)["state"] == "invalid"


def test_committed_change_during_history_replay_invalidates_snapshot(
    programs, tmp_path, monkeypatch
):
    _, release, bundle, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(bundle, release)
    op = "b" * 32
    programs.remove_programs(bundle, release, expected_plan=plan, operation_id=op)
    read = programs._read
    event = bundle / programs.REMOVALS / op / "events" / "000001.json"
    registered_name = event.relative_to(bundle).as_posix()
    changed = False

    with closing(sqlite3.connect(bundle / programs.DATABASE)) as writer:
        # SQLite permits a separate writer to commit while the read-only
        # connection is still walking the earlier snapshot in WAL mode.
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"

        def change_registration(path, *args):
            nonlocal changed
            raw = read(path, *args)
            if path == event and not changed:
                writer.execute("UPDATE records SET sha=? WHERE name=?", ("0" * 64, registered_name))
                writer.commit()
                changed = True
            return raw

        monkeypatch.setattr(programs, "_read", change_registration)
        state = programs.program_status(bundle, release)
        assert changed
        assert state["state"] == "invalid" and not state["can_remove"]
        assert programs.program_status(bundle, release)["state"] == "invalid"


@pytest.mark.parametrize(
    "raw",
    [b"", b"small owned receipt", b"x" * (1024 * 1024 + 7)],
    ids=["empty", "small", "multi_chunk"],
)
def test_native_digest_buffer_follows_held_size_and_detects_growth(programs, raw):
    requests = []
    remaining = raw

    def read_file(handle, buffer, size, count, overlapped):
        nonlocal remaining
        requests.append(size)
        chunk, remaining = remaining[:size], remaining[size:]
        ctypes.memmove(buffer, chunk, len(chunk))
        ctypes.cast(count, ctypes.POINTER(wintypes.DWORD))[0] = len(chunk)
        return 1

    api = programs._Windows.__new__(programs._Windows)
    api.api = SimpleNamespace(ReadFile=read_file)
    assert api.digest(123, len(raw)) == (hashlib.sha256(raw).hexdigest(), len(raw))
    assert max(requests) <= min(len(raw) + 1, 1024 * 1024)
    remaining = raw + b"!"
    with pytest.raises(ValueError, match="budget"):
        api.digest(123, len(raw))


@pytest.mark.skipif(os.name != "nt", reason="Uses the native Win32 binding definitions")
def test_windows_maintenance_reuses_types_and_api_without_reusing_handles(programs, tmp_path):
    first, second = programs._Windows(), programs._Windows()
    assert first.api is second.api
    assert first.info_type is second.info_type and first.id_type is second.id_type
    example = tmp_path / "real-file.txt"
    example.write_bytes(b"receipt")
    handles = [first.open(example), second.open(example)]
    try:
        assert handles[0] != handles[1]
        assert first.facts(handles[0], directory=False) == second.facts(handles[1], directory=False)
    finally:
        for handle in handles:
            first.close(handle)


def test_status_verifies_each_registered_archive_once_and_detects_later_damage(
    programs, tmp_path, monkeypatch
):
    import manager_storage
    import version_manager
    from test_player_manager_storage import bundle as authored_bundle

    source, digest = authored_bundle(tmp_path)
    manager = version_manager.VersionManager(tmp_path / "manager")
    try:
        releases = [
            manager.storage.import_release(source, digest, new_installation_attempt=i > 0)
            for i in range(4)
        ]
        read = manager_storage._read
        seen = []

        def measure(path, maximum):
            if path.name in {"archive.zip", "receipt.json"}:
                seen.append(path)
            return read(path, maximum)

        monkeypatch.setattr(manager_storage, "_read", measure)
        result = manager.status()["releases"]
        assert {row["release_id"] for row in result} == {row["release_id"] for row in releases}
        assert all(row["integrity_state"] == "valid" for row in result)
        assert sum(path.name == "receipt.json" for path in seen) == 2 * len(releases)
        assert sum(path.name == "archive.zip" for path in seen) == len(releases)

        changed = releases[1]["release_id"]
        (manager.root / "releases" / changed / "archive.zip").write_bytes(b"changed archive")
        checked = {row["release_id"]: row for row in manager.status()["releases"]}
        assert checked[changed]["integrity_state"] == "invalid"
        assert not checked[changed]["can_remove_program"]
        assert all(
            checked[r["release_id"]]["integrity_state"] == "valid"
            for r in releases
            if r["release_id"] != changed
        )

        # Registration data observed by list_releases() is only a fallback for
        # display. An intervening on-disk alteration cannot qualify a release.
        list_releases = manager.storage.list_releases
        altered = releases[2]["release_id"]

        def list_then_change_receipt():
            rows = list_releases()
            (manager.root / "releases" / altered / "receipt.json").write_bytes(b"changed receipt")
            return rows

        monkeypatch.setattr(manager.storage, "list_releases", list_then_change_receipt)
        checked = {row["release_id"]: row for row in manager.status()["releases"]}
        assert checked[altered]["integrity_state"] == "invalid"
        assert checked[altered]["can_remove_program"] is False
        assert checked[releases[0]["release_id"]]["integrity_state"] == "valid"
    finally:
        manager.close()
