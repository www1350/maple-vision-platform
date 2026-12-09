"""Actual owner leases and D10 file copies; no native or user acceptance claims."""

import hashlib
import importlib.util
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from maple_vision import task_start
from maple_vision.task_start import TaskStartError, TaskStartStore
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import RunInput


def writer(manager):
    return TaskStartStore(
        manager.root,
        manager,
        validate_config=lambda value: RunInput.model_validate(value).model_dump(),
    )


def command(number, config=None, digest=None):
    return {
        "request_id": f"{number:032x}",
        "expected_preview_sha256": "0" * 64 if digest is None else digest,
        "config": {"kind": "run", "job": "missing-class", "max_steps": 2}
        if config is None
        else config,
        "role_label": None,
        "confirmed": True,
    }


def files(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def job_rows(workspace):
    with closing(
        sqlite3.connect((workspace / "sessions.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        return db.execute("SELECT * FROM jobs ORDER BY id").fetchall()


def owner_probe(workspace):
    with closing(sqlite3.connect(workspace / "owner.sqlite", timeout=0)) as db:
        db.execute("BEGIN EXCLUSIVE")
        db.rollback()


@pytest.fixture
def storage_module(monkeypatch):
    directory = Path(__file__).resolve().parents[1] / "scripts/player_preview"
    monkeypatch.syspath_prepend(str(directory))
    spec = importlib.util.spec_from_file_location(
        "task_start_manager_storage", directory / "manager_storage.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("checkpoint", ["request.json", "result.json", "committed.json"])
def test_owner_close_drains_each_publication_before_releasing_lease(
    tmp_path, monkeypatch, checkpoint
):
    manager = Workbench(tmp_path / "workspace")
    store = writer(manager)
    entered = threading.Event()
    release = threading.Event()
    original_write = store._write
    first = command(1)

    def pause_after_actual_publication(access, name, raw):
        original_write(access, name, raw)
        if name == f"start-{first['request_id']}.{checkpoint}":
            entered.set()
            assert release.wait(10), "the authored publication barrier was not released"

    monkeypatch.setattr(store, "_write", pause_after_actual_publication)
    close_future = None
    with ThreadPoolExecutor(max_workers=3) as pool:
        try:
            started = pool.submit(store.start, first)
            assert entered.wait(10)
            close_future = pool.submit(manager.close)
            assert store._closing.wait(10)
            assert not close_future.done()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                owner_probe(manager.root)
            late = pool.submit(store.start, command(2))
            assert not (store.directory / f"start-{command(2)['request_id']}.request.json").exists()
            release.set()
            record, created = started.result(timeout=10)
            close_future.result(timeout=10)
            with pytest.raises(TaskStartError) as caught:
                late.result(timeout=10)
            assert caught.value.code == "storage_unavailable"
            assert created and record["record_state"] == "complete"
            assert record["result"]["precheck"] == "rejected"
            assert record["result"]["job_id"] is None
            assert job_rows(manager.root) == []
            assert {p.name for p in store.directory.iterdir()} == {
                f"start-{first['request_id']}.{member}"
                for member in ("request.json", "result.json", "committed.json")
            }
            owner_probe(manager.root)
        finally:
            release.set()
            if close_future is None:
                manager.close()
            else:
                close_future.result(timeout=10)


def test_lost_actual_owner_lease_rejects_before_command_or_job_allocation(tmp_path, monkeypatch):
    manager = Workbench(tmp_path / "workspace")
    store = writer(manager)
    try:
        manager.guard.rollback()
        owner_probe(manager.root)
        before = files(manager.root)

        def forbidden_uuid():
            pytest.fail("a lost owner lease allocated a start job ID")

        monkeypatch.setattr(task_start, "uuid4", forbidden_uuid)
        with pytest.raises(TaskStartError) as caught:
            store.start(command(1))
        assert caught.value.code == "storage_unavailable"
        assert files(manager.root) == before
        assert not store.directory.exists()
        assert job_rows(manager.root) == []
    finally:
        manager.close()


def test_d10_retains_complete_and_all_partial_publications_without_replay(
    storage_module, tmp_path, monkeypatch
):
    manager = Workbench(tmp_path / "original")
    store = writer(manager)
    identities = []
    try:
        config = {"kind": "run", "job": "assassin", "max_steps": 2}
        preview = store.preview({"config": config, "role_label": None})
        assert preview["ready"] is True
        accepted_command = command(1, config, preview["preview_sha256"])
        accepted, created = store.start(accepted_command)
        assert created and accepted["result"]["dispatch"] == "accepted"
        identities.append(accepted_command["request_id"])
        rejected, created = store.start(command(2))
        assert created and rejected["result"]["precheck"] == "rejected"
        assert rejected["result"]["job_id"] is None
        identities.append(command(2)["request_id"])

        original_rename = task_start._DirectoryAccess.rename
        for number, member in enumerate(("request.json", "result.json", "committed.json"), 3):
            partial = command(number)
            target = f"start-{partial['request_id']}.{member}"

            def fail_this_publication(access, staged, name, *, target=target):
                if name == target:
                    assert staged == target + ".pending"
                    assert (store.directory / staged).read_bytes()
                    raise OSError("authored failure after fsync and before publication")
                return original_rename(access, staged, name)

            with monkeypatch.context() as patch:
                patch.setattr(task_start._DirectoryAccess, "rename", fail_this_publication)
                with pytest.raises(TaskStartError) as caught:
                    store.start(partial)
                assert caught.value.code == "storage_unavailable"
            assert (store.directory / (target + ".pending")).is_file()
            identities.append(partial["request_id"])
        (store.directory / "unattributed-original.pending").write_bytes(b"keep unknown\r\n\x00")
    finally:
        manager.close()

    source = manager.root
    reader = TaskStartStore(source)
    catalog = reader.catalog()
    records = {identity: reader.get(identity) for identity in identities}
    assert catalog["inventory"] | {"total_bytes": 0} == {
        "request_slots": 6,
        "known_requests": 5,
        "complete": 2,
        "incomplete": 3,
        "unknown_entries": 1,
        "total_bytes": 0,
    }
    assert records[identities[0]]["projection"]["job_binding"] == "matched"
    assert records[identities[0]]["projection"]["job"]["state"] == "finished"
    assert all(records[identity]["result"] is None for identity in identities[2:])
    original = files(source / "task-starts")
    original_jobs = job_rows(source)
    assert len(original_jobs) == 1
    assert catalog["inventory"]["total_bytes"] == sum(len(raw) for raw in original.values())

    storage = storage_module.ManagerStorage(tmp_path / "manager")
    copied = storage.create_workspace(source)
    snapshot = storage.snapshot_workspace(copied["workspace_id"])
    restored = storage.restore_snapshot(snapshot["snapshot_id"])
    copies = (
        (storage.workspace_path(copied["workspace_id"]), copied),
        (storage.snapshot_path(snapshot["snapshot_id"]), snapshot),
        (storage.workspace_path(restored["workspace_id"]), restored),
    )

    def forbidden(*args, **kwargs):
        pytest.fail("passive task-start history constructed an owner, prepared or dispatched work")

    monkeypatch.setattr(Workbench, "__init__", forbidden)
    monkeypatch.setattr(Workbench, "prepare_run", forbidden)
    monkeypatch.setattr(Workbench, "submit_prepared_run", forbidden)
    monkeypatch.setattr(task_start, "uuid4", forbidden)
    for destination, receipt in copies:
        raw_receipt = (destination.parent / "receipt.json").read_bytes()
        assert hashlib.sha256(raw_receipt).hexdigest() == receipt["manifest_sha256"]
        recorded = json.loads(raw_receipt)
        listed = {row["path"]: row for row in recorded["files"]}
        assert receipt["tasks_automatically_started"] is False
        assert files(destination / "task-starts") == original
        assert job_rows(destination) == original_jobs
        for name, raw in original.items():
            descriptor = listed["task-starts/" + name]
            assert descriptor["bytes"] == len(raw)
            assert descriptor["sha256"] == hashlib.sha256(raw).hexdigest()
            path = destination / "task-starts" / name
            assert not path.samefile(source / "task-starts" / name)
            assert path.stat().st_nlink == 1
        reopened = TaskStartStore(destination, owner_check=forbidden)
        assert reopened.catalog() == catalog
        assert {identity: reopened.get(identity) for identity in identities} == records
        reopened.close()
        assert files(destination / "task-starts") == original
        assert job_rows(destination) == original_jobs
    assert files(source / "task-starts") == original
    assert job_rows(source) == original_jobs
