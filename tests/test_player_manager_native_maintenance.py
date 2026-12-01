"""Authored maintenance-artifact checks; no GUI, installation or deletion claim."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path

from scripts import verify_player_version_manager_native as driver


def test_complete_per_entry_removal_records_and_wal_survive_temporary_tree(tmp_path):
    """A real per-file journal exceeds the former 4096-artifact capture ceiling."""
    output = tmp_path / "outside-evidence"
    output.mkdir()
    release_id, operation_id = "a" * 32, "b" * 32
    prefix = f"releases/{release_id}/bundle"
    expected: dict[str, bytes] = {
        f"releases/{release_id}/receipt.json": b'{"scope":"authored-maintenance-evidence"}\n',
        f"{prefix}/manifest.json": b'{"scope":"authored-manifest"}\n',
        f"{prefix}/program-installation-claim.json": b'{ "scope": "authored-claim" }\n',
        f"{prefix}/program-ownership.json": b'{ "scope": "authored-ownership" }\n',
        f"{prefix}/program-removals/{operation_id}/started.json": b'{ "state": "started" }\n',
        f"{prefix}/program-removals/{operation_id}/result.json": b'{ "state": "partial" }\n',
    }
    event_bytes = []
    for number in range(4100):
        raw = (
            f'{{ "scope": "authored-per-entry-record", "sequence": {number}, '
            f'"state": "{"failed" if number == 4099 else "removed"}" }}\n'
        ).encode()
        event_bytes.append(raw)
        expected[f"{prefix}/program-removals/{operation_id}/events/{number:06d}.json"] = raw
    with tempfile.TemporaryDirectory(dir=tmp_path, prefix="authored-maintenance-") as temporary:
        root = Path(temporary)
        for name, raw in expected.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        excluded = root / prefix / ".venv/do-not-retain.json"
        excluded.parent.mkdir()
        excluded.write_bytes(b'{"not":"evidence"}')
        with ExitStack() as stack:
            databases = [
                stack.enter_context(closing(sqlite3.connect(root / name)))
                for name in (
                    "manager.sqlite",
                    "manager-runtime.sqlite",
                    f"{prefix}/program-maintenance.sqlite",
                )
            ]
            for database in databases:
                database.execute("PRAGMA journal_mode=WAL")
                database.execute("PRAGMA wal_autocheckpoint=0")
            registry, runtime, maintenance = databases
            registry.execute("CREATE TABLE entries(kind TEXT,id TEXT)")
            registry.execute("INSERT INTO entries VALUES('releases',?)", (release_id,))
            runtime.execute("CREATE TABLE events(revision INTEGER PRIMARY KEY,raw BLOB)")
            runtime.execute("INSERT INTO events VALUES(1,?)", (b"authored manager phase",))
            maintenance.execute("CREATE TABLE events(sequence INTEGER PRIMARY KEY,raw BLOB)")
            maintenance.executemany("INSERT INTO events VALUES(?,?)", enumerate(event_bytes))
            for database in databases:
                database.commit()
            maintenance.execute("INSERT INTO events VALUES(5000,?)", (b"uncommitted excluded",))
            receipt = driver.preserve_manager_evidence(
                root,
                output,
                required_paths=(f"{prefix}/program-maintenance.sqlite",),
                capture_state="authored_partial_program_removal_with_committed_wal",
            )
            assert receipt["complete"] and not receipt["artifact_errors"]
            maintenance.rollback()
    assert not root.exists()
    index_raw = (output / receipt["index_path"]).read_bytes()
    assert hashlib.sha256(index_raw).hexdigest() == receipt["index_sha256"]
    index = json.loads(index_raw)
    rows = {row["source_path"]: row for row in index["files"]}
    assert set(rows) == {
        *expected,
        "manager.sqlite",
        "manager-runtime.sqlite",
        f"{prefix}/program-maintenance.sqlite",
    }
    for name, row in rows.items():
        raw = (output / row["artifact_path"]).read_bytes()
        assert len(raw) == row["bytes"] and hashlib.sha256(raw).hexdigest() == row["sha256"]
        if name in expected:
            assert raw == expected[name]
            assert row["method"] == "original_bytes"
        else:
            assert row["method"] == "sqlite_consistent_backup"
    with closing(
        sqlite3.connect(output / rows[f"{prefix}/program-maintenance.sqlite"]["artifact_path"])
    ) as saved:
        assert saved.execute("SELECT raw FROM events ORDER BY sequence").fetchall() == [
            (raw,) for raw in event_bytes
        ]
        assert saved.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert all(".venv" not in name for name in rows)
