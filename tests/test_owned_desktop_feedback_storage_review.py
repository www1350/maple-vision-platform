"""Independent real-SQLite copy/restore checks for authored saved feedback.

The existing controlled loop supplies a genuinely verifiable authored seal.
Feedback preparation, pixel/JSON output, ZIP storage and SQLite backup are real.
No installed release, native desktop, recording or user acceptance is qualified.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from test_owned_desktop_feedback_review import (
    _export,
    _no_active_calls,
    _png,
    _prepare,
    _preview,
    _selection,
    _snapshot,
)
from test_owned_desktop_feedback_review import feedback_host as feedback_host
from test_player_manager_storage import activate as activate_fixture
from test_player_manager_storage import installed as installed_fixture
from test_player_manager_storage import storage_module as storage_module

from maple_vision.owned_desktop_feedback_workbench import OwnedDesktopFeedbackWorkbench
from maple_vision.owned_desktop_workbench import OwnedDesktopWorkbench
from maple_vision.workbench import Workbench

_DATABASE = "owned-desktop-feedback/feedback.sqlite3"


def _close_host(host):
    manager, desktop, feedback, _ = host
    assert feedback.close(wait=True) == {"closed": True, "job_running": False}
    assert desktop.close() == {"closed": True, "job_running": False}
    manager.close()


def _rows(path, *, immutable=False):
    uri = path.as_uri() + ("?immutable=1" if immutable else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        assert connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        return connection.execute(
            "SELECT id,receipt,receipt_sha256 FROM feedback_sessions ORDER BY id"
        ).fetchall()


@contextmanager
def _reopened(root):
    def forbidden_loop(_output):
        raise AssertionError("snapshot reopening must not start another practice")

    manager = Workbench(root)
    desktop = OwnedDesktopWorkbench(manager, loop_factory=forbidden_loop)
    feedback = OwnedDesktopFeedbackWorkbench(manager, desktop)
    try:
        yield desktop, feedback
    finally:
        feedback.close(wait=True)
        desktop.close()
        manager.close()


@pytest.fixture
def closed_export(feedback_host):
    manager, desktop, feedback, _ = feedback_host
    identity, inventory = _prepare(feedback_host)
    sources = {
        row["source_id"]: feedback.read_source(identity, row["source_id"], row["sha256"])[0]
        for row in inventory["sources"]
        if row["kind"] == "png"
    }
    review_source = next(row for row in inventory["sources"] if row["kind"] == "json")
    detail = feedback.source_detail(identity, review_source["source_id"], review_source["sha256"])
    unknown = next(
        row for row in detail["fields"] if row["selectable"] and row.get("value") == "UNKNOWN"
    )
    preview = _preview(
        feedback,
        identity,
        inventory,
        [
            {
                **_selection(_png(inventory)),
                "rectangles": [{"x": 0, "y": 0, "width": 8, "height": 6}],
            },
            _selection(_png(inventory, 3)),
            {
                **_selection(review_source),
                "json_fields": [{"line": unknown["line"], "pointer": unknown["pointer"]}],
            },
        ],
    )
    exported = _export(feedback, identity, preview)
    archive, media = feedback.read_export(identity, exported["export_id"])
    assert media == "application/zip"
    assert hashlib.sha256(archive).hexdigest() == exported["sha256"]
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        context = json.loads(bundle.read("manifest.json"))["context"]
        assert context["owned_desktop"]["cast_effect_statuses"] == ["UNKNOWN"]
        assert context["owned_desktop"]["omitted_frame_sequences"] == [1, 2]
        assert context["is_execution_attempt"] is False
        assert b"UNKNOWN" in b"\n".join(
            bundle.read(name) for name in bundle.namelist() if name.endswith(".json")
        )
    review = desktop.review(identity)
    _close_host(feedback_host)
    return {
        "root": manager.root,
        "id": identity,
        "inventory": inventory,
        "sources": sources,
        "review_detail": detail,
        "review": review,
        "preview": preview,
        "export": exported,
        "zip": archive,
        "rows": _rows(manager.root / _DATABASE),
    }


def test_real_export_survives_backup_snapshot_restore_and_independent_new_writes(
    closed_export, storage_module, tmp_path, monkeypatch
):
    saved = closed_export
    source = saved["root"]
    before = _snapshot(source)
    _no_active_calls(monkeypatch)
    storage = storage_module.ManagerStorage(tmp_path / "manager")
    copied = storage.create_workspace(source)
    copied_root = storage.workspace_path(copied["workspace_id"])
    database = next(row for row in copied["sqlite"] if row["path"] == _DATABASE)
    assert database["user_version"] == 0 and database["rows"] == 1
    assert _rows(copied_root / _DATABASE) == saved["rows"]
    snapshot = storage.snapshot_workspace(copied["workspace_id"])
    frozen = storage.snapshot_path(snapshot["snapshot_id"])
    frozen_before = _snapshot(frozen)
    restored = storage.restore_snapshot(snapshot["snapshot_id"])
    target = storage.workspace_path(restored["workspace_id"])
    assert target != copied_root != frozen
    assert (target / _DATABASE).read_bytes() == (frozen / _DATABASE).read_bytes()
    assert not (target / _DATABASE).samefile(frozen / _DATABASE)
    # Only the storage activation seam uses this explicitly non-executable
    # installation fixture; no installed/native release is being qualified.
    release = installed_fixture(storage, tmp_path, label="authored-feedback-storage")
    activated = activate_fixture(storage, release, restored)
    assert activated["workspace_id"] == restored["workspace_id"]
    assert activated["release_id"] == release["release_id"]
    identity = saved["id"]
    with _reopened(target) as (desktop, feedback):
        assert feedback.get(identity) == saved["inventory"]
        assert desktop.review(identity) == saved["review"]
        assert desktop.review(identity)["cast_effect_statuses"] == ["UNKNOWN"]
        for row in saved["inventory"]["sources"]:
            if row["kind"] == "png":
                raw, _ = feedback.read_source(identity, row["source_id"], row["sha256"])
                assert raw == saved["sources"][row["source_id"]]
            else:
                detail = feedback.source_detail(identity, row["source_id"], row["sha256"])
                assert detail == saved["review_detail"]
        assert feedback.get_preview(identity, saved["preview"]["preview_id"]) == saved["preview"]
        assert feedback.read_export(identity, saved["export"]["export_id"])[0] == saved["zip"]
        newer = _preview(
            feedback, identity, saved["inventory"], [_selection(_png(saved["inventory"], 1))]
        )
        assert newer["preview_id"] != saved["preview"]["preview_id"]
        new_export = _export(feedback, identity, newer)
        assert feedback.read_export(identity, new_export["export_id"])[0] != saved["zip"]
        assert feedback.read_export(identity, saved["export"]["export_id"])[0] == saved["zip"]
    assert _snapshot(source) == before
    assert _snapshot(frozen) == frozen_before
    with _reopened(copied_root) as (_, original_copy):
        with pytest.raises(KeyError, match="unknown owned desktop feedback preview"):
            original_copy.get_preview(identity, newer["preview_id"])
        assert original_copy.read_export(identity, saved["export"]["export_id"])[0] == saved["zip"]


def test_backup_includes_real_prepared_session_committed_only_to_wal(
    feedback_host, storage_module, tmp_path, monkeypatch
):
    manager, _, feedback, _ = feedback_host
    first_id, first_inventory = _prepare(feedback_host)
    original_rows = _rows(feedback.database)
    assert len(original_rows) == 1
    with closing(sqlite3.connect(feedback.database)) as keeper:
        assert keeper.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        keeper.execute("PRAGMA wal_autocheckpoint=0")
        keeper.execute("BEGIN")
        assert keeper.execute("SELECT COUNT(*) FROM feedback_sessions").fetchone() == (1,)
        second_id, second_inventory = _prepare(feedback_host)
        expected = _rows(feedback.database)
        assert len(expected) == 2 and first_id != second_id
        # Immutable deliberately ignores WAL: this proves the second real
        # receipt is not already available by merely copying the main file.
        assert _rows(feedback.database, immutable=True) == original_rows
        assert Path(str(feedback.database) + "-wal").stat().st_size > 32
        _close_host(feedback_host)
        _no_active_calls(monkeypatch)
        storage = storage_module.ManagerStorage(tmp_path / "manager")
        copied = storage.create_workspace(manager.root)
        target = storage.workspace_path(copied["workspace_id"])
        assert _rows(target / _DATABASE) == expected
        receipt = next(row for row in copied["sqlite"] if row["path"] == _DATABASE)
        assert receipt["rows"] == 2 and receipt["user_version"] == 0
        copied_names = [
            path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()
        ]
        assert copied["files"] == len(copied_names)
        assert not any(name.startswith(_DATABASE + "-") for name in copied_names)
        for suffix in ("-wal", "-shm", "-journal"):
            assert not Path(str(target / _DATABASE) + suffix).exists()
        with _reopened(target) as (_, reopened):
            assert reopened.get(first_id) == first_inventory
            assert reopened.get(second_id) == second_inventory


def _mutate_database(source, mutation):
    database = source / _DATABASE
    if mutation == "unregistered_path":
        other = source / "unregistered" / "feedback.sqlite3"
        other.parent.mkdir()
        database.rename(other)
    else:
        with closing(sqlite3.connect(database)) as connection, connection:
            if mutation == "user_version":
                connection.execute("PRAGMA user_version=9")
            elif mutation == "extra_table":
                connection.execute("CREATE TABLE unexpected (id TEXT)")
            elif mutation == "trigger":
                connection.execute(
                    "CREATE TRIGGER unexpected AFTER UPDATE ON feedback_sessions "
                    "BEGIN SELECT 1; END"
                )
            elif mutation == "column":
                connection.execute("ALTER TABLE feedback_sessions ADD COLUMN unexpected TEXT")
            else:
                connection.execute("ALTER TABLE feedback_sessions RENAME TO saved_sessions")
                connection.execute(
                    "CREATE TABLE feedback_sessions (id TEXT PRIMARY KEY, "
                    "receipt TEXT NOT NULL UNIQUE, receipt_sha256 TEXT NOT NULL)"
                )
                connection.execute("INSERT INTO feedback_sessions SELECT * FROM saved_sessions")
                connection.execute("DROP TABLE saved_sessions")


@pytest.mark.parametrize(
    "mutation",
    ["unregistered_path", "user_version", "extra_table", "trigger", "column", "constraint"],
)
def test_only_exact_feedback_database_path_version_and_schema_can_copy_and_activate(
    closed_export, storage_module, tmp_path, mutation
):
    source = closed_export["root"]
    storage = storage_module.ManagerStorage(tmp_path / "manager")
    copied = storage.create_workspace(source)
    target = storage.workspace_path(copied["workspace_id"])
    release = installed_fixture(storage, tmp_path, label="authored-feedback-storage")
    _mutate_database(source, mutation)
    original = _snapshot(source)
    with pytest.raises(ValueError, match="Unknown"):
        storage.create_workspace(source)
    assert storage.list_workspaces() == [copied] and storage.list_snapshots() == []
    assert _snapshot(source) == original
    _mutate_database(target, mutation)
    changed_target = _snapshot(target)
    state = storage.state()
    with pytest.raises(ValueError, match="Unknown"):
        activate_fixture(storage, release, copied, state)
    assert storage.state() == state
    assert _snapshot(target) == changed_target


def test_changed_frozen_export_cannot_be_restored_or_silently_recreated(
    closed_export, storage_module, tmp_path
):
    saved = closed_export
    storage = storage_module.ManagerStorage(tmp_path / "manager")
    copied = storage.create_workspace(saved["root"])
    snapshot = storage.snapshot_workspace(copied["workspace_id"])
    frozen = storage.snapshot_path(snapshot["snapshot_id"])
    matches = [path for path in frozen.rglob("*.zip") if path.read_bytes() == saved["zip"]]
    assert len(matches) == 1
    changed = saved["zip"] + b"preserved changed snapshot bytes"
    matches[0].write_bytes(changed)
    before = storage.list_workspaces()
    with pytest.raises(ValueError, match="Fixed workspace bytes changed"):
        storage.restore_snapshot(snapshot["snapshot_id"])
    assert storage.list_workspaces() == before
    assert matches[0].read_bytes() == changed


def test_writer_after_feedback_backup_cannot_publish_inconsistent_workspace(
    closed_export, storage_module, tmp_path, monkeypatch
):
    source = closed_export["root"]
    original_copy = storage_module._database_copy
    changed = []

    def mutate_after_actual_backup(source_path, target_path, name):
        result = original_copy(source_path, target_path, name)
        if name == _DATABASE:
            with closing(sqlite3.connect(source_path)) as writer, writer:
                writer.execute("DELETE FROM feedback_sessions WHERE id=?", (closed_export["id"],))
            changed.append(name)
        return result

    monkeypatch.setattr(storage_module, "_database_copy", mutate_after_actual_backup)
    storage = storage_module.ManagerStorage(tmp_path / "manager")
    with pytest.raises(ValueError, match="writer changed"):
        storage.create_workspace(source)
    assert changed == [_DATABASE]
    assert storage.list_workspaces() == [] and storage.list_snapshots() == []
    assert _rows(source / _DATABASE) == []
